import assert from 'node:assert/strict';
import { afterEach, beforeEach, describe, it } from 'node:test';
import vm from 'node:vm';
import { clearStorage, emptyStorage, storagePage, storageScript } from './clearStorage';

const HOME = 'https://scout.test';
const START = { type: 'scout:clear-storage' };
const settle = () => new Promise((resolve) => setImmediate(resolve));

class Store {
  constructor(
    public items = 2,
    private stuck = false,
  ) {}
  get length() {
    return this.items;
  }
  clear() {
    if (!this.stuck) this.items = 0;
  }
}

// Copies the parts of Web Storage, IndexedDB, Cache Storage and frames that the script uses.
function appPage({
  local = new Store(),
  session = new Store(),
  framed = true,
  blocked = false,
  failing = false,
  keepsDatabase = false,
  keepsCache = false,
  listsDatabases = true,
  workers = true,
} = {}) {
  const posted: { data: unknown; target: string }[] = [];
  const listeners: ((event: object) => void)[] = [];
  const removed: string[] = [];
  let databases = [{ name: 'app' }];
  let cacheKeys = ['shell'];
  const parent = {
    postMessage: (data: object, target: string) => posted.push({ data: { ...data }, target }),
  };
  const window: Record<string, unknown> = {
    localStorage: local,
    sessionStorage: session,
    indexedDB: {
      ...(listsDatabases ? { databases: async () => databases } : {}),
      deleteDatabase: (name: string) => {
        const request: Record<string, () => void> = {};
        setImmediate(() => {
          if (blocked) return request.onblocked();
          if (failing) return request.onerror();
          if (!keepsDatabase) databases = databases.filter((database) => database.name !== name);
          request.onsuccess();
        });
        return request;
      },
    },
    caches: {
      keys: async () => cacheKeys,
      delete: async (key: string) => {
        if (!keepsCache) cacheKeys = cacheKeys.filter((name) => name !== key);
      },
    },
    navigator: workers
      ? {
          serviceWorker: {
            getRegistrations: async () => [{ unregister: async () => removed.push('worker') }],
          },
        }
      : {},
    addEventListener: (_: string, listener: (event: object) => void) => listeners.push(listener),
    Promise,
  };
  window.window = window;
  window.parent = framed ? parent : window;
  const send = async (event: object = {}) => {
    const message = { origin: HOME, source: parent, data: START, ...event };
    for (const listener of listeners) listener(message);
    for (let i = 0; i < 5; i++) await settle();
  };
  return { window, posted, listeners, removed, local, session, send };
}

// The served text of the script, in a context of its own.
const runScript = async (options?: Parameters<typeof appPage>[0]) => {
  const page = appPage(options);
  const script = await storageScript(HOME).text();
  // tsx wraps named functions in a helper that the built server does not add.
  vm.runInNewContext(`var __name = (f) => f;${script}`, page.window);
  return page;
};

const saved = new Map<string, PropertyDescriptor | undefined>();
const run = async (options?: Parameters<typeof appPage>[0]) => {
  const page = appPage(options);
  for (const [name, value] of Object.entries(page.window)) {
    if (!saved.has(name)) saved.set(name, Object.getOwnPropertyDescriptor(globalThis, name));
    Object.defineProperty(globalThis, name, { value, configurable: true, writable: true });
  }
  emptyStorage(START.type, 'scout:storage-cleared', HOME);
  return page;
};
const restoreGlobals = () => {
  for (const [name, descriptor] of saved) {
    if (descriptor) Object.defineProperty(globalThis, name, descriptor);
    else delete (globalThis as Record<string, unknown>)[name];
  }
  saved.clear();
};
const answer = (ok: boolean) => [{ data: { type: 'scout:storage-cleared', ok }, target: HOME }];

describe('storagePage', () => {
  it('has one script from its own path, and only the launchpad may frame it', async () => {
    const response = storagePage(HOME);
    assert.strictEqual(
      await response.text(),
      '<!doctype html><script src="/.scout/clear-login?script=1"></script>',
    );
    assert.strictEqual(
      response.headers.get('content-security-policy'),
      `default-src 'none'; script-src 'self'; frame-ancestors ${HOME}`,
    );
    assert.strictEqual(response.headers.get('cache-control'), 'no-store');
    assert.strictEqual(response.headers.get('content-type'), 'text/html; charset=utf-8');
  });
});

describe('the storage script', () => {
  afterEach(restoreGlobals);

  it('works as it is served', async () => {
    const page = await runScript();
    await page.send();
    assert.deepStrictEqual(page.posted, answer(true));
  });

  it('is JavaScript that is not cached', () => {
    const { headers } = storageScript(HOME);
    assert.strictEqual(headers.get('content-type'), 'text/javascript; charset=utf-8');
    assert.strictEqual(headers.get('cache-control'), 'no-store');
  });

  it("empties everything on the launchpad's message", async () => {
    const page = await run();
    await settle();
    assert.strictEqual(page.local.items, 2);
    assert.deepStrictEqual(page.posted, []);
    await page.send();
    assert.deepStrictEqual(page.posted, answer(true));
    assert.strictEqual(page.local.items + page.session.items, 0);
    assert.deepStrictEqual(page.removed, ['worker']);
  });

  it('ignores every other message', async () => {
    const page = await run();
    await page.send({ origin: 'https://evil.test' });
    await page.send({ source: {} });
    await page.send({ data: { type: 'other' } });
    await page.send({ data: null });
    assert.deepStrictEqual(page.posted, []);
    assert.strictEqual(page.local.items, 2);
    await page.send();
    assert.deepStrictEqual(page.posted, answer(true));
  });

  it('does nothing outside a frame', async () => {
    const page = await run({ framed: false });
    assert.strictEqual(page.listeners.length, 0);
  });

  it('reports storage that is left', async () => {
    const throws = new Store();
    throws.clear = () => {
      throw new Error('blocked');
    };
    for (const left of [
      { blocked: true },
      { failing: true },
      { keepsDatabase: true },
      { keepsCache: true },
      { local: new Store(1, true) },
      { session: new Store(1, true) },
      { local: throws },
    ]) {
      const page = await run(left);
      await page.send();
      assert.deepStrictEqual(page.posted, answer(false), Object.keys(left)[0]);
    }
  });

  it('works in a browser that has no service workers', async () => {
    const page = await run({ workers: false });
    await page.send();
    assert.deepStrictEqual(page.posted, answer(true));
  });

  it('fails the storage clear in a browser without indexedDB.databases', async () => {
    const page = await run({ listsDatabases: false });
    await page.send();
    assert.deepStrictEqual(page.posted, answer(false));
  });
});

describe('clearStorage', () => {
  let events: string[];
  let sent: { data: unknown; target: string }[];
  let onMessage: ((event: object) => void) | undefined;
  let onLoad: () => void;
  const inner = {
    postMessage: (data: unknown, target: string) => sent.push({ data, target }),
  };
  const page = {
    document: {
      createElement: () => ({
        contentWindow: inner,
        addEventListener: (_: string, listener: () => void) => (onLoad = listener),
        remove: () => events.push('removed'),
      }),
      body: {
        append: (frame: { src: string; hidden: boolean }) => frame.hidden && events.push(frame.src),
      },
    },
    addEventListener: (_: string, listener: (event: object) => void) => (onMessage = listener),
    removeEventListener: () => (onMessage = undefined),
  } as unknown as Window;
  const good = {
    origin: 'https://chat.scout.test',
    source: inner,
    data: { type: 'scout:storage-cleared', ok: true },
  };
  beforeEach(() => {
    events = [];
    sent = [];
  });
  afterEach(() => assert.strictEqual(onMessage, undefined));

  it('starts the frame after its load, and takes only its answer', async () => {
    const result = clearStorage(page, 'chat.scout.test', 1000);
    assert.deepStrictEqual(events, ['https://chat.scout.test/.scout/clear-login']);
    assert.deepStrictEqual(sent, []);
    onLoad();
    assert.deepStrictEqual(sent, [{ data: START, target: 'https://chat.scout.test' }]);
    onMessage!({ ...good, origin: 'https://evil.test' });
    onMessage!({ ...good, source: {} });
    onMessage!({ ...good, data: { type: 'scout:location' } });
    assert.strictEqual(events.length, 1);
    onMessage!(good);
    assert.strictEqual(await result, true);
    assert.strictEqual(events.at(-1), 'removed');
  });

  it('fails when storage is left, or no answer comes in time', async () => {
    const left = clearStorage(page, 'chat.scout.test', 1000);
    onMessage!({ ...good, data: { ...good.data, ok: false } });
    assert.strictEqual(await left, false);
    assert.strictEqual(await clearStorage(page, 'chat.scout.test', 5), false);
  });
});
