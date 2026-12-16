import { describe, expect, it } from 'vitest';
import { RUN, isLive, ms, newestFirst, rerunScans, toRerun, unfinished, when } from './runmodel';
import { ranAs } from './sample';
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
    ({ id, session: 'E1', scan, wrapperId: 4, ...ranAs(status), at }) as Run;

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

describe("a run's state", () => {
  it("follows the server's phase and outcome, whatever the status says", () => {
    const run = (status: string, phase: 'live' | 'final', outcome: Run['outcome'] = null) =>
      ({ status, phase, outcome }) as Run;
    expect(RUN(run('Rendering', 'live'))).toEqual(['Rendering', 'indigo', 'live']);
    expect(RUN(run('Running', 'live'))).toEqual(['Running', 'indigo', 'live']);
    expect(RUN(run('Created', 'live'))).toEqual(['Queued', 'indigo', 'live']);
    expect(RUN(run('Done', 'final', 'complete'))).toEqual(['Complete', 'emerald', 'final']);
    expect(RUN(run('Failed (Killed)', 'final', 'cancelled'))[0]).toBe('Cancelled');
    expect(RUN(run('Died', 'final', 'failed'))[0]).toBe('Failed');
    expect(RUN(undefined)[0]).toBe('Not run');
    expect(isLive(run('Rendering', 'live'))).toBe(true);
    expect(unfinished(run('Done', 'final', 'complete'))).toBe(false);
    expect(unfinished(run('Died', 'final', 'failed'))).toBe(true);
  });
});
