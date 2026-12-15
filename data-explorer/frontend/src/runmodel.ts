/* What XNAT's Container Service runs mean to the pages: their states, times and the latest on
 each target, which to rerun, and a processing worklist item's state. */
import type { FromHere, LaunchTarget, Run, Tone, WorklistItem } from './types';

export type RunPhase = 'none' | 'final' | 'live';
export type Ran = Pick<Run, 'status' | 'phase' | 'outcome'>;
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

/** What a launch went out to run on one session: its bulk launches, the scans XNAT took (null for a
 session command), those it refused, and why it took nothing. */
export interface Expected {
  launches: string[];
  scans: string[] | null;
  refused: Record<string, string>;
  error: string | null;
}
/** One target of a launch, resolved once: a workflow XNAT listed or a run it shows, or both, with
 the one state ``effective`` gives them; a target the launch expected that has no workflow or run
 yet (``missing``); one XNAT refused; or, until the launch's workflows are read, one that stands
 for them (``unread``). Every state, count, wait, poll and action reads these. */
export interface Resolved<R extends Run = Run> extends Ran {
  kind: 'target' | 'missing' | 'refused' | 'unread';
  launch: string;
  session: string;
  /** Its run, as it stands, where XNAT shows one. */
  run: R | null;
  workflow: LaunchTarget | null;
  /** Its scan, for a scan command, where its run or the launch names it. */
  scan: string | null;
  made: boolean;
  /** Why it didn't start. */
  reason: string;
}
const placeholder = (
  kind: Resolved['kind'],
  scan: string | null = null,
  reason = '',
): Resolved => ({
  kind,
  launch: '',
  session: '',
  run: null,
  workflow: null,
  scan,
  status: kind === 'refused' ? 'Refused' : 'Starting',
  phase: kind === 'refused' ? 'final' : 'live',
  outcome: kind === 'refused' ? 'failed' : null,
  made: false,
  reason,
});
const ofRun = <R extends Run>(r: R, t: LaunchTarget | null = null): Resolved<R> => {
  const { status, phase, outcome } = t ? effective(t, r) : r;
  const launch = r.launch || t?.launch || '';
  const run = t ? runAsIs(r, t) : r;
  return {
    kind: 'target',
    launch,
    session: r.session,
    run: run.launch === launch ? run : { ...run, launch },
    workflow: t,
    scan: r.scan ?? null,
    status,
    phase,
    outcome,
    made: true,
    reason: '',
  };
};
const ofWorkflow = <R extends Run>(t: LaunchTarget): Resolved<R> => ({
  kind: 'target',
  launch: t.launch,
  session: t.session,
  run: null,
  workflow: t,
  scan: null,
  status: t.status,
  phase: t.phase,
  outcome: t.outcome,
  made: t.made,
  reason: t.phase === 'final' && !t.made ? t.reason : '',
});
/** Each entry once, by its key, the last one listed where XNAT lists it more than once. */
const once = <T>(xs: T[], key: (x: T) => string) => [
  ...new Map(xs.map((x) => [key(x), x])).values(),
];
/** The workflows XNAT listed and the runs it shows, resolved once: each workflow with its run,
 and each run whose workflow isn't listed, as XNAT's two listings may be read at different
 moments; each workflow, and each run without one, counted once, as a listing read page by page
 may repeat one. A run takes the launch of the workflow it names where its own listing missed
 it. */
export function listedRecords<R extends Run>(targets: LaunchTarget[], runs: R[]): Resolved<R>[] {
  const ts = once(targets, (t) => t.workflow);
  const rs = once(runs, (r) => (r.workflow ? `wf:${r.workflow}` : `run:${r.id}`));
  const ran = byWorkflow(rs);
  const listed = new Set(ts.map((t) => t.workflow));
  return [
    ...ts.map((t) => (ran.has(t.workflow) ? ofRun(ran.get(t.workflow)!, t) : ofWorkflow<R>(t))),
    ...rs.filter((r) => !r.workflow || !listed.has(r.workflow)).map((r) => ofRun(r)),
  ];
}
/** A launch's targets on a session: the records of it (``read`` once its workflows are), one for
 each target it expected that has no workflow or run yet, and one for each XNAT refused. */
export function expectedAgainst(e: Expected, records: Resolved[], read: boolean): Resolved[] {
  const refused = [
    ...Object.entries(e.refused).map(([scan, why]) => placeholder('refused', scan, why)),
    ...(e.error && !e.launches.length ? [placeholder('refused', null, e.error)] : []),
  ];
  if (!e.launches.length) return refused;
  const own = records.filter((r) => e.launches.includes(r.launch));
  if (!read) return [...own, placeholder('unread'), ...refused];
  const wanted = e.scans ? e.scans.length : 1;
  return [
    ...own,
    ...Array.from({ length: Math.max(0, wanted - own.length) }, () => placeholder('missing')),
    ...refused,
  ];
}
/** The targets of a launch on a session, from what it expected, the workflows XNAT listed of it
 (``undefined`` until read) and the runs on the session. */
export const resolve = (e: Expected, targets: LaunchTarget[] | undefined, runs: Run[]) =>
  expectedAgainst(e, listedRecords(targets || [], runs), !!targets);
/** Where a launch stands on a session: going while any target is going or has no workflow yet,
 else settled; why targets didn't start, even while others go; the targets that ran; and how many
 expected targets have no workflow yet, once the targets are read. */
export interface Settlement {
  live: boolean;
  notStarted: string[];
  ended: Ran[];
  missing: number;
}
/** Where resolved targets leave their launch. */
export const settlement = (rs: Resolved[]): Settlement => ({
  live: rs.some((r) => r.phase === 'live'),
  notStarted: rs.filter((r) => r.phase === 'final' && !r.made).map((r) => r.reason),
  ended: rs.filter((r) => r.phase === 'final' && r.made),
  missing: rs.filter((r) => r.kind === 'missing').length,
});
/** The one rule for when a launch is done, from what it expected, the targets XNAT made
 (``undefined`` until read) and the runs XNAT shows. It is settled once every expected target
 has ended in a run, ended without one, or was refused. */
export const settle = (e: Expected, targets: LaunchTarget[] | undefined, runs: Run[] = []) =>
  settlement(resolve(e, targets, runs));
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
/** Where one bulk launch stands over every session it went to, from its records: from what each
 session expected where that is known, else from every target XNAT made, none of which may still
 be going, and, for a launch from Data Explorer, as many as XNAT took with no project still to
 answer (``counted``). */
export function settleLaunch(
  launch: string,
  expected: Record<string, Expected> | null,
  records: Resolved[],
  counted?: Counted,
): Settlement {
  if (expected)
    return Object.entries(expected)
      .map(([session, e]) =>
        settlement(
          expectedAgainst(
            e,
            records.filter((r) => r.session === session),
            true,
          ),
        ),
      )
      .reduce(merge, SETTLED);
  const ws = records.filter((r) => r.launch === launch);
  const s = settlement(ws);
  return {
    ...s,
    live: s.live || (counted ? counted.pending || ws.length < counted.taken : !ws.length),
    missing: counted ? Math.max(0, counted.taken - ws.length) : 0,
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
/** An item's targets, resolved: those of its last launch from this worklist, or, where it has
 none, every run of the command on it, by the latest run of each target. */
export const resolvedOf = (it: ItemLaunch, runs: Run[] | undefined): Resolved[] =>
  it.launchedBy
    ? resolve(expectedOf(it), it.targets, runs || [])
    : latestOf(runs || []).map((r) => ofRun(r));
/** Every run on an item, each as its record has it with the workflows of its last launch: what its
 tables show, and what its reruns and cancels act on. */
export const runsOf = <R extends Run>(records: Resolved<R>[]) =>
  records.flatMap((r) => (r.run ? [r.run] : []));
export const itemRuns = (it: ItemLaunch, runs: Run[] | undefined) =>
  runsOf(listedRecords(it.targets || [], runs || []));
const STARTING: [string, Tone, RunPhase] = ['Starting', 'indigo', 'live'];
/** The state of resolved targets together: while any is going, its run's, else starting; once all
 have ended, did not start where XNAT refused or gave up on any, else the worst way one ended. */
export function stateOf(rs: Resolved[]): [string, Tone, RunPhase] {
  if (!rs.length) return RUN(null);
  const going = rs.filter(isLive);
  if (going.length) {
    const ran = going.flatMap((r) => (r.run && isLive(r.run) ? [r.run] : []));
    return ran.length ? RUN(summary(ran)) : STARTING;
  }
  if (rs.some((r) => !r.made)) return ['Did not start', 'rose', 'final'];
  return RUN(
    [...rs].sort((a, b) => WORST.indexOf(a.outcome || '') - WORST.indexOf(b.outcome || ''))[0],
  );
}
/** A processing item's state, from its targets resolved: those of its last launch from this
 worklist, whatever later run of another launch there is, or its latest runs where it has none. */
export const runState = (it: ItemLaunch, runs: Run[] | undefined) => stateOf(resolvedOf(it, runs));
/** Whether a target of an item's last launch has no workflow in XNAT yet, once its targets are
 read: the one case where it may be run again before it settles. */
export const noWorkflowYet = (it: ItemLaunch, runs: Run[] = []) =>
  resolvedOf(it, runs).some((r) => r.kind === 'missing');
/** The runs on an item whose launch neither XNAT's runs listing nor a workflow of its last launch
 names: any of them may be a target of that launch. */
const unplaced = (it: ItemLaunch, runs: Run[]) =>
  runsOf(listedRecords(it.targets || [], runs)).filter((r) => !r.launch);
/** The scans of an item's last launch that XNAT took and has no workflow of yet: none unless the
 runs of that launch name the scan of every workflow it has, since XNAT's listing of workflows
 doesn't; of those, none that a run of an unknown launch is on. */
export const scansToStart = (it: ItemLaunch, runs: Run[]) => {
  const rs = resolvedOf(it, runs);
  const missing = rs.filter((r) => r.kind === 'missing').length;
  const ran = new Set(rs.flatMap((r) => (r.run?.scan ? [r.run.scan] : [])));
  const left = (it.launchTargets?.launched || []).filter((x) => !ran.has(x));
  if (!missing || left.length !== missing) return [];
  const unsure = new Set(unplaced(it, runs).flatMap((r) => (r.scan ? [r.scan] : [])));
  return left.filter((x) => !unsure.has(x));
};
/** Whether an item's last launch may be started again on what XNAT has no workflow of yet: the
 session, where no run of an unknown launch is on it, or for a scan command, the scans
 ``scansToStart`` names. */
export const canStartAgain = (it: ItemLaunch, runs: Run[], onScans: boolean) =>
  onScans
    ? scansToStart(it, runs).length > 0
    : noWorkflowYet(it, runs) && !unplaced(it, runs).length;
/** Why XNAT started nothing, or not everything, of an item's last launch. */
export const whyNotStarted = (it: ItemLaunch) => settlement(resolvedOf(it, [])).notStarted[0] || '';
/** The scans of a scan command to run again on an item: those whose last run, as it stands, failed
 or was cancelled, and, once its last launch is settled, those of it that XNAT refused or that
 have no run of it. */
export const scansToRerun = (it: ItemLaunch, runs: Run[]) => {
  const rs = resolvedOf(it, runs);
  const s = settlement(rs);
  const ran = new Set(rs.flatMap((r) => (r.run?.scan ? [r.run.scan] : [])));
  const missing =
    !s.live && s.notStarted.length
      ? (it.launchTargets?.launched || []).filter((x) => !ran.has(x))
      : [];
  return [
    ...new Set([
      ...rerunScans(itemRuns(it, runs)),
      ...missing,
      ...Object.keys(it.launchTargets?.refused || {}),
    ]),
  ];
};
