import { act, renderHook, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { Ctx } from './ctx';
import {
  RUN,
  canStartAgain,
  effective,
  itemRuns,
  listedRecords,
  noWorkflowYet,
  ownRuns,
  runState,
  scansToRerun,
  scansToStart,
  settle,
  settleLaunch,
  whyNotStarted,
} from './runmodel';
import type { Api, LaunchTarget, LaunchesRead, Run, Worklist, WorklistItem } from './types';
import { ranAs } from './sample';
import { launchSummary, launches, useLaunchTargets } from './runs';
import { useRuns, withTargets } from './worklists';

const HOUR = 60 * 60_000;
const run = (id: number, status: string, createdAgo: number, launch = '', scan?: string): Run => ({
  id,
  session: 'E1',
  wrapperId: 4,
  ...ranAs(status),
  at: Date.now() - createdAgo,
  launch,
  ...(scan ? { scan } : {}),
});
const target = (
  phase: 'live' | 'final',
  made: boolean,
  reason = '',
  launch = 'L2',
  session = 'E1',
  outcome: LaunchTarget['outcome'] = phase === 'final' ? (made ? 'complete' : 'failed') : null,
): LaunchTarget => ({
  launch,
  workflow: String(Math.random()),
  session,
  project: 'P',
  status: phase === 'live' ? 'Running' : made ? 'Complete' : 'Failed (Staging)',
  phase,
  outcome,
  made,
  reason,
});
const item = (over: Partial<WorklistItem> = {}) =>
  ({
    id: 'E1',
    launchedBy: 'me',
    launchedAt: new Date().toISOString(),
    launchId: 'L2',
    launchError: null,
    launchTargets: null,
    ...over,
  }) as WorklistItem;
const scanItem = (launched: string[], over: Partial<WorklistItem> = {}) =>
  item({ launchTargets: { launched, refused: {} }, ...over });

describe('what a launch did, in a sentence', () => {
  it('says when Data Explorer could not record a launch whose runs started', () => {
    const said = 'Data Explorer could not record this launch.';
    expect(launchSummary({ launched: 2, failed: 0, messages: [], unrecorded: said })).toBe(
      `Launched 2 runs. ${said}`,
    );
  });
});

describe('the one rule for when a launch is done', () => {
  const e = { launches: ['L2'], scans: ['3', '4'], refused: {}, error: null };
  it('waits while a target is going or has no workflow yet, and reads failures alongside', () => {
    expect(settle(e, undefined).live).toBe(true);
    expect(settle(e, [target('final', true)]).live).toBe(true);
    const mixed = settle(e, [target('final', false, 'No.'), target('live', true)]);
    expect(mixed).toMatchObject({ live: true, notStarted: ['No.'] });
    expect(settle(e, [target('final', false, 'No.'), target('final', true)])).toMatchObject({
      live: false,
      notStarted: ['No.'],
    });
    expect(
      settle({ launches: [], scans: null, refused: {}, error: 'Refused.' }, undefined),
    ).toEqual({ live: false, notStarted: ['Refused.'], ended: [], missing: 0 });
  });
});

describe('a launch from Data Explorer made elsewhere', () => {
  it('is going until each bulk launch lists as many targets as XNAT took', () => {
    const one = target('final', true, '', 'L2');
    const listed = (ts: LaunchTarget[]) => listedRecords(ts, []);
    expect(settleLaunch('L2', null, listed([one]), { taken: 2, pending: false }).live).toBe(true);
    const two = [one, target('final', true, '', 'L2')];
    expect(settleLaunch('L2', null, listed(two), { taken: 2, pending: false }).live).toBe(false);
    expect(settleLaunch('L2', null, listed(two), { taken: 2, pending: true }).live).toBe(true);
  });
});

describe('a worklist item still starting', () => {
  it('may be run again only where an expected target has no workflow', () => {
    expect(noWorkflowYet(item({ targets: [target('live', false)] }))).toBe(false);
    expect(noWorkflowYet(item({ targets: [target('live', true)] }))).toBe(false);
    expect(noWorkflowYet(item({ targets: [] }))).toBe(true);
    expect(noWorkflowYet(item())).toBe(false);
    expect(
      settle({ launches: ['L2'], scans: ['3', '4'], refused: {}, error: null }, [
        target('live', false),
      ]).missing,
    ).toBe(1);
  });
});

describe('a target as it stands', () => {
  const finishing = { ...target('live', true), workflow: '7', status: 'Finalizing' };
  const done = { ...run(1, 'Complete', 500, 'L2'), workflow: '7' };
  it('reads its run where XNAT shows one, unless only its workflow has ended', () => {
    expect(effective(finishing, done)).toMatchObject({ phase: 'final', outcome: 'complete' });
    const ended = { ...target('final', true), workflow: '7' };
    expect(effective(ended, { ...done, ...ranAs('Running') })).toMatchObject({
      phase: 'final',
      outcome: 'complete',
    });
    expect(
      effective({ ...finishing, status: 'Queued' }, { ...done, ...ranAs('Running') }),
    ).toMatchObject({
      phase: 'live',
      status: 'Running',
    });
    expect(effective(finishing, undefined)).toBe(finishing);
  });

  it('settles a worklist item by its finished run while its workflow finalizes', () => {
    expect(runState(item({ targets: [finishing] }), [done])[0]).toBe('Complete');
    expect(
      runState(item({ targets: [{ ...target('final', true), workflow: '7' }] }), [
        { ...done, ...ranAs('Running') },
      ])[0],
    ).toBe('Complete');
  });
});

describe("an item's targets, each resolved once", () => {
  const listed = (n: string, phase: 'live' | 'final', outcome: LaunchTarget['outcome'] = null) => ({
    ...target(phase, true, '', 'L2', 'E1', outcome ?? (phase === 'final' ? 'complete' : null)),
    workflow: n,
  });
  const going = { ...run(1, 'Running', 500, 'L2', '3'), workflow: '7' };

  it('reads failed where a target failed before its run was listed, whatever a stale run says', () => {
    const ended = scanItem(['3', '4'], {
      targets: [listed('7', 'final'), listed('8', 'final', 'failed')],
    });
    expect(runState(ended, [going])).toEqual(['Failed', 'rose', 'final']);
    const still = scanItem(['3', '4'], { targets: [listed('7', 'final'), listed('8', 'live')] });
    expect(runState(still, [going])[2]).toBe('live');
  });

  it('keeps the launch of a run its workflow names, though the runs listing missed it', () => {
    const one = scanItem(['3'], { targets: [listed('7', 'final')] });
    const done = [{ ...run(1, 'Complete', 500, '', '3'), workflow: '7' }];
    expect(runState(one, done)).toEqual(['Complete', 'emerald', 'final']);
    expect(noWorkflowYet(one, done)).toBe(false);
    expect(canStartAgain(one, done, true)).toBe(false);
    expect(itemRuns(one, done).map((r) => r.launch)).toEqual(['L2']);
    const placed = (r: Run) => ({ ...r, project: 'P', session: 'E1' });
    const grouped = launches([placed(done[0])], [{ ...listed('7', 'final'), project: 'P' }]);
    expect(grouped.map((l) => l.runs.length)).toEqual([1]);
  });

  it('starts nothing again that a run of an unknown launch may already be running', () => {
    const half = scanItem(['3', '4'], { targets: [listed('8', 'live')] });
    const placed = { ...run(1, 'Running', 500, 'L2', '4'), workflow: '8' };
    const unplaced = { ...run(2, 'Running', 400, '', '3'), workflow: '9' };
    expect(scansToStart(half, [placed])).toEqual(['3']);
    expect(scansToStart(half, [placed, unplaced])).toEqual([]);
    const session = item({ targets: [] });
    expect(canStartAgain(session, [], false)).toBe(true);
    expect(canStartAgain(session, [{ ...run(3, 'Running', 400, ''), workflow: '9' }], false)).toBe(
      false,
    );
  });

  it.each(['Running', 'Complete', 'Failed'])(
    'starts no scan again while a workflow of the launch names no scan, whatever a %s run of an unknown launch is on',
    (status) => {
      const queued = scanItem(['3', '4'], { targets: [listed('8', 'live')] });
      const unplaced = { ...run(2, status, 400, '', '3'), workflow: '9' };
      expect(scansToStart(queued, [unplaced])).toEqual([]);
      expect(canStartAgain(queued, [unplaced], true)).toBe(false);
    },
  );

  it('still starts a scan proven missing where a run of an unknown launch is on another', () => {
    const half = scanItem(['3', '4'], { targets: [listed('8', 'live')] });
    const placed = { ...run(1, 'Running', 500, 'L2', '4'), workflow: '8' };
    const elsewhere = { ...run(2, 'Complete', 400, '', '5'), workflow: '9' };
    expect(scansToStart(half, [placed, elsewhere])).toEqual(['3']);
  });

  it('counts each workflow and run once, however often XNAT lists it', () => {
    const twice = scanItem(['3', '4'], { targets: [listed('7', 'final'), listed('7', 'final')] });
    const done = { ...run(1, 'Complete', 500, 'L2', '3'), workflow: '7' };
    const bare = run(2, 'Complete', 400, 'L2', '4');
    expect(noWorkflowYet(twice, [done, done])).toBe(true);
    expect(itemRuns(twice, [done, done, bare, bare]).map((r) => r.id)).toEqual([1, 2]);
    expect(runState(twice, [done, done])[2]).toBe('live');
    const placed = (r: Run) => ({ ...r, project: 'P', session: 'E1' });
    const [l] = launches(
      [placed(done), placed(done)],
      [
        { ...listed('7', 'final'), project: 'P' },
        { ...listed('7', 'final'), project: 'P' },
      ],
    );
    expect([l.runs.length, l.records.length]).toEqual([1, 1]);
  });

  it('counts a run whose workflow the read missed as a target, so no scan is started twice', () => {
    const half = scanItem(['3', '4'], { targets: [listed('8', 'live')] });
    const done = [{ ...run(1, 'Complete', 500, 'L2', '3'), workflow: '7' }];
    expect(noWorkflowYet(half, done)).toBe(false);
    expect(scansToStart(half, done)).toEqual([]);
    expect(canStartAgain(half, done, true)).toBe(false);
    expect(runState(half, done)).toEqual(['Starting', 'indigo', 'live']);
    const both = scanItem(['3', '4'], { targets: [listed('8', 'final')] });
    expect(runState(both, done)[0]).toBe('Complete');
  });

  it('offers for rerun, and shows as failed, a scan whose workflow failed while its run reads going', () => {
    const failed = scanItem(['3'], { targets: [listed('7', 'final', 'failed')] });
    expect(runState(failed, [going])[0]).toBe('Failed');
    expect(scansToRerun(failed, [going])).toEqual(['3']);
    expect(itemRuns(failed, [going]).map((r) => RUN(r)[0])).toEqual(['Failed']);
  });
});

describe('the targets of launches as asked', () => {
  afterEach(() => vi.useRealTimers());
  it('keep the newest answer when more launches are asked while a read is out', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const answers: (() => void)[] = [];
    const launchTargets = vi.fn(
      (ls: string[]) =>
        new Promise<LaunchesRead>((ok) =>
          answers.push(() =>
            ok({ targets: ls.map((l) => target('final', true, '', l)), fromHere: {} }),
          ),
        ),
    );
    const api = { launchTargets } as unknown as Api;
    const { result, rerender } = renderHook(
      ({ asked }) => useLaunchTargets(api, asked, undefined),
      { initialProps: { asked: ['A'] } },
    );
    rerender({ asked: ['A', 'B'] });
    expect(launchTargets).toHaveBeenCalledTimes(2);
    await act(async () => answers[0]());
    await act(() => vi.advanceTimersByTimeAsync(3500));
    expect(launchTargets).toHaveBeenCalledTimes(2);
    await act(async () => answers[1]());
    expect([...result.current.got.keys()].sort()).toEqual(['A', 'B']);
  });
});

describe('the targets of launches no longer asked', () => {
  afterEach(() => vi.useRealTimers());
  it.each([
    ['answers', true],
    ['fails', false],
  ])('ignore a read that %s after the launches asked are cleared', async (_, ok) => {
    let answer: () => void = () => {};
    const launchTargets = vi.fn(
      () =>
        new Promise<LaunchesRead>((done, no) => {
          answer = () =>
            ok
              ? done({ targets: [target('final', true, '', 'A')], fromHere: {} })
              : no(new Error('XNAT answered 502.'));
        }),
    );
    const api = { launchTargets } as unknown as Api;
    const { result, rerender } = renderHook(
      ({ asked }) => useLaunchTargets(api, asked, undefined),
      { initialProps: { asked: ['A'] } },
    );
    rerender({ asked: [] });
    await act(async () => answer());
    expect(result.current.got.has('A')).toBe(false);
    expect(result.current.error).toBeNull();
  });
});

describe('starting a launch again', () => {
  it('starts only the scans with no workflow, where the runs say which scans have one', () => {
    const half = scanItem(['3', '4'], { targets: [{ ...target('live', true), workflow: '7' }] });
    const queued = [{ ...run(1, 'Queued', 500, 'L2', '3'), workflow: '7' }];
    expect(scansToStart(half, queued)).toEqual(['4']);
    expect(canStartAgain(half, queued, true)).toBe(true);
    const unknown = scanItem(['3', '4'], { targets: [target('live', false)] });
    expect(scansToStart(unknown, [])).toEqual([]);
    expect(canStartAgain(unknown, [], true)).toBe(false);
    expect(canStartAgain(scanItem(['3'], { targets: [target('live', true)] }), [], true)).toBe(
      false,
    );
    expect(canStartAgain(item({ targets: [] }), [], false)).toBe(true);
    expect(canStartAgain(item({ targets: [target('live', false)] }), [], false)).toBe(false);
  });
});

describe("a processing worklist item's state", () => {
  it('is its latest run without a launch from the worklist', () => {
    const idle = item({ launchedBy: null, launchId: null });
    expect(runState(idle, [run(1, 'Complete', 60_000)])[0]).toBe('Complete');
    expect(runState(idle, undefined)[0]).toBe('Not run');
  });

  it('is starting until its launch is read, however long XNAT takes, not an older run', () => {
    expect(runState(item(), [run(1, 'Failed', 2 * HOUR, 'L1')])).toEqual([
      'Starting',
      'indigo',
      'live',
    ]);
    const fresh = run(2, 'Running', 10_000, 'L2');
    expect(runState(item({ targets: [target('live', true)] }), [fresh])[0]).toBe('Running');
  });

  it('stays going while a target has no workflow yet, though a run of the launch ended', () => {
    const it2 = scanItem(['3', '4'], { targets: [{ ...target('final', true), workflow: '7' }] });
    expect(runState(it2, [{ ...run(1, 'Complete', 500, 'L2', '3'), workflow: '7' }])).toEqual([
      'Starting',
      'indigo',
      'live',
    ]);
  });

  it('stays going while another target runs, though one did not start', () => {
    const it2 = scanItem(['3', '4'], {
      targets: [target('final', false, 'No.'), target('live', true)],
    });
    expect(runState(it2, [run(1, 'Running', 500, 'L2', '4')])).toEqual([
      'Running',
      'indigo',
      'live',
    ]);
    expect(whyNotStarted(it2)).toBe('No.');
  });

  it('did not start, once settled, where XNAT refused or gave up on a target', () => {
    const gone = scanItem(['3', '4'], {
      targets: [target('final', false, 'No.'), target('final', true)],
    });
    const done = run(1, 'Complete', 500, 'L2', '4');
    expect(runState(gone, [done])).toEqual(['Did not start', 'rose', 'final']);
    expect(scansToRerun(gone, [done, run(2, 'Failed', HOUR, 'L1', '5')])).toEqual(['5', '3']);
    const refused = item({ launchId: null, launchError: 'No such input' });
    expect(runState(refused, [run(1, 'Complete', HOUR, 'L1')])[0]).toBe('Did not start');
    expect(whyNotStarted(refused)).toBe('No such input');
  });

  it('is its own launch once settled, whatever later run of another launch there is', () => {
    const settled = item({ targets: [target('final', true, '', 'L2', 'E1', 'failed')] });
    const own = run(1, 'Failed', HOUR, 'L2');
    const newer = run(2, 'Complete', 500, 'L9');
    expect(runState(settled, [newer, own])[0]).toBe('Failed');
    expect(ownRuns(settled, [newer, own])).toEqual([own]);
    expect(runState(settled, [newer])[0]).toBe('Failed');
    const idle = item({ launchedBy: null, launchId: null });
    expect(ownRuns(idle, [newer, own])).toEqual([newer, own]);
  });

  it('settles by its launch ID however long ago it was launched', () => {
    const old = new Date(Date.now() - 120 * 24 * HOUR).toISOString();
    const later = run(2, 'Complete', HOUR, 'L9');
    expect(runState(item({ launchedAt: old }), [later])[0]).toBe('Starting');
    const gone = item({ launchedAt: old, targets: [target('final', false, 'No.')] });
    expect(runState(gone, [later])[0]).toBe('Did not start');
  });

  it('ends as its targets did where XNAT shows the reader none of the runs', () => {
    const theirs = item({
      launchedBy: 'mlin',
      targets: [target('final', true, '', 'L2', 'E1', 'failed')],
    });
    expect(runState(theirs, [])).toEqual(['Failed', 'rose', 'final']);
  });
});

describe("a processing worklist's runs", () => {
  afterEach(() => vi.useRealTimers());
  const known = { map: new Map(), missing: [], loading: false, error: null };
  const process = (items: Partial<WorklistItem>[]) =>
    ({ kind: 'process', command: { wrapperId: 4 }, items }) as unknown as Worklist;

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
      launchTargets: async () => ({ targets: [], fromHere: {} }),
    };
    const items = Array.from({ length: 30 }, (_, i) => ({
      id: `E-P${i}`,
      project: `P${i}`,
      state: 'todo',
    })) as WorklistItem[];
    const ctx = { api, me: { username: 'me' } } as unknown as Ctx;
    const { result } = renderHook(() => useRuns(ctx, process(items) as never, known));
    await waitFor(() => expect(result.current.runs?.size).toBe(30));
    expect(asked).toHaveLength(30);
    expect(most).toBeLessThanOrEqual(6);
  });

  it('keep the projects XNAT listed when another fails, name it, and read it again', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    let down = true;
    const runs = vi.fn(async (p: string) => {
      if (p === 'P1' && down) throw new Error('XNAT answered 502.');
      return [{ ...run(1, 'Complete', 5000), session: `E-${p}` }];
    });
    const items = ['P1', 'P2'].map((p) => ({ id: `E-${p}`, project: p, state: 'todo' as const }));
    const ctx = {
      api: { routed: true, runs, launchTargets: async () => ({ targets: [], fromHere: {} }) },
      me: { username: 'me' },
    } as unknown as Ctx;
    const { result } = renderHook(() => useRuns(ctx, process(items) as never, known));
    await waitFor(() => expect(result.current.runs?.get('E-P2')).toHaveLength(1));
    expect(result.current.failed).toEqual(['P1']);
    expect(result.current.error).toBeNull();
    down = false;
    await act(() => vi.advanceTimersByTimeAsync(10_000));
    await waitFor(() => expect(result.current.runs?.get('E-P1')).toHaveLength(1));
    expect(result.current.failed).toEqual([]);
  });

  it('ask often about a launch not settled, and read the runs less often meanwhile', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const runs = vi.fn(async () => [run(1, 'Failed', 45_000)]);
    const launchTargets = vi.fn(async () => ({ targets: [], fromHere: {} }));
    const ctx = {
      api: { routed: true, runs, launchTargets },
      me: { username: 'me' },
    } as unknown as Ctx;
    renderHook(() => useRuns(ctx, process([{ ...item(), project: 'P' }]) as never, known));
    await waitFor(() => expect(launchTargets).toHaveBeenCalledTimes(1));
    for (let n = 0; n < 3; n++) await act(() => vi.advanceTimersByTimeAsync(3100));
    expect(launchTargets).toHaveBeenCalledTimes(4);
    expect(runs.mock.calls.length).toBeLessThanOrEqual(2);
  });

  it("ask about the launches not settled, the reader's own and others', and stop once settled", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const runs = vi.fn(async () => []);
    const launchTargets = vi.fn(async (launches: string[]) => ({
      targets: launches.flatMap((l) =>
        l === 'L2'
          ? [target('final', false, 'No.', 'L2', 'E1')]
          : l === 'L3'
            ? [target('final', true, '', 'L3', 'E2')]
            : [target('final', true, '', 'L4', 'E3')],
      ),
      fromHere: {},
    }));
    const w = process([
      { ...item(), project: 'P' },
      { ...item({ id: 'E2', launchId: 'L3' }), project: 'P' },
      { ...item({ id: 'E3', launchedBy: 'mlin', launchId: 'L4' }), project: 'P' },
    ]);
    const ctx = {
      api: { routed: true, runs, launchTargets },
      me: { username: 'me' },
    } as unknown as Ctx;
    const { result } = renderHook(() => useRuns(ctx, w as never, known));
    await waitFor(() => expect(result.current.read.size).toBe(3));
    expect(launchTargets.mock.calls).toEqual([[['L2', 'L3', 'L4'], expect.any(String)]]);
    const shown = withTargets(w, result.current.read);
    expect(shown.items.map((i) => runState(i, [])[0])).toEqual([
      'Did not start',
      'Complete',
      'Complete',
    ]);
    const calls = runs.mock.calls.length;
    await act(() => vi.advanceTimersByTimeAsync(10_000));
    expect(runs.mock.calls.length).toBe(calls);
  });

  it('read a launch made long ago back as far as it was launched', async () => {
    const old = new Date(Date.now() - 120 * 24 * HOUR).toISOString();
    const launchTargets = vi.fn(async () => ({
      targets: [target('final', false, 'No.')],
      fromHere: {},
    }));
    const runs = vi.fn(async () => [run(2, 'Complete', HOUR, 'L9')]);
    const w = process([
      { ...item({ launchedAt: old }), project: 'P' },
      { ...item({ id: 'E2', launchId: 'L3' }), project: 'P' },
    ]);
    const ctx = { api: { routed: true, runs, launchTargets }, me: { username: 'me' } };
    const { result } = renderHook(() => useRuns(ctx as unknown as Ctx, w as never, known));
    await waitFor(() => expect(result.current.read.size).toBe(2));
    expect(launchTargets).toHaveBeenCalledWith(['L2', 'L3'], old);
    const [first] = withTargets(w, result.current.read).items;
    expect(runState(first, result.current.runs?.get('E1'))[0]).toBe('Did not start');
  });

  it('say when the launches could not be read, and read them again', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const launchTargets = vi
      .fn()
      .mockRejectedValueOnce(new Error('XNAT answered 502.'))
      .mockResolvedValue({ targets: [], fromHere: {} });
    const ctx = {
      api: { routed: true, runs: async () => [], launchTargets },
      me: { username: 'me' },
    } as unknown as Ctx;
    const { result } = renderHook(() =>
      useRuns(ctx, process([{ ...item(), project: 'P' }]) as never, known),
    );
    await waitFor(() => expect(result.current.lookup?.message).toBe('XNAT answered 502.'));
    await act(() => vi.advanceTimersByTimeAsync(3500));
    await waitFor(() => expect(result.current.lookup).toBeNull());
  });
});
