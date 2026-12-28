import assert from 'node:assert/strict';
import { readdirSync, readFileSync } from 'node:fs';
import path from 'node:path';
import { describe, it } from 'node:test';
import type { AppAccess, OpenResult } from './clearFlow';
import {
  accessAfter,
  accessOnRetry,
  chipAccess,
  claimOnce,
  flowQueue,
  unclearedPage,
  type ShellAccess,
} from './shellAccess';

const flow = () => {
  let finish!: (result: OpenResult) => void;
  let fail!: (error: Error) => void;
  const result = new Promise<OpenResult>((resolve, reject) => {
    finish = resolve;
    fail = reject;
  });
  return { run: () => result, finish, fail };
};
const settle = () => new Promise((resolve) => setImmediate(resolve));

describe('flowQueue', () => {
  const setup = () => {
    const results: OpenResult[] = [];
    return { results, queue: flowQueue((result) => results.push(result)) };
  };

  it('starts a flow on a message while idle', async () => {
    const { queue, results } = setup();
    queue.restart(async () => 'session');
    await settle();
    assert.deepStrictEqual(results, ['session']);
  });

  it('runs once more, and gives only the last result, after messages during a flow', async () => {
    const { queue, results } = setup();
    const first = flow();
    queue.run(first.run);
    let again = 0;
    for (let i = 0; i < 3; i++)
      queue.restart(async () => {
        again += 1;
        return 'session';
      });
    queue.run(() => assert.fail('a flow is running'));
    assert.strictEqual(again, 0);
    first.finish('failed');
    await settle();
    assert.strictEqual(again, 1);
    assert.deepStrictEqual(results, ['session']);
  });

  it('is idle again after an error', async () => {
    const { queue, results } = setup();
    const broken = flow();
    queue.run(broken.run);
    broken.fail(new Error('boom'));
    await settle();
    queue.restart(async () => 'session');
    await settle();
    assert.deepStrictEqual(results, ['failed', 'session']);
  });
});

describe('chipAccess', () => {
  it('is the state of the flow, then the access of the host', () => {
    const href = 'https://chat.scout.test/c/1';
    const access: AppAccess = { all: false, clean: [], targets: [] };
    assert.strictEqual(chipAccess('pending', href), 'pending');
    assert.strictEqual(chipAccess('failed', href), 'failed');
    assert.strictEqual(chipAccess(access, href), 'unknown');
    assert.strictEqual(chipAccess({ ...access, clean: ['chat.scout.test'] }, href), 'open');
  });

  it("is the access of the host that the frame's page moved to", () => {
    const access: AppAccess = { all: false, clean: ['chat.scout.test'], targets: [] };
    const href = 'https://chat.scout.test/';
    assert.strictEqual(chipAccess(access, href, 'a.jupyter.scout.test'), 'unknown');
    assert.strictEqual(
      chipAccess(access, 'https://a.jupyter.scout.test/', 'chat.scout.test'),
      'open',
    );
  });
});

describe('unclearedPage', () => {
  const launchpad = { protocol: 'https', host: 'scout.test' } as const;
  const clean: AppAccess = { all: false, clean: ['jupyter.scout.test'], targets: [] };
  const OTHER = 'https://a.jupyter.scout.test';
  const page = (from: string, href: unknown, access: ShellAccess = clean) =>
    unclearedPage(access, launchpad, from, href);

  const closed: [string, string, unknown, string][] = [
    [
      "another user's notebook host",
      OTHER,
      `${OTHER}/user/a/lab?x=1#y`,
      `${OTHER}/user/a/lab?x=1#y`,
    ],
    [
      'a host without a tile',
      'https://harbor.scout.test',
      'https://harbor.scout.test/p',
      'https://harbor.scout.test/p',
    ],
    ['a page that names another origin', OTHER, 'https://evil.test/x', `${OTHER}/`],
    ['a page that names no address', OTHER, undefined, `${OTHER}/`],
    ['a page that names no URL', OTHER, 'https://', `${OTHER}/`],
  ];
  for (const [name, from, href, opens] of closed) {
    it(`closes a frame that reports from a host that was not cleared: ${name}`, () => {
      assert.deepStrictEqual(page(from, href), { host: new URL(from).hostname, href: opens });
    });
  }

  it('closes it also for a host whose clear failed', () => {
    const blocked = { ...clean, targets: ['a.jupyter.scout.test'] };
    assert.strictEqual(page(OTHER, `${OTHER}/`, blocked)?.host, 'a.jupyter.scout.test');
  });

  const left: [string, string, ShellAccess][] = [
    ['a clean host', 'https://jupyter.scout.test', clean],
    ['another site', 'https://evil.test', clean],
    ['a sandboxed page', 'null', clean],
    ['a Scout host without HTTPS', 'http://a.jupyter.scout.test', clean],
    ['a Scout host on another port', `${OTHER}:8443`, clean],
    ['the launchpad itself', 'https://scout.test', clean],
    ['any host while the setting is off', OTHER, { all: true, clean: [], targets: [] }],
    ['any host while no app is open', OTHER, 'pending'],
  ];
  for (const [name, from, access] of left) {
    it(`leaves a report from ${name} to the app's own rules`, () => {
      assert.strictEqual(page(from, `${from}/x`, access), null);
    });
  }
});

describe('the access of the open apps', () => {
  const clean: AppAccess = { all: false, clean: ['chat.scout.test'], targets: [] };

  it('stays while a Retry runs, and when it fails', () => {
    const chat = 'https://chat.scout.test/';
    const retrying = accessOnRetry({ ...clean, phase: 'failed' });
    assert.strictEqual(chipAccess(retrying, chat), 'open');
    const failed = accessAfter(retrying, 'failed');
    assert.strictEqual(chipAccess(failed, chat), 'open');
    assert.strictEqual(chipAccess(failed, 'https://new.scout.test/'), 'failed');
  });

  it('ends with the session, and is replaced by a new answer', () => {
    assert.strictEqual(accessAfter(clean, 'session'), 'failed');
    assert.strictEqual(accessAfter('pending', 'failed'), 'failed');
    assert.strictEqual(accessAfter('pending', clean), clean);
    assert.strictEqual(accessOnRetry('failed'), 'pending');
  });
});

describe('claimOnce', () => {
  it('allows one step in the window, and none without storage', () => {
    const items = new Map<string, string>();
    const storage = {
      getItem: (key: string) => items.get(key) ?? null,
      setItem: (key: string, value: string) => void items.set(key, value),
    };
    assert.ok(claimOnce(() => storage, 'step', 60_000, 1_000_000));
    assert.ok(!claimOnce(() => storage, 'step', 60_000, 1_059_999));
    assert.ok(claimOnce(() => storage, 'other', 60_000, 1_059_999));
    assert.ok(claimOnce(() => storage, 'step', 60_000, 1_060_000));
    const blocked = () => {
      throw new Error('blocked');
    };
    assert.ok(!claimOnce(blocked, 'step', 60_000, 1_000_000));
  });
});

describe('the clear flow', () => {
  it('is behind every Sign out of the launchpad', () => {
    const root = path.join(process.cwd(), 'src');
    const files = readdirSync(root, { recursive: true, encoding: 'utf8' })
      .filter((file) => /\.tsx?$/.test(file) && !file.endsWith('.test.ts'))
      .filter((file) =>
        /import \{[^}]*\bsignOut\b[^}]*\} from 'next-auth\/react'/.test(
          readFileSync(path.join(root, file), 'utf8'),
        ),
      );
    assert.deepStrictEqual(files, [path.join('lib', 'browserClearFlow.ts')]);
  });
});
