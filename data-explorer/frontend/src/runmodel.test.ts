import { describe, expect, it } from 'vitest';
import { ms, newestFirst, rerunScans, toRerun, when } from './runmodel';
import type { Run } from './types';

describe('run times', () => {
  it('reads XNAT times, and an unreadable one as none', () => {
    expect(when('2026-12-01 10:00:00')).toBe(new Date('2026-12-01T10:00:00').toISOString());
    expect(when(0)).toBe(new Date(0).toISOString());
    expect(when('not a time')).toBe('');
    expect(ms('not a time')).toBe(0);
  });

  it('sorts runs with unreadable times last', () => {
    const runs = [
      { id: 1, at: 'not a time' },
      { id: 2, at: '2026-12-01 10:00:00' },
      { id: 3, at: '', launched: 'never' },
    ] as Run[];
    expect([...runs].sort(newestFirst).map((r) => r.id)).toEqual([2, 3, 1]);
  });
});

describe('runs to rerun', () => {
  const run = (id: number, scan: string, status: string, at: number) =>
    ({ id, session: 'E1', scan, wrapperId: 4, status, at }) as Run;

  it('are the latest on each scan that failed or was cancelled', () => {
    const runs = [
      run(1, '2', 'Failed', 1000),
      run(2, '2', 'Complete', 2000),
      run(3, '3', 'Failed', 1000),
      run(4, '4', 'Failed (Killed)', 1000),
      run(5, '5', 'Running', 1000),
    ];
    expect(rerunScans(runs).sort()).toEqual(['3', '4']);
  });

  it("leave out a launch's run that a later run of the same command took over", () => {
    const first = [run(1, '2', 'Failed', 1000), run(2, '3', 'Failed', 1000)];
    const all = [...first, run(3, '2', 'Running', 2000)];
    expect(toRerun(first, all).map((r) => r.id)).toEqual([2]);
  });
});
