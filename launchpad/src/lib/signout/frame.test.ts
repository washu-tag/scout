import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import vm from 'node:vm';
import { startSignoutFrame } from './frame';
import { signoutScript } from './page';
import type { Recipe } from './recipes';

const LAUNCHPAD = 'https://scout.test';
type Answer = number | 'redirect' | 'error';

// A browser window as the frame script sees it. `fetch` with `redirect: 'manual'` gives a
// response of type `opaqueredirect` and status 0 for a redirect, as browsers do.
function fakeWindow(
  options: { answers?: Record<string, Answer[]>; top?: boolean; throwOn?: string } = {},
) {
  const posted: { message: Record<string, unknown>; target: string }[] = [];
  const requests: { path: string; init: RequestInit }[] = [];
  const logs: string[] = [];
  const removed: string[] = [];
  const cookieWrites: string[] = [];
  const replaced: string[] = [];
  let listener: ((event: unknown) => void) | undefined;
  const parent = {
    postMessage: (message: Record<string, unknown>, target: string) =>
      posted.push({ message, target }),
  };
  const step = (name: string) => {
    if (options.throwOn === name) throw new Error(`${name} failed`);
    removed.push(name);
  };
  const answers = options.answers ?? {};
  const w: Record<string, unknown> = {
    parent,
    document: {
      currentScript: { src: `${LAUNCHPAD}/_scout/signout.js` },
      get cookie() {
        return 'app_session=1; theme=dark';
      },
      set cookie(value: string) {
        cookieWrites.push(value);
      },
    },
    location: { pathname: '/_scout/signout' },
    history: { replaceState: (_s: unknown, _t: string, url: string) => replaced.push(url) },
    addEventListener: (type: string, handler: (event: unknown) => void) => {
      if (type === 'message') listener = handler;
    },
    fetch: async (path: string, init: RequestInit) => {
      requests.push({ path, init });
      const answer = answers[path]?.shift() ?? 200;
      if (answer === 'error') throw new TypeError('network');
      return answer === 'redirect'
        ? { type: 'opaqueredirect', status: 0 }
        : { type: 'basic', status: answer, text: async () => 'secret body' };
    },
    localStorage: { clear: () => step('localStorage') },
    sessionStorage: { clear: () => step('sessionStorage') },
    indexedDB: {
      databases: async () => [{ name: 'db-a' }, { name: 'db-b' }],
      deleteDatabase: (name: string) => {
        step(`indexedDB ${name}`);
        const request: { onsuccess?: () => void } = {};
        setImmediate(() => request.onsuccess?.());
        return request;
      },
    },
    caches: { keys: async () => ['cache-a'], delete: async (key: string) => step(`caches ${key}`) },
    navigator: {
      serviceWorker: {
        getRegistrations: async () => [{ unregister: async () => step('serviceWorker') }],
      },
    },
    console: { log: (line: string) => logs.push(line) },
  };
  if (options.top) w.parent = w;
  const send = (data: unknown, from: { source?: unknown; origin?: string } = {}) =>
    listener?.({ source: from.source ?? parent, origin: from.origin ?? LAUNCHPAD, data });
  const answered = async () => {
    for (let i = 0; i < 50; i++) {
      const answer = posted.find((p) => p.message.type === 'scout:signed-out');
      if (answer) return answer;
      await new Promise((resolve) => setImmediate(resolve));
    }
    return undefined;
  };
  return {
    w,
    posted,
    requests,
    logs,
    removed,
    cookieWrites,
    replaced,
    send,
    answered,
    hasListener: () => !!listener,
  };
}

const GRAFANA: Recipe = {
  logout: { method: 'GET', path: '/logout' },
  probe: { path: '/', signedOut: 'redirect' },
  deletesLoadBalancerCookies: false,
};

async function run(recipe: Recipe, answers: Record<string, Answer[]> = {}, throwOn?: string) {
  const frame = fakeWindow({ answers, throwOn });
  startSignoutFrame(frame.w as never);
  frame.send({ type: 'scout:sign-out', nonce: 'n-1', recipe });
  return { frame, answer: await frame.answered() };
}

describe('startSignoutFrame', () => {
  it('acts only on the parent at the launchpad origin', async (t) => {
    await t.test('top window: nothing', () => {
      const frame = fakeWindow({ top: true });
      startSignoutFrame(frame.w as never);
      assert.deepEqual(frame.posted, []);
      assert.equal(frame.hasListener(), false);
    });
    await t.test('ready goes to the launchpad origin, the query and fragment go', () => {
      const frame = fakeWindow();
      startSignoutFrame(frame.w as never);
      assert.deepEqual(frame.posted, [
        { message: { type: 'scout:signout-ready' }, target: LAUNCHPAD },
      ]);
      assert.deepEqual(frame.replaced, ['/_scout/signout']);
    });
    const ignored = [
      {
        id: 'wrong origin',
        data: { type: 'scout:sign-out', nonce: 'n', recipe: GRAFANA },
        from: { origin: 'https://grafana.scout.test' },
      },
      {
        id: 'wrong source',
        data: { type: 'scout:sign-out', nonce: 'n', recipe: GRAFANA },
        from: { source: {} },
      },
      { id: 'no nonce', data: { type: 'scout:sign-out', recipe: GRAFANA }, from: {} },
      { id: 'other type', data: { type: 'scout:location', nonce: 'n' }, from: {} },
      { id: 'no data', data: null, from: {} },
    ];
    for (const row of ignored) {
      await t.test(row.id, async () => {
        const frame = fakeWindow();
        startSignoutFrame(frame.w as never);
        frame.send(row.data, row.from);
        await new Promise((resolve) => setImmediate(resolve));
        assert.deepEqual(frame.requests, []);
      });
    }
    await t.test('a second start message is ignored', async () => {
      const { frame } = await run(GRAFANA, { '/_scout/signout': [200, 200], '/': ['redirect'] });
      const count = frame.requests.length;
      frame.send({ type: 'scout:sign-out', nonce: 'n-2', recipe: GRAFANA });
      await new Promise((resolve) => setImmediate(resolve));
      assert.equal(frame.requests.length, count);
      assert.equal(frame.posted.filter((p) => p.message.type === 'scout:signed-out').length, 1);
    });
    await t.test('the served script runs in node:vm', async () => {
      const frame = fakeWindow({ answers: { '/_scout/signout': [200, 200], '/': ['redirect'] } });
      vm.runInNewContext(signoutScript(), { window: frame.w, URL });
      frame.send({ type: 'scout:sign-out', nonce: 'n-3', recipe: GRAFANA });
      assert.deepEqual(JSON.parse(JSON.stringify((await frame.answered())?.message)), {
        type: 'scout:signed-out',
        nonce: 'n-3',
        ok: true,
      });
    });
  });

  it('recipe path rule and manual redirect', async (t) => {
    for (const path of ['//x', '/a//b', '/a\\b', 'x', '']) {
      await t.test(`refuses ${JSON.stringify(path)}`, async () => {
        const { frame, answer } = await run({ ...GRAFANA, logout: { method: 'GET', path } });
        assert.equal(answer?.message.ok, false);
        assert.deepEqual(frame.requests, []);
      });
      await t.test(`refuses probe ${JSON.stringify(path)}`, async () => {
        const { frame, answer } = await run({ ...GRAFANA, probe: { path, signedOut: 401 } });
        assert.equal(answer?.message.ok, false);
        assert.deepEqual(frame.requests, []);
      });
    }
    await t.test('accepts /x; every request is manual and same-origin', async () => {
      const { frame } = await run(
        { ...GRAFANA, logout: { method: 'POST', path: '/x' } },
        {
          '/': ['redirect'],
        },
      );
      assert.deepEqual(
        frame.requests.map((r) => [r.path, r.init.method]),
        [
          ['/_scout/signout', 'GET'],
          ['/x', 'POST'],
          ['/', 'GET'],
          ['/_scout/signout', 'GET'],
        ],
      );
      for (const request of frame.requests) {
        assert.equal(request.init.redirect, 'manual');
        assert.equal(request.init.credentials, 'same-origin');
      }
    });
  });

  it('storage removal and host cookies', async (t) => {
    await t.test('everything goes, after the logout call', async () => {
      const { frame, answer } = await run(GRAFANA, { '/': ['redirect'] });
      assert.equal(answer?.message.ok, true);
      assert.deepEqual(frame.removed, [
        'localStorage',
        'sessionStorage',
        'indexedDB db-a',
        'indexedDB db-b',
        'caches cache-a',
        'serviceWorker',
      ]);
      assert.deepEqual(frame.cookieWrites, [
        'app_session=; Path=/; Max-Age=0',
        'theme=; Path=/; Max-Age=0',
      ]);
      assert.ok(frame.cookieWrites.every((c) => !/domain/i.test(c)));
    });
    await t.test('a throwing removal: the others still run, ok is false', async () => {
      const { frame, answer } = await run(GRAFANA, { '/': ['redirect'] }, 'sessionStorage');
      assert.equal(answer?.message.ok, false);
      assert.ok(frame.removed.includes('serviceWorker'));
      assert.equal(frame.cookieWrites.length, 2);
    });
  });

  it('confirmation rule', async (t) => {
    const LB: Recipe = {
      logout: { method: 'GET', path: '/logout/' },
      deletesLoadBalancerCookies: true,
    };
    const NO_PROBE: Recipe = {
      logout: { method: 'GET', path: '/auth/logout' },
      deletesLoadBalancerCookies: false,
    };
    const rows: { id: string; recipe: Recipe; answers: Record<string, Answer[]>; ok: boolean }[] = [
      { id: 'probe redirect', recipe: GRAFANA, answers: { '/': ['redirect'] }, ok: true },
      { id: 'probe still 200', recipe: GRAFANA, answers: { '/': [200] }, ok: false },
      {
        id: 'probe 401',
        recipe: { ...GRAFANA, probe: { path: '/api/v1/session', signedOut: 401 } },
        answers: { '/api/v1/session': [401] },
        ok: true,
      },
      { id: 'probe network error', recipe: GRAFANA, answers: { '/': ['error'] }, ok: false },
      {
        id: 'shared login lost (second check 401)',
        recipe: GRAFANA,
        answers: { '/': ['redirect'], '/_scout/signout': [200, 401] },
        ok: false,
      },
      {
        id: 'load-balancer rule 200 then redirect',
        recipe: LB,
        answers: { '/_scout/signout': [200, 'redirect'] },
        ok: true,
      },
      {
        id: 'load-balancer rule 200 then 200',
        recipe: LB,
        answers: { '/_scout/signout': [200, 200] },
        ok: false,
      },
      {
        id: 'load-balancer rule redirect first',
        recipe: LB,
        answers: { '/_scout/signout': ['redirect', 'redirect'] },
        ok: false,
      },
      {
        id: 'no probe, logout answered',
        recipe: NO_PROBE,
        answers: { '/auth/logout': [500] },
        ok: true,
      },
      {
        id: 'no probe, logout network error',
        recipe: NO_PROBE,
        answers: { '/auth/logout': ['error'] },
        ok: false,
      },
    ];
    for (const row of rows) {
      await t.test(row.id, async () => {
        const { answer } = await run(row.recipe, row.answers);
        assert.equal(answer?.message.ok, row.ok);
      });
    }
  });

  it('answer ok and status-only logs', async () => {
    const { frame, answer } = await run(GRAFANA, { '/': ['redirect'] });
    assert.deepEqual(answer, {
      message: { type: 'scout:signed-out', nonce: 'n-1', ok: true },
      target: LAUNCHPAD,
    });
    assert.deepEqual(frame.logs, [
      '[scout-signout-frame] before 200',
      '[scout-signout-frame] logout 200',
      '[scout-signout-frame] probe redirect',
      '[scout-signout-frame] after 200',
      '[scout-signout-frame] result true',
    ]);
    assert.ok(frame.logs.every((line) => !line.includes('secret body')));
  });
});
