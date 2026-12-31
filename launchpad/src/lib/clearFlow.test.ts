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
import type { ClearReport, ClearState } from './clearState';

const GRAFANA = 'grafana.scout.test';
const CHAT = 'chat.scout.test';
const NOTEBOOK = 'a.jupyter.scout.test';
const EDGE = 'https://auth.scout.test/oauth2/sign_out';

const state = (over: Partial<ClearState>): ClearState => ({
  state: 'done',
  full: false,
  clean: [],
  targets: [],
  ...over,
});
const needed = (targets: string[]) => state({ state: 'clear', full: true, targets });
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });

// What a request lacked: the flow takes a throw in `fetch` for a failed try.
const lacking: string[] = [];
afterEach(() => assert.deepStrictEqual(lacking.splice(0), []));

interface Options extends Partial<FlowDeps> {
  broken?: string[];
  post?: number | number[];
  answer?: () => Response;
  stuck?: string[];
  signout?: () => Response;
  edge?: () => Response;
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
    signout = () => json({ redirectUrl: EDGE, ended: true }),
    edge = () => new Response(null),
    ...deps
  }: Options = {},
) {
  const events: string[] = [];
  const reports: ClearReport[] = [];
  const sleeps: number[] = [];
  const queue = [...states];
  const fetch = (async (input: string, init: RequestInit = {}) => {
    if (!init.signal) lacking.push(`${input}: a time limit`);
    if (input === '/api/signout') {
      if (init.method !== 'POST') lacking.push(`${input}: method`);
      events.push('signout');
      return signout();
    }
    if (input === EDGE) {
      if (init.mode !== 'no-cors' || init.credentials !== 'include')
        lacking.push(`${input}: mode, credentials`);
      events.push('edge');
      return edge();
    }
    if (input.startsWith('/api/clear-state')) {
      if (init.redirect !== 'manual' || init.cache !== 'no-store')
        lacking.push(`${input}: redirect, cache`);
      if (init.method === 'POST') {
        reports.push(JSON.parse(init.body as string));
        events.push('report');
        const status = Array.isArray(post) ? (post.shift() ?? 204) : post;
        return new Response(null, { status });
      }
      events.push('state');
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
    signOut: async () => void events.push('sign-out'),
    ...deps,
  });
  return { flow, events, reports, sleeps };
}

const never = () => assert.fail('the sign-in stays');

describe('hostAccess', () => {
  it('opens a clean host only, and blocks a host whose clear failed', () => {
    const access: AppAccess = {
      all: false,
      clean: ['chat.scout.test', 'jupyter.scout.test'],
      targets: [GRAFANA, NOTEBOOK],
    };
    assert.strictEqual(hostAccess(access, 'chat.scout.test'), 'open');
    assert.strictEqual(hostAccess(access, 'grafana.scout.test'), 'blocked');
    assert.strictEqual(hostAccess(access, 'jupyter.scout.test'), 'open');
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
});

describe('openApps', () => {
  it('opens every app when the setting is off', async () => {
    assert.strictEqual(await browser([state({ state: 'off' })]).flow.openApps(never), EVERY_APP);
  });

  it('clears nothing when the same user signs in again', async () => {
    const { flow, events } = browser([state({ clean: [CHAT] })]);
    assert.deepStrictEqual(await flow.openApps(never), {
      all: false,
      clean: [CHAT],
      targets: [],
    });
    assert.deepStrictEqual(events, ['state']);
  });

  it('closes the apps of every tab, clears every host, reports and reads again', async () => {
    const targets = [GRAFANA, CHAT, NOTEBOOK];
    const { flow, events, reports } = browser([needed(targets), state({ clean: [CHAT] })]);
    const access = (await flow.openApps(never)) as AppAccess;
    assert.deepStrictEqual(access.clean, [CHAT]);
    assert.deepStrictEqual(events, [
      'state',
      'clearing',
      'frames close',
      'clear grafana.scout.test',
      'clear chat.scout.test',
      'clear a.jupyter.scout.test',
      'empty grafana.scout.test',
      'empty chat.scout.test',
      'empty a.jupyter.scout.test',
      'report',
      'state',
    ]);
    assert.deepStrictEqual(reports, [{ full: true, cleared: targets }]);
  });

  it('clears the host of a new tile without closing the apps', async () => {
    const { flow, events, reports } = browser([
      state({ state: 'clear', clean: [CHAT], targets: [GRAFANA] }),
      state({ clean: [CHAT, GRAFANA] }),
    ]);
    const access = (await flow.openApps(never)) as AppAccess;
    assert.deepStrictEqual(reports, [{ full: false, cleared: [GRAFANA] }]);
    assert.ok(!events.includes('clearing'));
    assert.strictEqual(hostAccess(access, GRAFANA), 'open');
  });

  const endedBy = async (states: ClearState[], options: Options, follows = false) => {
    const tab = browser(states, options);
    const hosts: string[][] = [];
    const ended = (failed: string[], signedOut?: boolean) => {
      if (signedOut !== undefined)
        return void tab.events.push(signedOut ? 'signed out' : 'still signed in');
      hosts.push(failed);
      tab.events.push('ended');
    };
    const result = await (follows ? tab.flow.followApps(ended) : tab.flow.openApps(ended));
    return { ...tab, result, hosts, steps: tab.events.slice(tab.events.indexOf('ended')) };
  };
  const failures: [string, boolean, Options][] = [
    ['a change of user: no answer of a host', true, { broken: [GRAFANA] }],
    ['a change of user: storage that is not empty', true, { stuck: [GRAFANA] }],
    ['a new tile: no answer of its host', false, { broken: [GRAFANA] }],
  ];
  for (const [name, full, options] of failures) {
    it(`ends the sign-in and opens no app after a failed clear at ${name}`, async () => {
      const targets = [GRAFANA, CHAT];
      const { result, hosts, steps, events, reports, sleeps } = await endedBy(
        [state({ state: 'clear', full, targets })],
        options,
      );
      assert.strictEqual(result, 'session');
      assert.deepStrictEqual(hosts, [[GRAFANA]]);
      assert.deepStrictEqual(steps, [
        'ended',
        'clearing',
        'signout',
        'sign-out',
        'edge',
        'signed out',
      ]);
      assert.deepStrictEqual(reports, []);
      assert.strictEqual(events.filter((event) => event === 'state').length, 1);
      assert.strictEqual(events.filter((event) => event.startsWith('clear grafana')).length, 3);
      assert.deepStrictEqual([...new Set(sleeps)], [1000, 3000, 5000]);
    });
  }

  it('ends the sign-in after a failed clear of a new tile in a tab that follows', async () => {
    const partial = state({ state: 'clear', targets: [GRAFANA] });
    const { result, hosts } = await endedBy([partial], { broken: [GRAFANA] }, true);
    assert.deepStrictEqual([result, hosts], ['session', [[GRAFANA]]]);
  });

  const fails = () => {
    throw new TypeError('Failed to fetch');
  };
  const endings: [string, Options, string[]][] = [
    [
      'the launchpad does not answer',
      { signout: fails },
      ['signout', 'sign-out', 'still signed in'],
    ],
    [
      'the launchpad has an error',
      { signout: () => json({}, 500) },
      ['signout', 'sign-out', 'still signed in'],
    ],
    [
      'the edge has no sign-out address',
      { signout: () => json({ redirectUrl: null, ended: true }) },
      ['signout', 'sign-out', 'signed out'],
    ],
    [
      'Keycloak does not end the session',
      { signout: () => json({ redirectUrl: EDGE, ended: false }) },
      ['signout', 'sign-out', 'edge', 'still signed in'],
    ],
    [
      'its own sign-out fails',
      { signOut: () => Promise.reject(new Error('offline')) },
      ['signout', 'edge', 'signed out'],
    ],
    [
      'its own sign-out hangs',
      { signOut: () => new Promise(() => {}) },
      ['signout', 'edge', 'signed out'],
    ],
    ['the tabs cannot be told', { clearing: fails }, ['signout', 'sign-out', 'edge', 'signed out']],
    ['the edge does not answer', { edge: fails }, ['signout', 'sign-out', 'edge', 'signed out']],
  ];
  for (const [name, options, steps] of endings) {
    it(`shows the hosts first and takes every other step when ${name}`, async () => {
      const partial = state({ state: 'clear', targets: [GRAFANA] });
      const ending = await endedBy([partial], { broken: [GRAFANA], ...options });
      assert.strictEqual(ending.result, 'session');
      assert.deepStrictEqual(
        ending.steps.filter((step) => step !== 'clearing'),
        ['ended', ...steps],
      );
    });
  }

  it('opens nothing when the state cannot be read, saved, or never settles', async () => {
    const full = needed([GRAFANA]);
    assert.strictEqual(await browser([503]).flow.openApps(never), 'failed');
    assert.strictEqual(await browser([404]).flow.openApps(never), 'failed');
    assert.strictEqual(await browser([full], { post: 500 }).flow.openApps(never), 'failed');
    const loop = browser([full]);
    assert.strictEqual(await loop.flow.openApps(never), 'failed');
    assert.strictEqual(loop.reports.length, 1);
  });

  it('opens nothing when the answer is not JSON or is cut by the time limit', async () => {
    const cut = new ReadableStream({
      start: (body) => body.error(new DOMException('timeout', 'TimeoutError')),
    });
    for (const [name, answer] of [
      ['a body that is not JSON', new Response('<html>')],
      ['a body cut by the time limit', new Response(cut)],
    ] as const) {
      const { flow, events } = browser([answer]);
      assert.strictEqual(await flow.openApps(never), 'failed', name);
      assert.deepStrictEqual(events, ['state'], name);
    }
  });

  it('opens nothing when the marker does not fit, and asks only once', async () => {
    const { flow, reports } = browser([needed([CHAT])], { post: 507 });
    assert.strictEqual(await flow.openApps(never), 'failed');
    assert.strictEqual(reports.length, 1);
  });

  it('leaves a full clear to the tab that announced one', async () => {
    const full = browser([needed([GRAFANA])]);
    assert.strictEqual(await full.flow.followApps(never), 'failed');
    assert.deepStrictEqual(full.events, ['state']);
    const done = await browser([state({ clean: [CHAT] })]).flow.followApps(never);
    assert.deepStrictEqual((done as AppAccess).clean, [CHAT]);
  });

  it('reads the state again when the user changed during the clear', async () => {
    const { flow } = browser([needed([CHAT]), 409], { post: 409 });
    assert.strictEqual(await flow.openApps(never), 'session');
    const loop = browser([needed([CHAT])], { post: 409 });
    assert.strictEqual(await loop.flow.openApps(never), 'failed');
  });

  it('gives up on a state request after 3 seconds, and on every try of a clear after 20', async (t) => {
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
    await browser([needed([CHAT]), state({})]).flow.openApps(never);
    assert.deepStrictEqual(limits, [3000, 20000, 3000, 3000], 'state, clear, report, state');
    limits.length = 0;
    await endedBy([needed([CHAT])], { broken: [CHAT] });
    assert.strictEqual(limits.filter((ms) => ms === 20000).length, 1, 'one limit for three tries');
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
      const { hosts, events } = await endedBy([needed([CHAT])], { answer });
      assert.deepStrictEqual(hosts, [[CHAT]], name);
      assert.ok(!events.includes('empty chat.scout.test'), name);
    }
  });
});

describe('openHost', () => {
  const host = 'new.scout.test';

  it('clears a new host once, with its storage, without closing other apps', async () => {
    const { flow, events, reports } = browser([state({}), state({ clean: [host] })]);
    const access = (await flow.openHost(host)) as AppAccess;
    assert.strictEqual(hostAccess(access, host), 'open');
    assert.deepStrictEqual(events, ['state', `clear ${host}`, `empty ${host}`, 'report', 'state']);
    assert.deepStrictEqual(reports, [{ full: false, cleared: [host] }]);
  });

  it('opens a host that another tab cleared, and blocks one that fails', async () => {
    const ready = browser([state({ clean: [host] })]);
    await ready.flow.openHost(host);
    assert.strictEqual(ready.reports.length, 0);

    const { flow } = browser([state({})], { broken: [host] });
    assert.strictEqual(hostAccess((await flow.openHost(host)) as AppAccess, host), 'blocked');
  });

  it('also clears the host of a tile added since the page loaded', async () => {
    const added = state({ state: 'clear', clean: [CHAT], targets: [GRAFANA] });
    const { flow, reports } = browser([added, state({ clean: [CHAT, GRAFANA, host] })]);
    const access = (await flow.openHost(host)) as AppAccess;
    assert.deepStrictEqual(reports, [{ full: false, cleared: [GRAFANA, host] }]);
    assert.strictEqual(hostAccess(access, host), 'open');

    const failing = browser([added, state({ ...added, clean: [CHAT, host] })], {
      broken: [GRAFANA],
    });
    const left = (await failing.flow.openHost(host)) as AppAccess;
    assert.deepStrictEqual(failing.reports, [{ full: false, cleared: [host] }]);
    assert.strictEqual(hostAccess(left, host), 'open');
    assert.strictEqual(hostAccess(left, GRAFANA), 'blocked');
  });

  it('stops when the state is unknown, off, or needs a full clear', async () => {
    assert.strictEqual(await browser([503]).flow.openHost(host), 'failed');
    assert.strictEqual(await browser([440]).flow.openHost(host), 'session');
    assert.strictEqual(await browser([state({ state: 'off' })]).flow.openHost(host), EVERY_APP);
    const turnedOff = browser([state({}), state({ state: 'off' })]);
    assert.strictEqual(await turnedOff.flow.openHost(host), EVERY_APP);
    assert.strictEqual(await browser([needed([CHAT])]).flow.openHost(host), 'failed');
    assert.strictEqual(await browser([state({})], { post: 500 }).flow.openHost(host), 'failed');
    assert.strictEqual(await browser([state({}), 440]).flow.openHost(host), 'session');
  });
});

describe('signOut', () => {
  it('closes the apps of every tab, ends the session at the server first, and clears nothing', async () => {
    const { flow, events } = browser([]);
    assert.strictEqual(await flow.signOut(), EDGE);
    assert.deepStrictEqual(events, ['clearing', 'signout', 'sign-out']);
  });

  it('goes on to the sign-out of the edge when a step fails or hangs', async () => {
    const closed = () => {
      throw new DOMException('the channel is closed', 'InvalidStateError');
    };
    const cases: [string, Options, string | null, string[]][] = [
      ['the tabs cannot be told', { clearing: closed }, EDGE, ['signout', 'sign-out']],
      [
        'the launchpad does not answer',
        { signout: closed },
        null,
        ['clearing', 'signout', 'sign-out'],
      ],
      [
        'the launchpad answers something else',
        { signout: () => json({ redirectUrl: 1 }) },
        null,
        ['clearing', 'signout', 'sign-out'],
      ],
      [
        'the own sign-out fails',
        { signOut: () => Promise.reject(new TypeError('Failed to fetch')) },
        EDGE,
        ['clearing', 'signout'],
      ],
      [
        'the own sign-out hangs',
        { signOut: () => new Promise(() => {}) },
        EDGE,
        ['clearing', 'signout'],
      ],
    ];
    for (const [name, options, address, steps] of cases) {
      const { flow, events } = browser([], options);
      assert.strictEqual(await flow.signOut(), address, name);
      assert.deepStrictEqual(events, steps, name);
    }
  });
});

describe('the lock between tabs', () => {
  it('runs inside the lock, also while it ends the sign-in', async (t) => {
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
    const deps = { locks, signOut: async () => void order.push('sign-out') };
    const { flow } = browser([state({})], deps);
    await flow.openApps(never);
    assert.deepStrictEqual(order, ['locked scout-clear', 'released']);
    assert.strictEqual(limits[0], 40_000);
    limits.length = 0;
    order.length = 0;
    await flow.signOut();
    assert.deepStrictEqual(order, ['locked scout-clear', 'sign-out', 'released']);
    assert.strictEqual(limits[0], 5_000);
    order.length = 0;
    const failing = browser([needed([CHAT])], { ...deps, broken: [CHAT] });
    await failing.flow.openApps((_, signedOut) => order.push(`ended ${signedOut}`));
    const steps = ['ended undefined', 'sign-out', 'ended true'];
    assert.deepStrictEqual(order, ['locked scout-clear', ...steps, 'released']);
  });

  it('gives up on a lock that stays taken, except for Sign out', async () => {
    const locks = {
      request: (async () => {
        throw new DOMException('timeout', 'TimeoutError');
      }) as unknown as LockManager['request'],
    };
    const { flow, events } = browser([state({})], { locks });
    assert.strictEqual(await flow.openApps(never), 'failed');
    assert.strictEqual(await flow.openHost('x.scout.test'), 'failed');
    assert.strictEqual(events.length, 0);
    await flow.signOut();
    assert.deepStrictEqual(events, ['clearing', 'signout', 'sign-out']);
  });

  it('passes on an error from inside the lock', async () => {
    const locks = {
      request: ((_: string, __: LockOptions, run: () => Promise<unknown>) =>
        run()) as LockManager['request'],
    };
    const clearing = () => {
      throw new Error('boom');
    };
    const { flow } = browser([needed([CHAT])], { locks, clearing });
    await assert.rejects(flow.openApps(never), /boom/);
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
