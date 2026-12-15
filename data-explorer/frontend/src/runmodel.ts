/* What XNAT's Container Service runs mean to the pages: their states, times and the latest on
 each target, which to rerun, and a processing worklist item's state. */
import type { Run, Tone, WorklistItem } from './types';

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
export const WAITING = ['Starting', 'Did not start', 'Launched'];
type ItemLaunch = Pick<
  WorklistItem,
  'launchedBy' | 'launchId' | 'launchError' | 'launchTargets' | 'unstarted'
>;
/** Of an item's last launch from this worklist: how many targets it took (its scans, or the
 session), how many of them have a run carrying its launch ID, and which scans have none. */
function launchOf(it: ItemLaunch, runs: Run[] | undefined) {
  const own = (runs || []).filter((r) => !!it.launchId && r.launch === it.launchId);
  const scans = it.launchTargets?.launched;
  const ran = new Set(own.flatMap((r) => (r.scan ? [r.scan] : [])));
  return {
    own,
    wanted: scans ? scans.length : it.launchId ? 1 : 0,
    ran: scans ? scans.filter((s) => ran.has(s)).length : Math.min(own.length, 1),
    missing: (scans || []).filter((s) => !ran.has(s)),
  };
}
/** A processing item's state. Until every target its last launch from this worklist took has a run
 carrying the launch's ID or XNAT gave up on it before a run, the launch is starting to its
 launcher, as it is to a member XNAT shows a run of it, and launched to everyone else: XNAT starts
 runs from a queue and shows a member only their own. Then, where XNAT refused or gave up on any of
 its targets it did not start, else the item's runs say. */
export function runState(
  me: string,
  it: ItemLaunch,
  runs: Run[] | undefined,
): [string, Tone, RunPhase] {
  if (!it.launchedBy) return RUN(summary(runs));
  const l = launchOf(it, runs);
  if (l.ran + (it.unstarted?.count ?? 0) < l.wanted) {
    const going = l.own.filter(isLive);
    if (going.length) return RUN(summary(going));
    return it.launchedBy === me || l.own.length
      ? ['Starting', 'indigo', 'live']
      : ['Launched', 'slate', 'final'];
  }
  if (
    l.ran < l.wanted ||
    Object.keys(it.launchTargets?.refused || {}).length ||
    (!it.launchId && it.launchError)
  )
    return ['Did not start', 'rose', 'final'];
  return RUN(summary(runs));
}
/** Why XNAT started nothing, or not everything, of an item's last launch. */
export const whyNotStarted = (it: ItemLaunch) =>
  it.launchError || it.unstarted?.reason || Object.values(it.launchTargets?.refused || {})[0] || '';
/** The scans of a scan command to run again on an item: those whose last run failed or was
 cancelled, and those of its last launch that XNAT refused or gave up on before a run. */
export const scansToRerun = (it: ItemLaunch, runs: Run[]) => {
  const l = launchOf(it, runs);
  const gone = l.ran + (it.unstarted?.count ?? 0) >= l.wanted ? l.missing : [];
  return [
    ...new Set([...rerunScans(runs), ...gone, ...Object.keys(it.launchTargets?.refused || {})]),
  ];
};
