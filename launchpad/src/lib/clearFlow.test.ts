import assert from 'node:assert/strict';
import { afterEach, describe, it } from 'node:test';
import {
  createClearFlow,
  createClearing,
  EVERY_APP,
  hostAccess,
  type AppAccess,
  type FlowDeps,
} from './clearFlow';
import type { ClearReport, ClearState, ClearTarget } from './clearState';

const GRAFANA: ClearTarget = { host: 'grafana.scout.test', storage: true };
const CHAT: ClearTarget = { host: 'chat.scout.test', storage: false };
const NOTEBOOK: ClearTarget = { host: 'a.jupyter.scout.test', user: 'a', storage: true };

const state = (over: Partial<ClearState>): ClearState => ({
  state: 'done',
  clean: [],
  targets: [],
  all: [],
  notebooks: [],
  ...over,
});
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });

// What a request lacked: the flow takes a throw in `fetch` for a failed try.
const lacking: string[] = [];
afterEach(() => assert.deepStrictEqual(lacking.splice(0), []));

interface Options extends Partial<FlowDeps> {
  broken?: string[];
  post?: number | number[];
  answer?: () => Response;
  stuck?: string[];
}

// Stands in for the browser: the launchpad's clear-state answers in order (the last one
// repeats), and the clear route of each app host.
function browser(
  states: (ClearState | number | Error | Response)[],
  {
    broken = [],
    post = 204,
    answer = () => json({ cleared: true }),
    stuck = [],
    ...deps
  }: Options = {},
) {
  const events: string[] = [];
  const reports: ClearReport[] = [];
  const sleeps: number[] = [];
  const queue = [...states];
  const fetch = (async (input: string, init: RequestInit = {}) => {
    if (!init.signal) lacking.push(`${input}: a time limit`);
    if (input.startsWith('/api/clear-state')) {
      if (init.redirect !== 'manual' || init.cache !== 'no-store')
        lacking.push(`${input}: redirect, cache`);
      if (init.method === 'POST') {
        reports.push(JSON.parse(init.body as string));
        events.push('report');
        const status = Array.isArray(post) ? (post.shift() ?? 204) : post;
        return new Response(null, { status });
      }
      events.push(`state ${new URL(input, 'https://scout.test').searchParams.get('signin')}`);
      const next = queue.length > 1 ? queue.shift()! : queue[0];
      if (next instanceof Error) throw next;
      if (next instanceof Response) return next;
      return typeof next === 'number' ? new Response(null, { status: next }) : json(next);
    }
    if (init.credentials !== 'include' || init.method !== 'POST')
      lacking.push(`${input}: credentials, method`);
    const url = new URL(input);
    events.push(`clear ${url.host}${url.search}`);
    if (broken.includes(url.host)) throw new TypeError('Failed to fetch');
    return answer();
  }) as typeof globalThis.fetch;
  const flow = createClearFlow({
    fetch,
    sleep: async (ms) => {
      if (ms === 250) events.push('frames close');
      else sleeps.push(ms);
    },
    clearStorage: async (host) => {
      events.push(`empty ${host}`);
      return !stuck.includes(host);
    },
    clearing: () => events.push('clearing'),
    ...deps,
  });
  return { flow, events, reports, sleeps };
}

const signIn = (events: string[]) => async () => void events.push('sign-in');
const signOut = (events: string[]) => async () => void events.push('sign-out');

describe('hostAccess', () => {
  it('opens a clean host only, and blocks JupyterHub for a notebook login', () => {
    const access: AppAccess = {
      all: false,
      clean: ['chat.scout.test', 'jupyter.scout.test'],
      targets: [GRAFANA, NOTEBOOK],
      notebooks: [],
    };
    assert.strictEqual(hostAccess(access, 'chat.scout.test'), 'open');
    assert.strictEqual(hostAccess(access, 'grafana.scout.test'), 'blocked');
    assert.strictEqual(hostAccess(access, 'jupyter.scout.test'), 'blocked');
    assert.strictEqual(hostAccess(access, 'new.scout.test'), 'unknown');
    assert.strictEqual(hostAccess(EVERY_APP, 'new.scout.test'), 'open');
    const clearing: AppAccess = { ...access, phase: 'clearing' };
    assert.strictEqual(hostAccess(clearing, 'chat.scout.test'), 'open');
    assert.strictEqual(hostAccess(clearing, 'grafana.scout.test'), 'pending');
    const failed: AppAccess = { ...access, phase: 'failed' };
    assert.strictEqual(hostAccess(failed, 'chat.scout.test'), 'open');
    assert.strictEqual(hostAccess(failed, 'grafana.scout.test'), 'blocked');
    assert.strictEqual(hostAccess(failed, 'new.scout.test'), 'failed');
  });

  it("opens only the user's own notebook host, and not while its hub is blocked", () => {
    const hub = 'jupyter.scout.test';
    const own = { hub, host: `a.${hub}`, user: 'a' };
    const access: AppAccess = { all: false, clean: [hub], targets: [], notebooks: [own] };
    assert.strictEqual(hostAccess(access, own.host), 'unknown');
    assert.strictEqual(hostAccess({ ...access, clean: [hub, own.host] }, own.host), 'open');
    assert.strictEqual(hostAccess({ ...access, clean: [hub, `b.${hub}`] }, `b.${hub}`), 'blocked');
    assert.strictEqual(hostAccess({ ...access, notebooks: [{ hub }] }, own.host), 'blocked');
    const left = { ...access, clean: [own.host], targets: [{ host: hub, storage: true }] };
    assert.strictEqual(hostAccess(left, own.host), 'blocked');
  });
});

describe('signInAfterClear', () => {
  it('clears, reports and only then signs in', async () => {
    const { flow, events, reports } = browser([
      state({ state: 'needed', targets: [GRAFANA, CHAT, NOTEBOOK] }),
    ]);
    assert.strictEqual(await flow.signInAfterClear(signIn(events)), true);
    assert.deepStrictEqual(events, [
      'state 1',
      'clearing',
      'frames close',
      'clear grafana.scout.test?storage=1',
      'clear chat.scout.test',
      'clear a.jupyter.scout.test?storage=1&user=a',
      'empty grafana.scout.test',
      'empty a.jupyter.scout.test',
      'report',
      'sign-in',
    ]);
    assert.deepStrictEqual(reports, [
      { signin: true, full: true, cleared: [GRAFANA, CHAT, NOTEBOOK], failed: [] },
    ]);
  });

  it('signs in at once when nothing is left or the setting is off', async () => {
    for (const name of ['done', 'off'] as const) {
      const { flow, events } = browser([state({ state: name })]);
      await flow.signInAfterClear(signIn(events));
      assert.deepStrictEqual(events, ['state 1', 'sign-in'], name);
    }
  });

  it('asks again at once after a clear that received a login cookie', async () => {
    const answers = [false, true];
    const { flow, events, reports, sleeps } = browser(
      [state({ state: 'needed', targets: [GRAFANA] })],
      { answer: () => json({ cleared: answers.shift() }) },
    );
    await flow.signInAfterClear(signIn(events));
    assert.deepStrictEqual(events.slice(3), [
      'clear grafana.scout.test?storage=1',
      'clear grafana.scout.test',
      'empty grafana.scout.test',
      'report',
      'sign-in',
    ]);
    assert.deepStrictEqual(reports[0].cleared, [GRAFANA]);
    assert.ok(!sleeps.includes(1000), 'no wait');
  });

  it('reports a host as failed whose login cookie arrives after every clear', async () => {
    const { flow, events, reports } = browser([state({ state: 'needed', targets: [GRAFANA] })], {
      answer: () => json({ cleared: false }),
    });
    await flow.signInAfterClear(signIn(events));
    assert.deepStrictEqual(reports[0], {
      signin: true,
      full: true,
      cleared: [],
      failed: [GRAFANA],
    });
    assert.ok(!events.includes('empty grafana.scout.test'));
  });

  it('still signs in when a clear or the launchpad fails', async () => {
    const one = browser([state({ state: 'needed', targets: [GRAFANA] })], {
      broken: [GRAFANA.host],
    });
    await one.flow.signInAfterClear(signIn(one.events));
    assert.deepStrictEqual(one.reports[0].failed, [GRAFANA]);
    assert.deepStrictEqual(one.sleeps.slice(0, 2), [1000, 3000]);
    assert.strictEqual(one.events.at(-1), 'sign-in');

    const two = browser([new TypeError('offline')]);
    await two.flow.signInAfterClear(signIn(two.events));
    assert.deepStrictEqual(two.events, ['state 1', 'state 1', 'state 1', 'sign-in']);

    const cut = new ReadableStream({
      start: (body) => body.error(new DOMException('timeout', 'TimeoutError')),
    });
    for (const [name, answer] of [
      ['a body that is not JSON', new Response('<html>')],
      ['a body cut by the time limit', new Response(cut)],
    ] as const) {
      const { flow, events } = browser([answer]);
      await flow.signInAfterClear(signIn(events));
      assert.deepStrictEqual(events, ['state 1', 'sign-in'], name);
    }
  });

  it('does not sign in when the edge names no user', async () => {
    const { flow, events } = browser([503]);
    assert.strictEqual(await flow.signInAfterClear(signIn(events)), 'failed');
    assert.deepStrictEqual(events, ['state 1', 'state 1', 'state 1']);
  });

  it('does not wait for the next page when the sign-in fails', async () => {
    const { flow } = browser([state({ state: 'done' })], { sleep: () => new Promise(() => {}) });
    await assert.rejects(flow.signInAfterClear(async () => Promise.reject(new Error('offline'))));
  });

  it('leaves the sign-in to the edge when its session is gone', async () => {
    const { flow, events } = browser([401]);
    assert.strictEqual(await flow.signInAfterClear(signIn(events)), 'session');
    assert.deepStrictEqual(events, ['state 1']);
  });
});

describe('openApps', () => {
  const never = () => assert.fail('no early access');

  it('opens every app when the setting is off', async () => {
    assert.strictEqual(await browser([state({ state: 'off' })]).flow.openApps(never), EVERY_APP);
  });

  it('opens the clean hosts without a clear', async () => {
    const { flow, events } = browser([state({ clean: [CHAT.host] })]);
    assert.deepStrictEqual(await flow.openApps(never), {
      all: false,
      clean: [CHAT.host],
      targets: [],
      notebooks: [],
    });
    assert.deepStrictEqual(events, ['state 0']);
  });

  it('clears everything after a user change, and does not try a failed host twice', async () => {
    const left = state({ state: 'partial', clean: [CHAT.host], targets: [GRAFANA] });
    const { flow, events, reports, sleeps } = browser(
      [state({ state: 'needed', targets: [GRAFANA, CHAT] }), left],
      { broken: [GRAFANA.host] },
    );
    const access = (await flow.openApps(never)) as AppAccess;
    assert.deepStrictEqual(events.slice(0, 3), ['state 0', 'clearing', 'frames close']);
    assert.deepStrictEqual(sleeps, [1000, 3000]);
    assert.strictEqual(reports.length, 1);
    assert.strictEqual(reports[0].full, true);
    assert.strictEqual(events.filter((event) => event.includes('grafana')).length, 3);
    assert.strictEqual(hostAccess(access, GRAFANA.host), 'blocked');
    assert.strictEqual(hostAccess(access, CHAT.host), 'open');
  });

  it('opens the clean hosts early while one host is cleared', async () => {
    const { flow, events, reports } = browser([
      state({ state: 'partial', clean: [CHAT.host], targets: [GRAFANA] }),
      state({ clean: [CHAT.host, GRAFANA.host] }),
    ]);
    const early: AppAccess[] = [];
    const access = (await flow.openApps((value) => early.push(value))) as AppAccess;
    assert.deepStrictEqual(early[0].clean, [CHAT.host]);
    assert.strictEqual(hostAccess(early[0], GRAFANA.host), 'pending');
    assert.strictEqual(reports[0].full, false);
    assert.ok(!events.includes('clearing'));
    assert.strictEqual(hostAccess(access, GRAFANA.host), 'open');
  });

  it('opens nothing when the state cannot be read, saved, or never settles', async () => {
    const needed = state({ state: 'needed', targets: [GRAFANA] });
    assert.strictEqual(await browser([503]).flow.openApps(never), 'failed');
    assert.strictEqual(await browser([404]).flow.openApps(never), 'failed');
    assert.strictEqual(await browser([needed], { post: 500 }).flow.openApps(never), 'failed');
    const loop = browser([needed]);
    assert.strictEqual(await loop.flow.openApps(never), 'failed');
    assert.strictEqual(loop.reports.length, 2);
  });

  it('opens nothing when the marker does not fit, and asks only once', async () => {
    const needed = state({ state: 'needed', targets: [CHAT] });
    const { flow, reports } = browser([needed], { post: 507 });
    assert.strictEqual(await flow.openApps(never), 'failed');
    assert.strictEqual(reports.length, 1);
  });

  it('leaves a full clear to the tab that announced one', async () => {
    const needed = browser([state({ state: 'needed', targets: [GRAFANA] })]);
    assert.strictEqual(await needed.flow.followApps(never), 'failed');
    assert.deepStrictEqual(needed.events, ['state 0']);
    const done = await browser([state({ clean: [CHAT.host] })]).flow.followApps(never);
    assert.deepStrictEqual((done as AppAccess).clean, [CHAT.host]);
  });

  it('reads the state again when the user changed during the clear', async () => {
    const needed = state({ state: 'needed', targets: [CHAT] });
    const { flow } = browser([needed, 409], { post: 409 });
    assert.strictEqual(await flow.openApps(never), 'session');
    const loop = browser([needed], { post: 409 });
    assert.strictEqual(await loop.flow.openApps(never), 'failed');
  });

  it('asks again when an older launchpad pod has no answer yet', async () => {
    const mixed = browser([404, state({ state: 'needed', targets: [CHAT] }), state({})], {
      post: [404, 204],
    });
    assert.ok(typeof (await mixed.flow.openApps(never)) === 'object');
    assert.strictEqual(mixed.reports.length, 2);
  });

  it('tries a host outside the catalog once', async () => {
    const { flow, events } = browser(
      [state({ state: 'needed', targets: [{ ...GRAFANA, once: true }] }), state({})],
      { broken: [GRAFANA.host] },
    );
    await flow.openApps(never);
    assert.strictEqual(events.filter((event) => event.startsWith('clear ')).length, 1);
  });

  it('gives up on a request after 3 seconds', async (t) => {
    const limits: number[] = [];
    t.mock.method(AbortSignal, 'timeout', (ms: number) => {
      limits.push(ms);
      return AbortSignal.abort();
    });
    const fetch = ((_: string, init: RequestInit) =>
      new Promise((_resolve, reject) => {
        if (!init.signal || init.signal.aborted) reject(init.signal?.reason);
      })) as typeof globalThis.fetch;
    assert.strictEqual(await browser([], { fetch }).flow.openApps(never), 'failed');
    assert.deepStrictEqual(limits, [3000, 3000, 3000]);
    limits.length = 0;
    await browser([state({ state: 'needed', targets: [CHAT] }), state({})]).flow.openApps(never);
    assert.deepStrictEqual(limits, [3000, 3000, 3000, 3000], 'state, clear, report, state');
  });

  it('reports a session that is gone or belongs to another user', async () => {
    for (const status of [401, 409, 440])
      assert.strictEqual(await browser([status]).flow.openApps(never), 'session', `${status}`);
  });

  it("does not take an app's own answer for a clear", async () => {
    const answers: [string, () => Response][] = [
      ['another body', () => json({ ok: 1 })],
      ['a page', () => new Response('<html>')],
      ['not found', () => json({}, 404)],
      ['not cleared', () => json({ cleared: false })],
      ['a redirect', () => Response.redirect('https://grafana.scout.test/login')],
    ];
    for (const [name, answer] of answers) {
      const { flow, reports } = browser([state({ state: 'needed', targets: [CHAT] }), state({})], {
        answer,
      });
      await flow.openApps(never);
      assert.deepStrictEqual(reports[0].failed, [CHAT], name);
    }
  });
});

describe('storage', () => {
  it('does not count a host as cleared while its storage is not empty', async () => {
    const { flow, reports } = browser(
      [state({ state: 'needed', targets: [GRAFANA, CHAT] }), state({})],
      {
        stuck: [GRAFANA.host, CHAT.host],
      },
    );
    await flow.openApps(() => {});
    assert.deepStrictEqual(reports[0].failed, [GRAFANA]);
    assert.deepStrictEqual(reports[0].cleared, [CHAT]);
  });
});

describe('openHost', () => {
  const host = 'new.scout.test';

  it('clears a new host once, with its storage, without closing other apps', async () => {
    const { flow, events, reports } = browser([state({}), state({ clean: [host] })]);
    const access = (await flow.openHost(host)) as AppAccess;
    assert.strictEqual(hostAccess(access, host), 'open');
    assert.ok(events.includes(`clear ${host}?storage=1`) && !events.includes('clearing'));
    assert.strictEqual(reports[0].full, false);
  });

  it('opens a host that another tab cleared, and blocks one that fails', async () => {
    const ready = browser([state({ clean: [host] })]);
    await ready.flow.openHost(host);
    assert.strictEqual(ready.reports.length, 0);

    const { flow } = browser([state({})], { broken: [host] });
    assert.strictEqual(hostAccess((await flow.openHost(host)) as AppAccess, host), 'blocked');
  });

  it("clears the user's own notebook host with its login, and no other user's", async () => {
    const own = { hub: 'jupyter.scout.test', host: 'u-ab--1.jupyter.scout.test', user: "o'b@x" };
    const ready = state({ clean: [own.hub], notebooks: [own] });
    const { flow, events, reports } = browser([ready, { ...ready, clean: [own.hub, own.host] }]);
    const access = (await flow.openHost(own.host)) as AppAccess;
    assert.strictEqual(hostAccess(access, own.host), 'open');
    assert.ok(events.includes(`clear ${own.host}?storage=1&user=o%27b%40x`));
    assert.deepStrictEqual(reports[0].cleared, [{ host: own.host, user: own.user, storage: true }]);

    const other = browser([ready]);
    const refused = (await other.flow.openHost('b.jupyter.scout.test')) as AppAccess;
    assert.strictEqual(hostAccess(refused, 'b.jupyter.scout.test'), 'blocked');
    assert.deepStrictEqual(other.events, ['state 0']);
  });

  it('stops when the state is unknown, off, or needs a full clear', async () => {
    assert.strictEqual(await browser([503]).flow.openHost(host), 'failed');
    assert.strictEqual(await browser([440]).flow.openHost(host), 'session');
    assert.strictEqual(await browser([state({ state: 'off' })]).flow.openHost(host), EVERY_APP);
    const turnedOff = browser([state({}), state({ state: 'off' })]);
    assert.strictEqual(await turnedOff.flow.openHost(host), EVERY_APP);
    assert.strictEqual(await browser([state({ state: 'needed' })]).flow.openHost(host), 'failed');
    assert.strictEqual(await browser([state({})], { post: 500 }).flow.openHost(host), 'failed');
    assert.strictEqual(await browser([state({}), 440]).flow.openHost(host), 'session');
  });
});

describe('signOutAfterClear', () => {
  // The 5 seconds that Sign out waits at most never end: only the work itself can.
  const noLimit = async (ms: number) => {
    if (ms === 5_000) await new Promise(() => {});
  };

  it('clears cookies only, tries once, and signs out even when a clear fails', async () => {
    const events: string[] = [];
    const slow = createClearFlow({
      fetch: (async (input: string) => {
        if (input.startsWith('/api')) return json(state({ all: [GRAFANA, NOTEBOOK] }));
        events.push(`clear ${input}`);
        throw new TypeError('Failed to fetch');
      }) as typeof fetch,
      sleep: async (ms) => {
        if (ms !== 250) return new Promise(() => {});
        events.push('frames close');
      },
      clearStorage: () => assert.fail('Sign out keeps the storage'),
      clearing: () => events.push('clearing'),
    });
    await slow.signOutAfterClear(signOut(events));
    assert.deepStrictEqual(events, [
      'clearing',
      'frames close',
      'clear https://grafana.scout.test/.scout/clear-login?',
      'clear https://a.jupyter.scout.test/.scout/clear-login?user=a',
      'sign-out',
    ]);
  });

  it('signs out when the session is gone, or the clear throws or hangs', async () => {
    const gone = browser([440], { sleep: noLimit });
    await gone.flow.signOutAfterClear(signOut(gone.events));
    assert.strictEqual(gone.events.at(-1), 'sign-out');

    const thrown = browser([], {
      sleep: noLimit,
      clearing: () => {
        throw new DOMException('the channel is closed', 'InvalidStateError');
      },
    });
    await thrown.flow.signOutAfterClear(signOut(thrown.events));
    assert.deepStrictEqual(thrown.events, ['sign-out']);

    const { flow, events } = browser([], { fetch: () => new Promise(() => {}) });
    await flow.signOutAfterClear(signOut(events));
    assert.deepStrictEqual(events, ['clearing', 'frames close', 'sign-out']);
  });

  it('goes on to the sign-out of the edge when the own one fails or hangs', async () => {
    const { flow } = browser([440]);
    await flow.signOutAfterClear(() => Promise.reject(new TypeError('Failed to fetch')));
    await flow.signOutAfterClear(() => new Promise(() => {}));
  });
});

describe('the lock between tabs', () => {
  it('runs inside the lock, and keeps it while the sign-in leaves the page', async (t) => {
    const order: string[] = [];
    const locks = {
      request: (async (name: string, _options: LockOptions, run: () => Promise<unknown>) => {
        order.push(`locked ${name}`);
        const result = await run();
        order.push('released');
        return result;
      }) as LockManager['request'],
    };
    const limits: number[] = [];
    t.mock.method(AbortSignal, 'timeout', (ms: number) => {
      limits.push(ms);
      return new AbortController().signal;
    });
    const sleep = async (ms: number) => void order.push(`wait ${ms}`);
    const { flow } = browser([state({})], { locks, sleep });
    assert.strictEqual(await flow.signInAfterClear(signIn(order)), true);
    const held = ['locked scout-clear', 'sign-in', 'wait 10000', 'wait 10000', 'released'];
    assert.deepStrictEqual(order, held);
    assert.strictEqual(limits[0], 40_000);
    order.length = 0;
    const late = async () => {
      order.push('sign-in');
      await new Promise((_, reject) => setTimeout(() => reject(new Error('late')), 5));
    };
    assert.strictEqual(await flow.signInAfterClear(late), false);
    assert.deepStrictEqual(order, held.toSpliced(3, 1), 'a sign-in without an answer in time');
    limits.length = 0;
    order.length = 0;
    await flow.signOutAfterClear(signOut(order));
    assert.deepStrictEqual(order, [
      'locked scout-clear',
      'wait 250',
      'wait 5000',
      'sign-out',
      'wait 5000',
      'released',
    ]);
    assert.strictEqual(limits[0], 5_000);
  });

  it('gives up on a lock that stays taken, except for Sign out', async () => {
    const locks = {
      request: (async () => {
        throw new DOMException('timeout', 'TimeoutError');
      }) as unknown as LockManager['request'],
    };
    const { flow, events } = browser([state({})], { locks });
    assert.strictEqual(await flow.signInAfterClear(signIn(events)), false);
    assert.strictEqual(await flow.openApps(() => {}), 'failed');
    assert.strictEqual(await flow.openHost('x.scout.test'), 'failed');
    assert.strictEqual(events.length, 0);
    await flow.signOutAfterClear(signOut(events));
    assert.deepStrictEqual(
      events.filter((event) => !event.startsWith('state')),
      ['clearing', 'frames close', 'sign-out'],
    );
  });

  it('passes on an error from inside the lock', async () => {
    const locks = {
      request: ((_: string, __: LockOptions, run: () => Promise<unknown>) =>
        run()) as LockManager['request'],
    };
    const { flow } = browser([state({})], { locks });
    await assert.rejects(
      flow.signInAfterClear(async () => {
        throw new Error('boom');
      }),
      /boom/,
    );
  });
});

describe('createClearing', () => {
  class Channel {
    static open: Channel[] = [];
    listeners = new Set<(event: { data: unknown }) => void>();
    constructor(public name: string) {
      Channel.open.push(this);
    }
    addEventListener(_: string, listener: (event: { data: unknown }) => void) {
      this.listeners.add(listener);
    }
    removeEventListener(_: string, listener: (event: { data: unknown }) => void) {
      this.listeners.delete(listener);
    }
    postMessage(data: unknown) {
      for (const other of Channel.open)
        if (other !== this && other.name === this.name)
          other.listeners.forEach((listener) => listener({ data }));
    }
  }

  it('tells this tab and the others until they stop listening', () => {
    const tab = createClearing(Channel as unknown as typeof BroadcastChannel);
    const other = createClearing(Channel as unknown as typeof BroadcastChannel);
    const seen: string[] = [];
    const stop = tab.listen(
      () => seen.push('own'),
      () => seen.push('other'),
    );
    const stopOther = other.listen(
      () => seen.push('B own'),
      () => seen.push('B other'),
    );
    tab.send();
    assert.deepStrictEqual(seen, ['own', 'B other']);
    Channel.open[1].postMessage({ type: 'something else' });
    assert.strictEqual(seen.length, 2);
    stop();
    stopOther();
    tab.send();
    other.send();
    assert.strictEqual(seen.length, 2);
  });

  it('works for this tab alone without BroadcastChannel', () => {
    const tab = createClearing(undefined);
    let closed = 0;
    const stop = tab.listen(
      () => (closed += 1),
      () => assert.fail('no other tab'),
    );
    tab.send();
    stop();
    tab.send();
    assert.strictEqual(closed, 1);
  });
});
