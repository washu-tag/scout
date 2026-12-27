import assert from 'node:assert/strict';
import { readdirSync, readFileSync } from 'node:fs';
import path from 'node:path';
import { describe, it } from 'node:test';
import type { AppAccess, OpenResult } from './clearFlow';
import type { SessionGate } from './sessionRecovery';
import {
  accessAfter,
  accessOnRetry,
  chipAccess,
  claimOnce,
  flowQueue,
  followsOwnClear,
  throughClear,
  userChanged,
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

describe('followsOwnClear', () => {
  it('is true only in the shell, in a browser that has the lock', () => {
    const cases: Record<SessionGate, boolean> = {
      wait: false,
      'sign-in': false,
      shell: true,
      verify: true,
    };
    for (const gate of Object.keys(cases) as SessionGate[]) {
      assert.strictEqual(followsOwnClear(gate, {}), cases[gate], gate);
      assert.strictEqual(followsOwnClear(gate, undefined), false, gate);
    }
  });
});

describe('chipAccess', () => {
  it('is the state of the flow, then the access of the host', () => {
    const href = 'https://chat.scout.test/c/1';
    const access: AppAccess = { all: false, clean: [], targets: [], notebooks: [] };
    assert.strictEqual(chipAccess('pending', href), 'pending');
    assert.strictEqual(chipAccess('failed', href), 'failed');
    assert.strictEqual(chipAccess(access, href), 'unknown');
    assert.strictEqual(chipAccess({ ...access, clean: ['chat.scout.test'] }, href), 'open');
  });
});

describe('the access of the open apps', () => {
  const clean: AppAccess = { all: false, clean: ['chat.scout.test'], targets: [], notebooks: [] };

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

describe('userChanged', () => {
  it('is true only for another known user', () => {
    assert.ok(!userChanged(undefined, 'alice'));
    assert.ok(!userChanged('alice', 'alice'));
    assert.ok(!userChanged('alice', undefined));
    assert.ok(userChanged('alice', 'bob'));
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

describe('throughClear', () => {
  it('takes the step directly with the setting off, and through the clear with it on', async () => {
    const steps: string[] = [];
    const step = async () => steps.push('step');
    assert.strictEqual(await throughClear(false, step, () => assert.fail('no clear')), true);
    const wrapped = await throughClear(true, step, async (run) => {
      steps.push('clear');
      await run();
      return 'session';
    });
    assert.strictEqual(wrapped, 'session');
    assert.deepStrictEqual(steps, ['step', 'clear', 'step']);
  });

  it('is behind every sign-in and Sign out of the launchpad', () => {
    const root = path.join(process.cwd(), 'src');
    const files = readdirSync(root, { recursive: true, encoding: 'utf8' })
      .filter((file) => /\.tsx?$/.test(file) && !file.endsWith('.test.ts'))
      .filter((file) =>
        /import \{[^}]*\bsign(In|Out)\b[^}]*\} from 'next-auth\/react'/.test(
          readFileSync(path.join(root, file), 'utf8'),
        ),
      );
    assert.deepStrictEqual(files, [path.join('lib', 'browserClearFlow.ts')]);
  });
});
