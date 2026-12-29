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
  hubs: [{ host: 'jupyter.scout.test', userHosts: true }],
  now: NOW,
};
const alice: ClearMarker = {
  v: 1,
  user: 'alice',
  username: 'alice',
  clearedAt: NOW - DAY,
  clean: ['grafana', 'jupyter', 'extra'],
};
const report = (over: Partial<ClearReport> = {}): ClearReport => ({
  full: true,
  cleared: [],
  ...over,
});
const grafana = 'grafana.scout.test';
const jupyter = 'jupyter.scout.test';
const extra = 'extra.scout.test';
const notebook = (user: string) => `${user}.jupyter.scout.test`;

describe('clearState', () => {
  it('needs a full clear without a marker', () => {
    assert.deepStrictEqual(clearState(null, 'alice', context), {
      state: 'clear',
      full: true,
      clean: [],
      targets: [grafana, jupyter],
    });
  });

  it('clears everything of the earlier user, and the notebook hosts of both users', () => {
    assert.deepStrictEqual(clearState(alice, 'bob', context, 'bob'), {
      state: 'clear',
      full: true,
      clean: [],
      targets: [grafana, jupyter, extra, notebook('alice'), notebook('bob')],
    });
  });

  it('names each host once: a hub without a host per user, and a clean notebook host', () => {
    const paths = { ...context, hubs: [{ ...context.hubs[0], userHosts: false }] };
    assert.deepStrictEqual(clearState(alice, 'bob', paths, 'bob').targets, [
      grafana,
      jupyter,
      extra,
    ]);
    const marker = { ...alice, clean: [...alice.clean, 'alice.jupyter'] };
    assert.deepStrictEqual(clearState(marker, 'another-subject', context, 'alice').targets, [
      grafana,
      jupyter,
      extra,
      notebook('alice'),
    ]);
  });

  it('clears nothing when the same user signs in again', () => {
    assert.deepStrictEqual(clearState(alice, 'alice', context, 'alice'), {
      state: 'done',
      full: false,
      clean: [grafana, jupyter, extra],
      targets: [],
    });
  });

  it('clears only a host that is not clean', () => {
    assert.deepStrictEqual(clearState({ ...alice, clean: ['jupyter'] }, 'alice', context), {
      state: 'clear',
      full: false,
      clean: [jupyter],
      targets: [grafana],
    });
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
  const everything = [grafana, jupyter, extra, notebook('alice'), notebook('bob')];

  it('starts a new user with every host of a complete clear', () => {
    assert.deepStrictEqual(after(alice, 'bob', 'bob', { cleared: everything }), {
      v: 1,
      user: 'bob',
      username: 'bob',
      clearedAt: NOW,
      clean: ['grafana', 'jupyter', 'extra', 'alice.jupyter', 'bob.jupyter'],
    });
    const unnamed = after(alice, 'bob', undefined, { cleared: everything });
    assert.ok(!('username' in unnamed));
  });

  const incomplete: [string, ClearReport['cleared']][] = [
    ['nothing', []],
    ['no host of the catalog', everything.filter((target) => target !== grafana)],
    ['no host outside the catalog', everything.filter((target) => target !== extra)],
    ['no notebook host', everything.filter((target) => target !== notebook('alice'))],
  ];
  for (const [name, cleared] of incomplete) {
    it(`writes no marker for an incomplete full report: ${name}`, () => {
      const next = markerAfterClear(alice, 'bob', 'bob', report({ cleared }), context);
      assert.strictEqual(next, 'incomplete');
    });
  }

  it('adds a host after a partial clear without counting it as a full one', () => {
    const before = { ...alice, clean: ['jupyter'] };
    const marker = after(before, 'alice', undefined, { full: false, cleared: [grafana] });
    assert.deepStrictEqual(marker, { ...alice, clean: ['jupyter', 'grafana'] });
  });

  it('refuses a partial report for another user or without a marker', () => {
    for (const marker of [alice, null]) {
      const next = markerAfterClear(marker, 'bob', 'bob', report({ full: false }), context);
      assert.strictEqual(next, 'other-user', marker ? 'another user' : 'no marker');
    }
  });

  it('keeps the 20 newest clean hosts outside the catalog', () => {
    const opened = Array.from({ length: 20 }, (_, i) => `opened-${i}`);
    const before = { ...alice, clean: ['opened-0', 'grafana', 'jupyter', ...opened.slice(1)] };
    const marker = after(before, 'alice', 'alice', {
      full: false,
      cleared: ['new.scout.test'],
    });
    assert.deepStrictEqual(marker.clean, ['grafana', 'jupyter', ...opened.slice(1), 'new']);
    const { targets } = clearState(marker, 'bob', context);
    assert.strictEqual(targets.length, 2 + 20 + 1);
  });

  it('drops hosts outside the catalog first when the marker is too long', () => {
    const long = Array.from({ length: 20 }, (_, i) => `${i}-${'x'.repeat(120)}`);
    const before = { ...alice, clean: [...long, 'grafana', 'jupyter'] };
    const marker = after(before, 'alice', 'alice', { full: false });
    assert.ok(JSON.stringify(marker).length <= 2500);
    assert.ok(marker.clean.includes('grafana') && marker.clean.includes('jupyter'));
    assert.ok(!marker.clean.includes(long[0]) && marker.clean.includes(long[19]));
    assert.strictEqual(warnings.length, 1);
    assert.match(warnings[0], /^clear marker too long: \d+ entries dropped$/);
  });

  it('gives no marker when the catalog hosts alone are too long', () => {
    const catalogHosts = Array.from({ length: 200 }, (_, i) => `catalog-host-${i}.scout.test`);
    const clean = catalogHosts.map((host) => host.replace('.scout.test', ''));
    const large = { ...context, catalogHosts };
    assert.strictEqual(
      markerAfterClear({ ...alice, clean }, 'alice', 'alice', report({ full: false }), large),
      'too-large',
    );
  });
});

describe('parseReport', () => {
  it('keeps the hosts that may be cleared, and refuses a body that is no report', () => {
    const clearable = (host: string) => host === grafana;
    const cleared = [grafana, 'evil.test', { host: grafana }, null];
    assert.deepStrictEqual(parseReport({ full: true, cleared }, clearable), {
      full: true,
      cleared: [grafana],
    });
    for (const body of [null, {}, { full: 'yes', cleared: [] }, { full: true, cleared: grafana }]) {
      assert.strictEqual(parseReport(body, clearable), null);
    }
  });
});
