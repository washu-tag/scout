import { act, renderHook, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { Ctx } from './ctx';
import { runState, scansToRerun } from './runmodel';
import type { Run, Worklist, WorklistItem } from './types';
import { ranAs } from './sample';
import { gaveUp, useRuns } from './worklists';

const HOUR = 60 * 60_000;
const ago = (ms: number) => new Date(Date.now() - ms).toISOString();
const run = (id: number, status: string, createdAgo: number, launch = ''): Run => ({
  id,
  session: 'E1',
  wrapperId: 4,
  ...ranAs(status),
  at: Date.now() - createdAgo,
  launch,
});
const item = (by: string | null, launchedAgo: number, launchId = 'L2', launchError?: string) =>
  ({
    id: 'E1',
    launchedBy: by,
    launchedAt: by ? ago(launchedAgo) : null,
    launchId: by && !launchError ? launchId : null,
    launchError: launchError ?? null,
  }) as WorklistItem;

describe("a processing worklist item's state", () => {
  it('is its latest run without a launch from the worklist', () => {
    expect(runState('me', item(null, 0), [run(1, 'Complete', 60_000)])[0]).toBe('Complete');
    expect(runState('me', item(null, 0), undefined)[0]).toBe('Not run');
  });

  it('starts over at a rerun, and polls, until a run of the launch shows, however long it takes', () => {
    const old = run(1, 'Failed', 2 * HOUR, 'L1');
    expect(runState('me', item('me', HOUR), [old])).toEqual(['Starting', 'indigo', 'live']);
    const fresh = run(2, 'Running', 10_000, 'L2');
    expect(runState('me', item('me', HOUR), [fresh, old])[0]).toBe('Running');
  });

  it("takes a run as the launch's by its launch ID, not by when XNAT made it", () => {
    const earlier = run(1, 'Queued', 60_000, 'L2');
    expect(runState('me', item('me', 30_000), [earlier])[0]).toBe('Queued');
    const later = run(2, 'Complete', 10_000, 'L1');
    expect(runState('me', item('me', 30_000), [later])[0]).toBe('Starting');
  });

  it("says at once that a launch XNAT started nothing on didn't start", () => {
    const old = run(1, 'Complete', HOUR, 'L1');
    for (const by of ['me', 'mlin'])
      expect(runState('me', item(by, 1000, '', 'No such input'), [old])).toEqual([
        'Did not start',
        'rose',
        'final',
      ]);
  });

  it("says a launch XNAT gave up on before a run didn't start, until a run of it shows", () => {
    const unstarted = { launch: 'L2', session: 'E1', count: 1, reason: 'No.' };
    const gone = { ...item('me', 1000), unstarted };
    expect(runState('me', gone, [])).toEqual(['Did not start', 'rose', 'final']);
    expect(runState('me', gone, [run(1, 'Running', 500, 'L2')])[0]).toBe('Running');
  });

  const onScan = (id: number, scan: string, status: string, launch = 'L2') => ({
    ...run(id, status, 500, launch),
    scan,
  });

  it('keeps a scan launch starting until every scan it took has a run of it', () => {
    const it2 = { ...item('me', 1000), launchTargets: { launched: ['3', '4'], refused: {} } };
    const first = onScan(1, '3', 'Complete');
    expect(runState('me', it2, [first])).toEqual(['Starting', 'indigo', 'live']);
    expect(runState('me', it2, [onScan(2, '4', 'Queued'), first])[2]).toBe('live');
    expect(runState('me', it2, [onScan(2, '4', 'Complete'), first])).toEqual([
      'Complete',
      'emerald',
      'final',
    ]);
    const older = onScan(3, '4', 'Failed', 'L1');
    expect(runState('me', it2, [first, older])[0]).toBe('Starting');
  });

  it("says a scan launch didn't start where XNAT refused or gave up on one of its scans", () => {
    const done = onScan(1, '3', 'Complete');
    const refused = {
      ...item('me', 1000),
      launchTargets: { launched: ['3'], refused: { '4': 'no' } },
    };
    expect(runState('me', refused, [done])).toEqual(['Did not start', 'rose', 'final']);
    expect(scansToRerun(refused, [done])).toEqual(['4']);
    const unstarted = { launch: 'L2', session: 'E1', count: 1, reason: 'No.' };
    const gone = {
      ...item('me', 1000),
      launchTargets: { launched: ['3', '4'], refused: {} },
      unstarted,
    };
    expect(runState('me', gone, [done])).toEqual(['Did not start', 'rose', 'final']);
    expect(scansToRerun(gone, [done, onScan(2, '5', 'Failed', 'L1')])).toEqual(['5', '4']);
  });

  it("shows another member's rerun as launched, not the run before it", () => {
    expect(runState('me', item('mlin', 30_000), [run(1, 'Failed', HOUR, 'L1')])[0]).toBe(
      'Launched',
    );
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
    const unstarted = async () => [];
    const ctx = {
      api: { routed: true, runs, unstarted },
      me: { username: 'me' },
    } as unknown as Ctx;
    renderHook(() => useRuns(ctx, w as never, known));
    await waitFor(() => expect(runs).toHaveBeenCalledTimes(1));
    await act(() => vi.advanceTimersByTimeAsync(10_000));
    expect(runs).toHaveBeenCalledTimes(2);
  });

  it('keep the projects XNAT listed when another fails, name it, and read it again', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    let down = true;
    const runs = vi.fn(async (p: string) => {
      if (p === 'P1' && down) throw new Error('XNAT answered 502.');
      return [{ ...run(1, 'Complete', 5000), session: `E-${p}` }];
    });
    const items = ['P1', 'P2'].map((p) => ({ id: `E-${p}`, project: p, state: 'todo' }));
    const w = { kind: 'process', command: { wrapperId: 4 }, items } as unknown as Worklist;
    const known = { map: new Map(), missing: [], loading: false, error: null };
    const unstarted = async () => [];
    const ctx = {
      api: { routed: true, runs, unstarted },
      me: { username: 'me' },
    } as unknown as Ctx;
    const { result } = renderHook(() => useRuns(ctx, w as never, known));
    await waitFor(() => expect(result.current.runs?.get('E-P2')).toHaveLength(1));
    expect(result.current.failed).toEqual(['P1']);
    expect(result.current.error).toBeNull();
    down = false;
    await act(() => vi.advanceTimersByTimeAsync(10_000));
    await waitFor(() => expect(result.current.runs?.get('E-P1')).toHaveLength(1));
    expect(result.current.failed).toEqual([]);
  });

  it("ask XNAT only of the reader's launches without a run, and stop once it gave up on them", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const runs = vi.fn(async () => [{ ...run(1, 'Complete', 5000, 'L3'), session: 'E2' }]);
    const unstarted = vi.fn(async () => [
      { launch: 'L2', session: 'E1', count: 1, reason: 'No.' },
      { launch: 'L9', session: 'E2', count: 1, reason: 'An older launch.' },
    ]);
    const items = [
      { ...item('me', 20_000, 'L2'), project: 'P', state: 'todo' },
      { ...item('me', 20_000, 'L3'), id: 'E2', project: 'P', state: 'todo' },
      { ...item('mlin', 20_000, 'L4'), id: 'E3', project: 'P', state: 'todo' },
    ];
    const w = { kind: 'process', command: { wrapperId: 4 }, items } as unknown as Worklist;
    const known = { map: new Map(), missing: [], loading: false, error: null };
    const ctx = {
      api: { routed: true, runs, unstarted },
      me: { username: 'me' },
    } as unknown as Ctx;
    const { result } = renderHook(() => useRuns(ctx, w as never, known));
    await waitFor(() => expect(result.current.unstarted).toHaveLength(2));
    expect(unstarted).toHaveBeenCalledWith(['L2']);
    const shown = gaveUp(w, result.current.unstarted);
    expect(shown.items.map((i) => i.unstarted?.reason)).toEqual(['No.', undefined, undefined]);
    await act(() => vi.advanceTimersByTimeAsync(10_000));
    expect(runs).toHaveBeenCalledTimes(1);
  });
});
