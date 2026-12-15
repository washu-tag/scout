import { act, renderHook, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { Ctx } from './ctx';
import { STARTING_MS, runState } from './runmodel';
import type { Run, Worklist, WorklistItem } from './types';
import { ranAs } from './sample';
import { useRuns } from './worklists';

const ago = (ms: number) => new Date(Date.now() - ms).toISOString();
const run = (id: number, status: string, createdAgo: number): Run => ({
  id,
  session: 'E1',
  wrapperId: 4,
  ...ranAs(status),
  at: Date.now() - createdAgo,
});
const item = (by: string | null, launchedAgo: number) =>
  ({ id: 'E1', launchedBy: by, launchedAt: by ? ago(launchedAgo) : null }) as WorklistItem;

describe("a processing worklist item's state", () => {
  it('is its latest run without a launch from the worklist', () => {
    expect(runState('me', item(null, 0), [run(1, 'Complete', 60_000)])[0]).toBe('Complete');
    expect(runState('me', item(null, 0), undefined)[0]).toBe('Not run');
  });

  it('starts over at a rerun, and polls, until the new run shows', () => {
    const old = run(1, 'Failed', 10 * 60_000);
    expect(runState('me', item('me', 30_000), [old])).toEqual(['Starting', 'indigo', 'live']);
    const fresh = run(2, 'Running', 10_000);
    expect(runState('me', item('me', 30_000), [fresh, old])[0]).toBe('Running');
  });

  it("says a rerun didn't start once it has had time to", () => {
    const old = run(1, 'Complete', 60 * 60_000);
    expect(runState('me', item('me', STARTING_MS + 60_000), [old])[0]).toBe('Did not start');
  });

  it("shows another member's rerun as launched, not the run before it", () => {
    expect(runState('me', item('mlin', 30_000), [run(1, 'Failed', 10 * 60_000)])[0]).toBe(
      'Launched',
    );
  });

  it('counts only runs XNAT made at or after the launch started, give or take 5 seconds', () => {
    expect(runState('me', item('me', 30_000), [run(1, 'Failed', 34_000)])[0]).toBe('Failed');
    const before = run(1, 'Failed', 36_000);
    expect(runState('me', item('me', 30_000), [before])[0]).toBe('Starting');
    expect(runState('me', item('me', 30_000), [before, run(2, 'Queued', 29_000)])[0]).toBe(
      'Queued',
    );
  });

  it("says a launch didn't start when no run is within 5 seconds of it, however close", () => {
    const before = run(1, 'Complete', STARTING_MS + 66_000);
    expect(runState('me', item('me', STARTING_MS + 60_000), [before])[0]).toBe('Did not start');
  });
});

describe("a processing worklist's runs", () => {
  afterEach(() => vi.useRealTimers());

  it('are read from every project, a few at a time', async () => {
    let going = 0;
    let most = 0;
    const asked: string[] = [];
    const api = {
      routed: true,
      runs: async (p: string) => {
        asked.push(p);
        most = Math.max(most, ++going);
        await new Promise((ok) => setTimeout(ok, 5));
        going--;
        return [{ ...run(1, 'Complete', 60_000), id: p, session: `E-${p}` }];
      },
    };
    const items = Array.from(
      { length: 30 },
      (_, i) => ({ id: `E-P${i}`, project: `P${i}`, state: 'todo' }) as WorklistItem,
    );
    const w = { kind: 'process', command: { wrapperId: 4 }, items } as unknown as Worklist;
    const known = { map: new Map(), missing: [], loading: false, error: null };
    const ctx = { api, me: { username: 'me' } } as unknown as Ctx;
    const { result } = renderHook(() => useRuns(ctx, w as never, known));
    await waitFor(() => expect(result.current.runs?.size).toBe(30));
    expect(asked).toHaveLength(30);
    expect(most).toBeLessThanOrEqual(6);
  });

  it("keep being read after the reader's launch while an older run is all XNAT shows", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const runs = vi.fn(async () => [run(1, 'Failed', 45_000)]);
    const w = {
      kind: 'process',
      command: { wrapperId: 4 },
      items: [{ ...item('me', 20_000), project: 'P', state: 'todo' }],
    } as unknown as Worklist;
    const known = { map: new Map(), missing: [], loading: false, error: null };
    const ctx = { api: { routed: true, runs }, me: { username: 'me' } } as unknown as Ctx;
    renderHook(() => useRuns(ctx, w as never, known));
    await waitFor(() => expect(runs).toHaveBeenCalledTimes(1));
    await act(() => vi.advanceTimersByTimeAsync(10_000));
    expect(runs).toHaveBeenCalledTimes(2);
  });
});
