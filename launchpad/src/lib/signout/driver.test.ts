import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import {
  acceptMessage,
  browserSignOutEnv,
  createSignOutFrame,
  onPageShow,
  reloadOnPageShow,
  rememberNotebooksServer,
  rememberServer,
  runSignOut,
  serverList,
  SERVER_LIST_KEY,
  shellSignOut,
  type SignOutEnv,
} from './driver';
import type { SignOutHost } from './hosts';
import { recipeFor, userServerRecipe } from './recipes';

// Runs `run` with `window` set to a fake browser window, as the shell's code reads it.
function withWindow(fake: object, run: () => void) {
  const g = globalThis as { window?: unknown };
  const saved = g.window;
  g.window = fake;
  try {
    run();
  } finally {
    if (saved === undefined) delete g.window;
    else g.window = saved;
  }
}

const END =
  'https://keycloak.scout.test/realms/scout/protocol/openid-connect/logout?client_id=launchpad';
const host = (name: string, signOut: SignOutHost['signOut']): SignOutHost => ({
  host: `${name}.scout.test`,
  signOut,
  recipe: recipeFor(signOut, 'on-prem'),
});
const GRAFANA = host('grafana', 'grafana');
const XNAT = host('xnat', 'xnat');
const HUB = host('jupyter', 'jupyterhub');

interface FakeFrame {
  url: string;
  win: {
    posted: { message: Record<string, unknown>; target: string }[];
    postMessage(m: Record<string, unknown>, t: string): void;
  };
  removed: boolean;
}

// A fake clock and browser: timers run only when the test advances the clock.
function harness(options: { servers?: unknown; fetch?: () => Promise<Response> } = {}) {
  let now = 0;
  let uuid = 0;
  const timers: { at: number; fn: () => void }[] = [];
  const frames: FakeFrame[] = [];
  const events: string[] = [];
  const logs: string[] = [];
  const store = new Map<string, string>();
  if (options.servers !== undefined) store.set(SERVER_LIST_KEY, JSON.stringify(options.servers));
  let listener: ((event: { source: unknown; origin: string; data: unknown }) => void) | undefined;
  let replacedAt: number | undefined;
  const env: SignOutEnv = {
    coverPage: () => events.push('cover'),
    createFrame: (url) => {
      const frame: FakeFrame = {
        url,
        removed: false,
        win: {
          posted: [],
          postMessage(message, target) {
            this.posted.push({ message, target });
          },
        },
      };
      frames.push(frame);
      events.push(`frame ${url}`);
      return {
        window: frame.win,
        remove: () => {
          frame.removed = true;
        },
      };
    },
    listen: (handler) => {
      listener = handler;
      return () => {
        listener = undefined;
      };
    },
    randomUUID: () => `nonce-${++uuid}`,
    now: () => now,
    setTimeout: (fn, ms) => {
      timers.push({ at: now + ms, fn });
    },
    fetch: async (url) => {
      events.push(`fetch ${url} at ${now}`);
      return options.fetch
        ? options.fetch()
        : Response.json({ redirectUrl: END, keycloak: 'ended' });
    },
    replace: (url) => {
      events.push(`replace ${url}`);
      replacedAt = now;
    },
    log: (line) => logs.push(line),
    storage: { getItem: (k) => store.get(k) ?? null, setItem: (k, v) => void store.set(k, v) },
  };
  const flush = async () => {
    for (let i = 0; i < 5; i++) await new Promise((resolve) => setImmediate(resolve));
  };
  const advance = async (ms: number) => {
    const end = now + ms;
    for (;;) {
      await flush();
      const due = timers.filter((t) => t.at <= end).sort((a, b) => a.at - b.at)[0];
      if (!due) break;
      timers.splice(timers.indexOf(due), 1);
      now = due.at;
      due.fn();
    }
    now = end;
    await flush();
  };
  const send = (i: number, data: unknown, from: { source?: unknown; origin?: string } = {}) =>
    listener?.({
      source: from.source ?? frames[i].win,
      origin: from.origin ?? new URL(frames[i].url).origin,
      data,
    });
  const start = (i: number) =>
    frames[i].win.posted.find((p) => p.message.type === 'scout:sign-out');
  const ready = (i: number) => send(i, { type: 'scout:signout-ready' });
  const answer = (i: number, ok = true) =>
    send(i, { type: 'scout:signed-out', nonce: start(i)?.message.nonce, ok });
  return {
    env,
    frames,
    events,
    logs,
    store,
    advance,
    flush,
    send,
    start,
    ready,
    answer,
    replacedAt: () => replacedAt,
  };
}

describe('runSignOut', () => {
  it('overlay and app frames go first', async () => {
    const h = harness();
    const done = runSignOut(h.env, [GRAFANA], END);
    assert.deepEqual(h.events, ['cover', 'frame https://grafana.scout.test/_scout/signout']);
    await h.advance(5_000);
    await done;
  });

  it('one sandboxed frame per host and server entry', async () => {
    const h = harness({
      servers: [
        { origin: 'https://jupyter.scout.test', prefix: '/user/ada/' },
        { origin: 'https://jupyter.scout.test', prefix: '/user/ada/second/' },
      ],
    });
    const done = runSignOut(h.env, [GRAFANA, HUB], END);
    assert.deepEqual(
      h.frames.map((f) => f.url),
      [
        'https://grafana.scout.test/_scout/signout',
        'https://jupyter.scout.test/_scout/signout',
        'https://jupyter.scout.test/_scout/signout',
        'https://jupyter.scout.test/_scout/signout',
      ],
    );
    await h.advance(20_000);
    await done;

    const appended: Record<string, unknown>[] = [];
    const element: Record<string, unknown> = {
      setAttribute: (k: string, v: string) => (element[k] = v),
      remove: () => (element.gone = true),
      contentWindow: { id: 'w' },
    };
    const doc = {
      createElement: (tag: string) => (assert.equal(tag, 'iframe'), element),
      body: { appendChild: (e: Record<string, unknown>) => appended.push(e) },
    };
    const frame = createSignOutFrame(doc as never, 'https://grafana.scout.test/_scout/signout');
    assert.equal(element.sandbox, 'allow-scripts allow-same-origin');
    assert.equal(element.hidden, true);
    assert.equal(element.src, 'https://grafana.scout.test/_scout/signout');
    assert.equal(appended.length, 1);
    assert.deepEqual(frame.window, { id: 'w' });
    frame.remove();
    assert.equal(element.gone, true);
  });

  it('message filter by window, origin, nonce, once', async (t) => {
    const win = {};
    const frame = {
      window: win,
      origin: 'https://grafana.scout.test',
      nonce: 'n-1',
      started: true,
      result: undefined,
    };
    const rows = [
      {
        id: 'ready',
        event: { source: win, origin: frame.origin, data: { type: 'scout:signout-ready' } },
        kind: 'ready',
      },
      {
        id: 'answer',
        event: {
          source: win,
          origin: frame.origin,
          data: { type: 'scout:signed-out', nonce: 'n-1', ok: true },
        },
        kind: 'answer',
      },
      {
        id: 'wrong window',
        event: { source: {}, origin: frame.origin, data: { type: 'scout:signout-ready' } },
        kind: null,
      },
      {
        id: 'wrong origin',
        event: {
          source: win,
          origin: 'https://xnat.scout.test',
          data: { type: 'scout:signout-ready' },
        },
        kind: null,
      },
      {
        id: 'wrong nonce',
        event: {
          source: win,
          origin: frame.origin,
          data: { type: 'scout:signed-out', nonce: 'n-2', ok: true },
        },
        kind: null,
      },
      { id: 'no data', event: { source: win, origin: frame.origin, data: null }, kind: null },
    ];
    for (const row of rows) {
      await t.test(row.id, () =>
        assert.equal(acceptMessage([frame], row.event)?.kind ?? null, row.kind),
      );
    }
    await t.test('a second answer is not counted', () => {
      const answered = { ...frame, result: 'confirmed' as const };
      assert.equal(acceptMessage([answered], rows[1].event), null);
    });
    await t.test('an answer before the start message is not counted', () => {
      assert.equal(acceptMessage([{ ...frame, started: false }], rows[1].event), null);
    });
    await t.test('end to end: only the right window, origin and nonce count', async () => {
      const h = harness();
      const done = runSignOut(h.env, [GRAFANA, XNAT], END);
      h.send(0, { type: 'scout:signout-ready' }, { origin: 'https://xnat.scout.test' });
      h.send(0, { type: 'scout:signout-ready' }, { source: h.frames[1].win });
      assert.equal(h.start(0), undefined);
      h.ready(0);
      assert.deepEqual(h.start(0), {
        message: { type: 'scout:sign-out', nonce: 'nonce-1', recipe: GRAFANA.recipe },
        target: 'https://grafana.scout.test',
      });
      h.send(0, { type: 'scout:signed-out', nonce: 'nonce-2', ok: true });
      h.answer(0);
      h.answer(0, false);
      await h.advance(5_000);
      await done;
      assert.ok(h.logs.some((l) => l.startsWith('[scout-signout] grafana.scout.test confirmed')));
    });
  });

  it('late frames count as not confirmed', async () => {
    const h = harness();
    const done = runSignOut(h.env, [GRAFANA, XNAT, host('chat', 'open-webui')], END);
    h.ready(1);
    h.ready(2);
    h.answer(2, false);
    await h.advance(1_999);
    assert.deepEqual(h.logs, ['[scout-signout] chat.scout.test not-confirmed 0']);
    await h.advance(1);
    assert.deepEqual(h.logs.slice(1).sort(), [
      '[scout-signout] grafana.scout.test no-answer 2000',
      '[scout-signout] xnat.scout.test no-answer 2000',
    ]);
    await h.advance(3_000);
    await done;
    assert.ok(h.events.includes(`replace ${END}`));
  });

  it('server call after every frame', async () => {
    const h = harness();
    const done = runSignOut(h.env, [GRAFANA, HUB], END);
    h.ready(0);
    h.answer(0);
    h.ready(1);
    await h.advance(2_000);
    assert.ok(!h.events.some((e) => e.startsWith('fetch')));
    await h.advance(5_000);
    h.answer(1);
    await h.advance(0);
    await done;
    assert.deepEqual(
      h.events.filter((e) => e.startsWith('fetch') || e.startsWith('replace')),
      ['fetch /api/signout at 7000', `replace ${END}`],
    );
  });

  it('end address whatever the server answered', async (t) => {
    const rows: { id: string; fetch: () => Promise<Response>; to: string }[] = [
      {
        id: 'ended',
        fetch: async () => Response.json({ redirectUrl: 'https://a.test/end', keycloak: 'ended' }),
        to: 'https://a.test/end',
      },
      {
        id: 'not-ended',
        fetch: async () =>
          Response.json({ redirectUrl: 'https://a.test/end', keycloak: 'not-ended' }),
        to: 'https://a.test/end',
      },
      { id: '500', fetch: async () => new Response('oops', { status: 500 }), to: END },
      { id: 'network error', fetch: async () => Promise.reject(new TypeError('network')), to: END },
      { id: 'no answer', fetch: () => new Promise<Response>(() => {}), to: END },
      { id: 'no redirectUrl', fetch: async () => Response.json({ redirectUrl: null }), to: END },
    ];
    for (const row of rows) {
      await t.test(row.id, async () => {
        const h = harness({ fetch: row.fetch });
        const done = runSignOut(h.env, [], END);
        await h.advance(3_000);
        await done;
        assert.deepEqual(
          h.events.filter((e) => e.startsWith('replace')),
          [`replace ${row.to}`],
        );
      });
    }
    await t.test('no end address configured: the sign-in page, never /', async () => {
      const h = harness({ fetch: async () => new Response('', { status: 500 }) });
      const done = runSignOut(h.env, [], '');
      await h.advance(3_000);
      await done;
      assert.deepEqual(
        h.events.filter((e) => e.startsWith('replace')),
        ['replace /api/auth/signin'],
      );
    });
  });

  it('replace within 5 s or 17 s', async (t) => {
    await t.test('no Notebooks, 20 silent frames, silent server: 5 s', async () => {
      const hosts = Array.from({ length: 20 }, (_, i) => host(`app${i}`, 'grafana'));
      const h = harness({ fetch: () => new Promise<Response>(() => {}) });
      const done = runSignOut(h.env, hosts, END);
      await h.advance(5_000);
      await done;
      assert.equal(h.replacedAt(), 5_000);
    });
    await t.test('Notebooks hub ready at the last moment, never answers: 17 s', async () => {
      const h = harness({
        fetch: () => new Promise<Response>(() => {}),
        servers: [{ origin: 'https://ada.jupyter.scout.test', prefix: '/user/ada/' }],
      });
      const done = runSignOut(h.env, [HUB], END);
      await h.advance(1_999);
      h.ready(0);
      await h.advance(15_001);
      await done;
      assert.equal(h.replacedAt(), 17_000);
    });
  });

  it('hub after user servers on stored origins', async () => {
    const h = harness({
      servers: [
        { origin: 'https://ada.jupyter.scout.test', prefix: '/user/ada/' },
        { origin: 'https://ada.jupyter.scout.test', prefix: '/user/ada/other/' },
      ],
    });
    const done = runSignOut(h.env, [HUB], END);
    assert.deepEqual(
      h.frames.map((f) => f.url),
      [
        'https://jupyter.scout.test/_scout/signout',
        'https://ada.jupyter.scout.test/_scout/signout',
        'https://ada.jupyter.scout.test/_scout/signout',
      ],
    );
    h.ready(0);
    h.ready(1);
    h.ready(2);
    assert.equal(h.start(0), undefined, 'the hub waits');
    assert.deepEqual(h.start(1)?.message.recipe, userServerRecipe('/user/ada/'));
    h.answer(1);
    await h.flush();
    assert.equal(h.start(0), undefined, 'the hub waits for every user server');
    await h.advance(2_000);
    assert.ok(h.start(0), 'the hub starts at 2 s at the latest');
    h.answer(0);
    await h.advance(3_000);
    await done;
    assert.deepEqual(JSON.parse(h.store.get(SERVER_LIST_KEY)!), [
      { origin: 'https://ada.jupyter.scout.test', prefix: '/user/ada/other/' },
    ]);
  });

  it('hub after user servers on stored origins: a hub ready after the servers starts at once', async () => {
    const h = harness();
    const done = runSignOut(h.env, [HUB], END);
    await h.advance(500);
    assert.equal(h.start(0), undefined);
    h.ready(0);
    assert.ok(h.start(0), 'the hub starts as soon as it is ready');
    h.answer(0);
    await h.advance(3_000);
    await done;
    assert.deepEqual(h.logs, ['[scout-signout] jupyter.scout.test confirmed 500']);
  });

  it('one console line per frame', async () => {
    const h = harness();
    const done = runSignOut(h.env, [GRAFANA, XNAT], END);
    h.ready(0);
    h.answer(0);
    await h.advance(5_000);
    await done;
    assert.deepEqual(h.logs, [
      '[scout-signout] grafana.scout.test confirmed 0',
      '[scout-signout] xnat.scout.test no-answer 2000',
    ]);
  });
});

describe('server list', () => {
  it('server list store and drop', async (t) => {
    const storage = () => {
      const map = new Map<string, string>();
      return {
        map,
        getItem: (k: string) => map.get(k) ?? null,
        setItem: (k: string, v: string) => void map.set(k, v),
      };
    };
    await t.test('a Notebooks location under /user/<name>/ is stored once', () => {
      const s = storage();
      rememberServer(
        s,
        'https://ada.jupyter.scout.test',
        'https://ada.jupyter.scout.test/user/ada/lab/tree/x.ipynb',
      );
      rememberServer(
        s,
        'https://ada.jupyter.scout.test',
        'https://ada.jupyter.scout.test/user/ada/tree',
      );
      assert.deepEqual(serverList(s).read(), [
        { origin: 'https://ada.jupyter.scout.test', prefix: '/user/ada/' },
      ]);
    });
    await t.test('other paths, other origins and bad addresses are not stored', () => {
      const s = storage();
      rememberServer(s, 'https://jupyter.scout.test', 'https://jupyter.scout.test/hub/home');
      rememberServer(s, 'https://jupyter.scout.test', 'https://evil.test/user/ada/');
      rememberServer(s, 'https://jupyter.scout.test', 'not a url');
      assert.deepEqual(serverList(s).read(), []);
    });
    await t.test('a stored list that is not a list of entries reads as empty', () => {
      for (const value of ['{', '{"a":1}', '[{"origin":"x","prefix":"/user/a/"}]', '[1]']) {
        const s = storage();
        s.setItem(SERVER_LIST_KEY, value);
        assert.deepEqual(serverList(s).read(), [], value);
      }
    });
    await t.test('only a Notebooks chip frame adds a user server', () => {
      const s = storage();
      const href = 'https://ada.jupyter.scout.test/user/ada/lab';
      rememberNotebooksServer(
        s,
        [GRAFANA, HUB],
        'https://grafana.scout.test/',
        'https://ada.jupyter.scout.test',
        href,
      );
      rememberNotebooksServer(
        s,
        [GRAFANA, HUB],
        'not a url',
        'https://ada.jupyter.scout.test',
        href,
      );
      assert.deepEqual(serverList(s).read(), []);
      rememberNotebooksServer(
        s,
        [GRAFANA, HUB],
        'https://jupyter.scout.test/hub/',
        'https://ada.jupyter.scout.test',
        href,
      );
      assert.deepEqual(serverList(s).read(), [
        { origin: 'https://ada.jupyter.scout.test', prefix: '/user/ada/' },
      ]);
    });
    await t.test('drop removes only that entry', () => {
      const s = storage();
      const list = serverList(s);
      list.add({ origin: 'https://a.test', prefix: '/user/a/' });
      list.add({ origin: 'https://b.test', prefix: '/user/b/' });
      list.drop({ origin: 'https://a.test', prefix: '/user/a/' });
      assert.deepEqual(list.read(), [{ origin: 'https://b.test', prefix: '/user/b/' }]);
    });
  });
});

describe('onPageShow', () => {
  it('persisted pageshow reloads', () => {
    let reloads = 0;
    onPageShow({ persisted: false }, () => reloads++);
    assert.equal(reloads, 0);
    onPageShow({ persisted: true }, () => reloads++);
    assert.equal(reloads, 1);
  });

  it('reloadOnPageShow listens for pageshow until the cleanup', () => {
    let reloads = 0;
    let listener: ((event: { persisted: boolean }) => void) | null = null;
    withWindow(
      {
        addEventListener: (type: string, h: typeof listener) =>
          type === 'pageshow' && (listener = h),
        removeEventListener: (type: string, h: typeof listener) =>
          type === 'pageshow' && h === listener && (listener = null),
        location: { reload: () => reloads++ },
      },
      () => {
        const cleanup = reloadOnPageShow();
        listener!({ persisted: false });
        assert.equal(reloads, 0);
        listener!({ persisted: true });
        assert.equal(reloads, 1);
        cleanup();
        assert.equal(listener, null);
      },
    );
  });
});

describe('browserSignOutEnv', () => {
  it('wires the sign-out steps to the browser window', async () => {
    const calls: string[] = [];
    const listeners: unknown[] = [];
    const element: Record<string, unknown> = {
      setAttribute: (k: string, v: string) => (element[k] = v),
      remove: () => calls.push('remove'),
      contentWindow: 'frame-window',
    };
    const w = {
      document: { createElement: () => element, body: { appendChild: () => calls.push('append') } },
      addEventListener: (type: string, h: unknown) => (
        calls.push(`add ${type}`), listeners.push(h)
      ),
      removeEventListener: (type: string, h: unknown) =>
        calls.push(`remove ${type} ${listeners.includes(h)}`),
      crypto: { randomUUID: () => 'uuid-1' },
      setTimeout: (fn: () => void, ms: number) => (calls.push(`timer ${ms}`), fn()),
      fetch: async (url: string) => (calls.push(`fetch ${url}`), new Response('{}')),
      location: { replace: (url: string) => calls.push(`replace ${url}`) },
      console: { info: (line: string) => calls.push(`log ${line}`) },
      localStorage: { getItem: () => null, setItem: () => {} },
    };
    let covered = 0;
    const env = browserSignOutEnv(w as never, () => covered++);
    env.coverPage();
    assert.equal(covered, 1);
    assert.equal(
      env.createFrame('https://grafana.scout.test/_scout/signout').window,
      'frame-window',
    );
    const handler = () => {};
    env.listen(handler)();
    assert.equal(env.randomUUID(), 'uuid-1');
    assert.ok(Math.abs(env.now() - Date.now()) < 1000);
    env.setTimeout(() => calls.push('fired'), 5);
    await env.fetch('/api/signout', {});
    env.replace('https://end.test');
    env.log('line');
    assert.equal(env.storage, w.localStorage);
    assert.deepEqual(calls, [
      'append',
      'add message',
      'remove message true',
      'timer 5',
      'fired',
      'fetch /api/signout',
      'replace https://end.test',
      'log line',
    ]);
  });
});

describe('shellSignOut', () => {
  it('covers the page, then runs the steps, once per page', async () => {
    const calls: string[] = [];
    let replaced: (url: string) => void = () => {};
    const done = new Promise<string>((resolve) => (replaced = resolve));
    const w = {
      document: { createElement: () => ({}), body: { appendChild: () => {} } },
      addEventListener: () => {},
      removeEventListener: () => {},
      crypto: { randomUUID: () => 'uuid-1' },
      setTimeout: () => {},
      fetch: async (url: string) => (calls.push(`fetch ${url}`), new Response('{}')),
      location: { replace: (url: string) => (calls.push('replace'), replaced(url)) },
      console: { info: () => {} },
      localStorage: { getItem: () => null, setItem: () => {} },
    };
    const running = { current: false };
    const signOut = shellSignOut(running, [], 'https://auth.scout.test/oauth2/sign_out', {
      flushSync: (render) => (calls.push('flush start'), render(), calls.push('flush end')),
      setMenu: (menu) => calls.push(`menu ${menu}`),
      setSigningOut: (on) => calls.push(`overlay ${on}`),
    });
    withWindow(w, () => {
      signOut();
      signOut();
    });
    assert.equal(await done, 'https://auth.scout.test/oauth2/sign_out');
    assert.equal(running.current, true);
    assert.deepEqual(calls, [
      'flush start',
      'menu null',
      'overlay true',
      'flush end',
      'fetch /api/signout',
      'replace',
    ]);
  });
});

// Next.js 16 still supports browsers without Promise.withResolvers (Chrome and Edge 111-118,
// Safari 16.4-17.3, Firefox 111-120) and without URL.parse (Chrome and Firefox before 126,
// Safari before 18).
describe('older browsers', () => {
  function without<T extends object>(owner: T, name: keyof T) {
    const saved = owner[name];
    delete owner[name];
    return () => {
      owner[name] = saved;
    };
  }

  it('Sign out reaches location.replace without Promise.withResolvers', async () => {
    const restore = without(Promise, 'withResolvers');
    const h = harness();
    try {
      const run = runSignOut(h.env, [GRAFANA], END);
      h.ready(0);
      h.answer(0);
      await h.advance(0);
      await run;
    } finally {
      restore();
    }
    assert.ok(h.events.includes(`replace ${END}`), h.events.join('\n'));
  });

  it('a scout:location without URL.parse still adds the user server', () => {
    const restore = without(URL, 'parse');
    const store = new Map<string, string>();
    const storage = {
      getItem: (k: string) => store.get(k) ?? null,
      setItem: (k: string, v: string) => void store.set(k, v),
    };
    try {
      rememberNotebooksServer(
        storage,
        [HUB],
        'https://jupyter.scout.test/hub/',
        'https://jupyter.scout.test',
        'https://jupyter.scout.test/user/alice/lab',
      );
      rememberNotebooksServer(
        storage,
        [HUB],
        'not a url',
        'https://x.test',
        'https://x.test/user/b/',
      );
    } finally {
      restore();
    }
    assert.deepEqual(JSON.parse(store.get(SERVER_LIST_KEY) ?? '[]'), [
      { origin: 'https://jupyter.scout.test', prefix: '/user/alice/' },
    ]);
  });
});
