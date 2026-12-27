import assert from 'node:assert/strict';
import { afterEach, beforeEach, describe, it, mock } from 'node:test';
import {
  clearState,
  markerAfterClear,
  parseReport,
  type ClearContext,
  type ClearMarker,
  type ClearReport,
} from './clearState';

const NOW = 1_800_000_000_000;
const DAY = 24 * 3600_000;
const context: ClearContext = {
  launchpadHost: 'scout.test',
  catalogHosts: ['grafana.scout.test', 'jupyter.scout.test'],
  hubs: [{ host: 'jupyter.scout.test', basePath: '/', userHosts: true }],
  now: NOW,
};
const alice: ClearMarker = {
  v: 1,
  user: 'alice',
  username: 'alice',
  clearedAt: NOW - DAY,
  clean: ['grafana', 'jupyter', 'extra'],
  pending: [],
};
const oldNotebook = { host: 'carol.jupyter.scout.test', user: 'carol', since: NOW - DAY };
const report = (over: Partial<ClearReport> = {}): ClearReport => ({
  signin: true,
  full: true,
  cleared: [],
  failed: [],
  ...over,
});

describe('clearState', () => {
  it('needs a full clear without a marker', () => {
    const { state, clean, targets } = clearState(null, 'alice', false, context);
    assert.strictEqual(state, 'needed');
    assert.deepStrictEqual(clean, []);
    assert.deepStrictEqual(targets, [
      { host: 'grafana.scout.test', storage: true },
      { host: 'jupyter.scout.test', storage: true },
    ]);
  });

  it("clears everything of the earlier user, and that user's notebook login", () => {
    for (const signin of [true, false]) {
      const { state, clean, targets } = clearState(alice, 'bob', signin, context);
      const name = `signin ${signin}`;
      assert.strictEqual(state, 'needed', name);
      assert.deepStrictEqual(clean, [], name);
      const hosts = [
        { host: 'grafana.scout.test', storage: true },
        { host: 'jupyter.scout.test', storage: true },
        { host: 'extra.scout.test', storage: true, once: true },
        { host: 'alice.jupyter.scout.test', user: 'alice', storage: true },
      ];
      assert.deepStrictEqual(targets, hosts, name);
    }
  });

  it("clears the earlier user's notebook login on the hub's host when users have no host", () => {
    const paths = { ...context, hubs: [{ ...context.hubs[0], userHosts: false }] };
    const { targets } = clearState(alice, 'bob', true, paths);
    const login = { host: 'jupyter.scout.test', user: 'alice', storage: true };
    assert.deepStrictEqual(targets.at(-1), login);
  });

  it('keeps the storage of the same user at a new sign-in', () => {
    const { state, targets } = clearState(alice, 'alice', true, context);
    assert.strictEqual(state, 'needed');
    assert.ok(targets.length === 4 && targets.every((target) => !target.storage));
  });

  it('does not clear again within two minutes for the same user only', () => {
    const recent = { ...alice, clearedAt: NOW - 119_000 };
    assert.strictEqual(clearState(recent, 'alice', true, context).state, 'done');
    assert.strictEqual(clearState(recent, 'bob', true, context).state, 'needed');
    assert.strictEqual(clearState(recent, undefined, true, context).state, 'needed');
    const older = { ...alice, clearedAt: NOW - 120_000 };
    assert.strictEqual(clearState(older, 'alice', true, context).state, 'needed');
  });

  it('is done for the user of the marker when every catalog host is clean', () => {
    const result = clearState(alice, 'alice', false, context);
    assert.strictEqual(result.state, 'done');
    assert.deepStrictEqual(result.targets, []);
    assert.strictEqual(result.all.length, 4);
  });

  it('clears only a host that is not clean and a pending notebook login', () => {
    const marker = { ...alice, clean: ['jupyter'], pending: [oldNotebook] };
    const result = clearState(marker, 'alice', false, context);
    assert.strictEqual(result.state, 'partial');
    assert.deepStrictEqual(result.clean, ['jupyter.scout.test']);
    assert.deepStrictEqual(result.targets, [
      { host: 'grafana.scout.test', storage: true },
      { host: 'carol.jupyter.scout.test', user: 'carol', storage: true },
    ]);
  });

  it('does not trust a clear that lies in the future', () => {
    const marker = { ...alice, clearedAt: NOW + 1000 };
    assert.strictEqual(clearState(marker, 'alice', true, context).state, 'needed');
  });

  it("names the session user's own notebook host", () => {
    const own = (username?: string) =>
      clearState(alice, 'alice', false, context, username).notebooks;
    assert.deepStrictEqual(own('a.b'), [
      { hub: 'jupyter.scout.test', host: 'u-ab--2e7336d.jupyter.scout.test', user: 'a.b' },
    ]);
    assert.deepStrictEqual(own(), [{ hub: 'jupyter.scout.test' }]);
    const paths = { ...context, hubs: [{ ...context.hubs[0], userHosts: false }] };
    assert.deepStrictEqual(clearState(alice, 'alice', false, paths, 'alice').notebooks, []);
  });

  it('clears an own notebook host that is clean only once, as that user', () => {
    const marker = { ...alice, clean: [...alice.clean, 'alice.jupyter'] };
    const { targets } = clearState(marker, 'bob', true, context);
    assert.deepStrictEqual(
      targets.filter(({ host }) => host.startsWith('alice.')),
      [{ host: 'alice.jupyter.scout.test', user: 'alice', storage: true }],
    );
  });

  it('forgets a pending notebook login after 14 days', () => {
    const marker = { ...alice, pending: [{ ...oldNotebook, since: NOW - 14 * DAY }] };
    assert.strictEqual(clearState(marker, 'alice', false, context).state, 'done');
    const younger = { ...alice, pending: [{ ...oldNotebook, since: NOW - 14 * DAY + 1 }] };
    assert.strictEqual(clearState(younger, 'alice', false, context).state, 'partial');
  });
});

describe('markerAfterClear', () => {
  let warnings: string[];
  beforeEach(() => {
    warnings = [];
    mock.method(console, 'warn', (line: string) => warnings.push(line));
  });
  afterEach(() => mock.restoreAll());
  const after = (
    marker: ClearMarker | null,
    user: string,
    username: string | undefined,
    change: Partial<ClearReport> = {},
    ctx = context,
  ) => {
    const next = markerAfterClear(marker, user, username, report(change), ctx);
    assert.ok(typeof next === 'object', String(next));
    return next;
  };
  const grafana = { host: 'grafana.scout.test', storage: true };
  const aliceNotebook = { host: 'alice.jupyter.scout.test', user: 'alice', storage: true };

  it('starts a new user with only the hosts whose storage was cleared', () => {
    const marker = after(alice, 'bob', 'bob', {
      cleared: [grafana, { host: 'extra.scout.test', storage: false }],
      failed: [{ host: 'jupyter.scout.test', storage: true }, aliceNotebook],
    });
    assert.deepStrictEqual(marker, {
      v: 1,
      user: 'bob',
      username: 'bob',
      clearedAt: NOW,
      clean: ['grafana'],
      pending: [{ host: 'alice.jupyter.scout.test', user: 'alice', since: NOW }],
    });
  });

  it("keeps the same user's clean hosts when a clear failed", () => {
    const marker = after(alice, 'alice', undefined, {
      failed: [
        { ...grafana, storage: false },
        { ...aliceNotebook, storage: false },
      ],
    });
    assert.deepStrictEqual(marker.clean, alice.clean);
    assert.deepStrictEqual(marker.pending, []);
    assert.strictEqual(marker.username, 'alice');
  });

  it('adds a host after a partial clear without counting it as a full one', () => {
    const before = { ...alice, clean: ['jupyter'], pending: [oldNotebook] };
    const marker = after(before, 'alice', 'alice', {
      full: false,
      cleared: [grafana, { ...oldNotebook, storage: true }],
    });
    assert.deepStrictEqual(marker.clean, ['jupyter', 'grafana']);
    assert.deepStrictEqual(marker.pending, []);
    assert.strictEqual(marker.clearedAt, alice.clearedAt);
  });

  it('keeps the first time of a pending login that failed again', () => {
    const marker = after({ ...alice, pending: [oldNotebook] }, 'alice', 'alice', {
      full: false,
      failed: [{ ...oldNotebook, storage: true }],
    });
    assert.deepStrictEqual(marker.pending, [oldNotebook]);

    const own = { host: 'alice.jupyter.scout.test', user: 'alice', since: NOW - DAY };
    const next = after({ ...alice, pending: [own] }, 'bob', undefined, {
      failed: [{ ...own, storage: true }],
    });
    assert.deepStrictEqual(next.pending, [own]);
  });

  it('takes a pending login only for the notebook login it listed itself', () => {
    const made = [
      { host: 'x.grafana.scout.test', user: 'nobody', storage: true },
      { host: 'x.jupyter.scout.test', user: 'alice', storage: true },
      { host: 'alice.jupyter.scout.test', user: 'nobody', storage: true },
    ];
    assert.deepStrictEqual(after(alice, 'bob', 'bob', { failed: made }).pending, []);
    assert.deepStrictEqual(after(null, 'bob', 'bob', { failed: [aliceNotebook] }).pending, []);
  });

  it('refuses a partial report for another user or without a marker', () => {
    for (const marker of [alice, null]) {
      const next = markerAfterClear(marker, 'bob', 'bob', report({ full: false }), context);
      assert.strictEqual(next, 'other-user', marker ? 'another user' : 'no marker');
    }
  });

  it('adds the own notebook host, and never the one of another user', () => {
    const marker = after(alice, 'alice', 'alice', {
      full: false,
      cleared: [aliceNotebook, { ...oldNotebook, storage: true }],
    });
    assert.deepStrictEqual(marker.clean, [...alice.clean, 'alice.jupyter']);
  });

  it('stops trusting a clean host outside the catalog whose clear failed', () => {
    const failed = ['grafana', 'jupyter', 'extra'].map((label) => ({
      host: `${label}.scout.test`,
      storage: false,
    }));
    const one = { ...context, catalogHosts: ['grafana.scout.test'] };
    const marker = after(alice, 'alice', 'alice', { failed }, one);
    assert.deepStrictEqual(marker.clean, ['grafana', 'jupyter']);
  });

  it('keeps the 20 newest clean hosts outside the catalog', () => {
    const opened = Array.from({ length: 20 }, (_, i) => `opened-${i}`);
    const before = { ...alice, clean: ['opened-0', 'grafana', 'jupyter', ...opened.slice(1)] };
    const marker = after(before, 'alice', 'alice', {
      full: false,
      cleared: [{ host: 'new.scout.test', storage: true }],
    });
    assert.deepStrictEqual(marker.clean, ['grafana', 'jupyter', ...opened.slice(1), 'new']);
    const { targets } = clearState(marker, 'bob', true, context);
    assert.strictEqual(targets.length, 2 + 20 + 1);
  });

  it('drops hosts outside the catalog first when the marker is too long', () => {
    const extra = Array.from({ length: 20 }, (_, i) => `${i}-${'x'.repeat(120)}`);
    const before = { ...alice, clean: [...extra, 'grafana', 'jupyter'], pending: [oldNotebook] };
    const marker = after(before, 'alice', 'alice');
    assert.ok(JSON.stringify(marker).length <= 2500);
    assert.ok(marker.clean.includes('grafana') && marker.clean.includes('jupyter'));
    assert.ok(!marker.clean.includes(extra[0]) && marker.clean.includes(extra[19]));
    assert.strictEqual(marker.pending.length, 1);
    assert.strictEqual(warnings.length, 1);
    assert.match(warnings[0], /^clear marker too long: \d+ entries dropped$/);
  });

  it('then drops the oldest pending logins', () => {
    const pending = Array.from({ length: 60 }, (_, i) => ({
      host: `user-${i}.jupyter.scout.test`,
      user: `user-${i}`,
      since: NOW - DAY + i,
    }));
    const marker = after({ ...alice, pending }, 'alice', 'alice');
    assert.ok(JSON.stringify(marker).length <= 2500);
    assert.deepStrictEqual(marker.clean, ['grafana', 'jupyter']);
    assert.strictEqual(marker.pending.at(-1)?.user, 'user-59');
  });

  it('gives no marker when the catalog hosts alone are too long', () => {
    const catalogHosts = Array.from({ length: 200 }, (_, i) => `catalog-host-${i}.scout.test`);
    const clean = catalogHosts.map((host) => host.replace('.scout.test', ''));
    const large = { ...context, catalogHosts };
    assert.strictEqual(
      markerAfterClear({ ...alice, clean }, 'alice', 'alice', report(), large),
      'too-large',
    );
  });
});

describe('parseReport', () => {
  const target = (i: number) => ({ host: `h${i}.scout.test`, storage: true });
  const parse = (cleared: number, failed: number, marker: ClearMarker | null) =>
    parseReport(
      {
        signin: true,
        full: true,
        cleared: Array.from({ length: cleared }, (_, i) => target(i)),
        failed: Array.from({ length: failed }, (_, i) => target(i)),
      },
      () => true,
      marker,
      context,
    );

  it('takes no more targets than a full clear can have', () => {
    // 2 catalog hosts, 1 host outside the catalog, 1 notebook login, and room for 20 more.
    assert.strictEqual(parse(20, 4, alice)?.cleared.length, 20);
    assert.strictEqual(parse(20, 5, alice), null);
    assert.ok(parse(20, 5, { ...alice, pending: [oldNotebook] }));
    assert.strictEqual(parse(23, 0, null), null);
  });

  it('drops a target whose host or user is too long to be real', () => {
    const host = (length: number) => `${'h'.repeat(length - '.scout.test'.length)}.scout.test`;
    const failed = [
      { host: host(253), user: 'u'.repeat(255), storage: true },
      { host: host(254), user: 'dave', storage: true },
      { host: 'grafana.scout.test', user: 'u'.repeat(256), storage: true },
      { host: 'grafana.scout.test', user: 'u'.repeat(100_000), storage: true },
    ];
    const marker = { ...alice, pending: [oldNotebook] };
    const parsed = parseReport(report({ failed }), () => true, marker, context)!;
    assert.deepStrictEqual(
      parsed.failed.map(({ host, user }) => [host.length, user?.length]),
      [[253, 255]],
    );
    const next = markerAfterClear(marker, 'alice', 'alice', parsed, context) as ClearMarker;
    assert.deepStrictEqual(next.pending[0], oldNotebook);
  });

  it('takes a full clear of every host that has left the catalog', () => {
    const clean = Array.from({ length: 40 }, (_, i) => `h${i}`);
    const { targets } = clearState({ ...alice, clean }, 'bob', true, context);
    assert.strictEqual(parse(targets.length, 0, { ...alice, clean })?.cleared.length, 43);
  });
});
