/* What XNAT's Container Service runs mean to the pages: their states, times and the latest on
 each target, which to rerun, and a processing worklist item's state. */
import type { FromHere, LaunchTarget, Run, Tone, WorklistItem } from './types';

export type RunPhase = 'none' | 'final' | 'live';
type Ran = Pick<Run, 'status' | 'phase' | 'outcome'>;
/** A run's state as label, tone and phase, from the server's phase and outcome; the status names
 a live one. */
export const RUN = (r: Ran | null | undefined): [string, Tone, RunPhase] =>
  !r
    ? ['Not run', 'slate', 'none']
    : r.phase === 'live'
      ? [
          /^(?:running|finalizing)/i.test(r.status)
            ? 'Running'
            : /^(?:created|pending|waiting|queued|staging)/i.test(r.status)
              ? 'Queued'
              : r.status,
          'indigo',
          'live',
        ]
      : r.outcome === 'complete'
        ? ['Complete', 'emerald', 'final']
        : r.outcome === 'cancelled'
          ? ['Cancelled', 'amber', 'final']
          : ['Failed', 'rose', 'final'];
/** A run that ended without finishing, so it may be run again: failed or cancelled. */
export const unfinished = (r: Ran) => r.phase === 'final' && r.outcome !== 'complete';
/** A time from XNAT as ISO text, or '' when it is missing or unreadable. */
export const when = (at: number | string | null | undefined) => {
  const t =
    at == null
      ? NaN
      : new Date(typeof at === 'number' ? at : String(at).replace(' ', 'T')).getTime();
  return isNaN(t) ? '' : new Date(t).toISOString();
};

/** The run that stands for a session's state: one still going, else one that did not finish,
 else the newest. */
export const summary = (runs: Run[] | undefined): Run | undefined => {
  const l = latestOf(runs || []);
  return l.find(isLive) || l.find(unfinished) || l[0];
};

export const ms = (at: number | string | null | undefined) => Date.parse(when(at)) || 0;
/** When a run was launched, or its last change where XNAT gave no history. */
export const launchedAt = (r: Run) => ms(r.launched ?? r.at);

export const isLive = (r: Ran) => r.phase === 'live';
/** Runs by scan, then newest first. */
export const byScan = (runs: Run[]) =>
  [...runs].sort(
    (a, b) =>
      (a.scan ?? '').localeCompare(b.scan ?? '', undefined, { numeric: true }) ||
      (Number(b.id) || 0) - (Number(a.id) || 0),
  );
export const newestFirst = (a: Run, b: Run) =>
  launchedAt(b) - launchedAt(a) || (Number(b.id) || 0) - (Number(a.id) || 0);

const target = (r: Run) => `${r.wrapperId}:${r.session}:${r.scan ?? ''}`;
/** The latest run of each command on each session or scan, newest first. */
export const latestOf = <T extends Run>(runs: T[]) => {
  const seen = new Set<string>();
  return [...runs].sort(newestFirst).filter((r) => {
    if (seen.has(target(r))) return false;
    seen.add(target(r));
    return true;
  });
};

/** Runs to run again: those that failed or were cancelled, unless a later run of the same command
 on the same session or scan, among ``all``, is going or finished. */
export const toRerun = <T extends Run>(runs: T[], all: Run[] = runs) => {
  const newest = new Map(latestOf(all).map((r) => [target(r), r]));
  return latestOf(runs).filter((r) => unfinished(r) && newest.get(target(r))?.id === r.id);
};
/** The scans whose last run to rerun, for a scan command. */
export const rerunScans = (runs: Run[]) => toRerun(runs).flatMap((r) => (r.scan ? [r.scan] : []));

export const RERUN = ['Failed', 'Cancelled', 'Did not start'];
// States of a launch from the worklist that has no run in XNAT yet.
export const WAITING = ['Starting', 'Did not start'];
/** A target as it stands: by its run where XNAT shows one, else by its workflow, and by its
 workflow too where the run was read going but the workflow has since ended. A workflow ends a
 little after its run, and runs may be read before workflows. */
export const effective = (t: LaunchTarget, r: Run | undefined): LaunchTarget =>
  !r || (isLive(r) && t.phase === 'final')
    ? t
    : { ...t, status: r.status, phase: r.phase, outcome: r.outcome, made: true };
/** A run as it stands, by the same rule: ended where its workflow has, though read going. */
export const runAsIs = <T extends Run>(r: T, t: LaunchTarget | undefined): T =>
  t && isLive(r) && t.phase === 'final'
    ? { ...r, status: t.status, phase: t.phase, outcome: t.outcome }
    : r;
const byWorkflow = <T extends { workflow?: string }>(xs: T[]) =>
  new Map(xs.flatMap((x) => (x.workflow ? [[x.workflow, x] as const] : [])));
/** Targets as they stand with the runs of them among ``runs``. */
export const targetsWith = (targets: LaunchTarget[] | undefined, runs: Run[]) => {
  const ran = byWorkflow(runs);
  return targets?.map((t) => effective(t, ran.get(t.workflow)));
};
/** Runs as they stand with their workflows among ``targets``. */
export const runsWith = <T extends Run>(runs: T[], targets: LaunchTarget[] | undefined) => {
  const listed = byWorkflow(targets || []);
  return runs.map((r) => runAsIs(r, r.workflow ? listed.get(r.workflow) : undefined));
};

/** What a launch went out to run on one session: its bulk launches, the scans XNAT took (null for a
 session command), those it refused, and why it took nothing. */
export interface Expected {
  launches: string[];
  scans: string[] | null;
  refused: Record<string, string>;
  error: string | null;
}
/** Where a launch stands on a session: going while any target is going or has no workflow yet,
 else settled; why targets didn't start, even while others go; the targets that ran; and how many
 expected targets have no workflow yet, once the targets are read. */
export interface Settlement {
  live: boolean;
  notStarted: string[];
  ended: LaunchTarget[];
  missing: number;
}
/** The one rule for when a launch is done, from what it expected and the targets XNAT made
 (``undefined`` until read). It is settled once every expected target has ended in a run, ended
 without one, or was refused. */
export function settle(e: Expected, targets: LaunchTarget[] | undefined): Settlement {
  const refusals = [
    ...Object.values(e.refused),
    ...(e.error && !e.launches.length ? [e.error] : []),
  ];
  if (!e.launches.length) return { live: false, notStarted: refusals, ended: [], missing: 0 };
  const ws = (targets || []).filter((t) => e.launches.includes(t.launch));
  const wanted = e.scans ? e.scans.length : 1;
  return {
    live: !targets || ws.some((t) => t.phase === 'live') || ws.length < wanted,
    notStarted: [
      ...ws.filter((t) => t.phase === 'final' && !t.made).map((t) => t.reason),
      ...refusals,
    ],
    ended: ws.filter((t) => t.phase === 'final' && t.made),
    missing: targets ? Math.max(0, wanted - ws.length) : 0,
  };
}
/** Where several launches stand together: going while any is. */
export const merge = (a: Settlement, b: Settlement): Settlement => ({
  live: a.live || b.live,
  notStarted: [...a.notStarted, ...b.notStarted],
  ended: [...a.ended, ...b.ended],
  missing: a.missing + b.missing,
});
export const SETTLED: Settlement = { live: false, notStarted: [], ended: [], missing: 0 };
/** What a launch from Data Explorer expects of one of its bulk launches, as the server keeps it:
 how many targets XNAT took in it, and whether a project of the launch is still to answer. */
export interface Counted {
  taken: number;
  pending: boolean;
}
/** The bulk launches of a launch from Data Explorer, in the projects the reader can read. */
export const launchIdsIn = (h: FromHere) =>
  Object.values(h.projects).flatMap((a) => (a?.launch ? [a.launch] : []));
/** The projects of a launch from Data Explorer still to answer, of those the reader can read. */
export const unanswered = (h: FromHere) => Object.values(h.projects).filter((a) => !a).length;
export const countedIn = (h: FromHere, launch: string): Counted => ({
  taken: Object.values(h.projects).find((a) => a?.launch === launch)?.taken ?? 0,
  pending: unanswered(h) > 0,
});
/** Where one bulk launch stands over every session it went to: from what each session expected
 where that is known, else from every target XNAT made, none of which may still be going, and, for
 a launch from Data Explorer, as many as XNAT took with no project still to answer (``counted``). */
export function settleLaunch(
  launch: string,
  expected: Record<string, Expected> | null,
  targets: LaunchTarget[] | undefined,
  counted?: Counted,
): Settlement {
  if (expected)
    return Object.entries(expected)
      .map(([session, e]) =>
        settle(
          e,
          targets?.filter((t) => t.session === session),
        ),
      )
      .reduce(merge, SETTLED);
  const ws = targets?.filter((t) => t.launch === launch);
  return {
    live:
      !ws ||
      (counted ? counted.pending || ws.length < counted.taken : !ws.length) ||
      ws.some((t) => t.phase === 'live'),
    notStarted: (ws || []).filter((t) => t.phase === 'final' && !t.made).map((t) => t.reason),
    ended: (ws || []).filter((t) => t.phase === 'final' && t.made),
    missing: ws && counted ? Math.max(0, counted.taken - ws.length) : 0,
  };
}

type ItemLaunch = Pick<
  WorklistItem,
  'id' | 'launchedBy' | 'launchId' | 'launchError' | 'launchTargets' | 'targets'
>;
/** What an item's last launch from this worklist expected. */
export const expectedOf = (it: ItemLaunch): Expected => ({
  launches: it.launchId ? [it.launchId] : [],
  scans: it.launchTargets ? it.launchTargets.launched : null,
  refused: it.launchTargets?.refused || {},
  error: it.launchError ?? null,
});
const WORST = ['failed', 'cancelled', 'complete'];
/** The runs an item's state comes from: those of its last launch from this worklist, by launch ID,
 or every run of the command on it where it has none. */
export const ownRuns = (it: ItemLaunch, runs: Run[] | undefined): Run[] =>
  it.launchedBy ? (runs || []).filter((r) => !!r.launch && r.launch === it.launchId) : runs || [];
/** A processing item's state. While its last launch from this worklist is going, its going run,
 else starting; once settled, did not start where XNAT refused or gave up on any target, else the
 runs of that launch say, or, where XNAT shows the reader none of them, how its targets ended. */
export function runState(it: ItemLaunch, runs: Run[] | undefined): [string, Tone, RunPhase] {
  if (!it.launchedBy) return RUN(summary(ownRuns(it, runs)));
  const own = runsWith(ownRuns(it, runs), it.targets);
  const s = settle(expectedOf(it), targetsWith(it.targets, own));
  if (s.live) {
    const going = own.filter(isLive);
    return going.length ? RUN(summary(going)) : ['Starting', 'indigo', 'live'];
  }
  if (s.notStarted.length) return ['Did not start', 'rose', 'final'];
  if (own.length || !s.ended.length) return RUN(summary(own));
  return RUN(
    [...s.ended].sort((a, b) => WORST.indexOf(a.outcome || '') - WORST.indexOf(b.outcome || ''))[0],
  );
}
/** Whether a target of an item's last launch has no workflow in XNAT yet, once its targets are
 read: the one case where it may be run again before it settles. */
export const noWorkflowYet = (it: ItemLaunch) => settle(expectedOf(it), it.targets).missing > 0;
/** The scans of an item's last launch that XNAT took and has no workflow of yet: none unless the
 runs of that launch name the scan of every workflow it has, since XNAT's listing of workflows
 doesn't. */
export const scansToStart = (it: ItemLaunch, runs: Run[]) => {
  const { missing } = settle(expectedOf(it), it.targets);
  const ran = new Set(ownRuns(it, runs).flatMap((r) => (r.scan ? [r.scan] : [])));
  const left = (it.launchTargets?.launched || []).filter((x) => !ran.has(x));
  return missing > 0 && left.length === missing ? left : [];
};
/** Whether an item's last launch may be started again on what XNAT has no workflow of yet: the
 session, or for a scan command, the scans ``scansToStart`` names. */
export const canStartAgain = (it: ItemLaunch, runs: Run[], onScans: boolean) =>
  onScans ? scansToStart(it, runs).length > 0 : noWorkflowYet(it);
/** Why XNAT started nothing, or not everything, of an item's last launch. */
export const whyNotStarted = (it: ItemLaunch) =>
  settle(expectedOf(it), it.targets).notStarted[0] || '';
/** The scans of a scan command to run again on an item: those whose last run failed or was
 cancelled, and, once its last launch is settled, those of it that XNAT refused or that have no
 run of it. */
export const scansToRerun = (it: ItemLaunch, runs: Run[]) => {
  const s = settle(expectedOf(it), targetsWith(it.targets, ownRuns(it, runs)));
  const ran = new Set(
    runs
      .filter((r) => !!r.launch && r.launch === it.launchId)
      .flatMap((r) => (r.scan ? [r.scan] : [])),
  );
  const missing =
    !s.live && s.notStarted.length
      ? (it.launchTargets?.launched || []).filter((x) => !ran.has(x))
      : [];
  return [
    ...new Set([...rerunScans(runs), ...missing, ...Object.keys(it.launchTargets?.refused || {})]),
  ];
};
