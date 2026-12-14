/* What XNAT's Container Service runs mean to the pages: their states, times and the latest on
 each target, which to rerun, and a processing worklist item's state. */
import type { Run, Tone, WorklistItem } from './types';

export type RunPhase = 'none' | 'final' | 'live';
// Container Service's statuses. One it doesn't list here shows as XNAT gave it and counts as over,
// so the page never waits on it.
export const RUN = (status: string | null | undefined): [string, Tone, RunPhase] =>
  !status
    ? ['Not run', 'slate', 'none']
    : /^complete/i.test(status)
      ? ['Complete', 'emerald', 'final']
      : /^(?:killed|failed \(killed\))/i.test(status)
        ? ['Cancelled', 'amber', 'final']
        : /^(?:failed|died|error)/i.test(status)
          ? ['Failed', 'rose', 'final']
          : /^(?:running|finalizing)/i.test(status)
            ? ['Running', 'indigo', 'live']
            : /^(?:created|pending|waiting|queued|staging)/i.test(status)
              ? ['Queued', 'indigo', 'live']
              : [status, 'slate', 'final'];
/** A run that ended without finishing, so it may be run again: failed or cancelled. */
export const unfinished = (status: string | null | undefined) =>
  ['Failed', 'Cancelled'].includes(RUN(status)[0]);
/** A time from XNAT as ISO text, or '' when it is missing or unreadable. */
export const when = (at: number | string | null | undefined) => {
  const t =
    at == null
      ? NaN
      : new Date(typeof at === 'number' ? at : String(at).replace(' ', 'T')).getTime();
  return isNaN(t) ? '' : new Date(t).toISOString();
};

/** A session's runs, newest first, as the latest on each thing they ran on: the session itself,
 or each scan. */
export const latest = (runs: Run[] | undefined): Run[] => {
  const seen = new Set<string>();
  return (runs || []).filter((r) => {
    const key = r.scan ?? '';
    if (seen.has(key)) return false;
    seen.add(key);
    return true;
  });
};
/** The run that stands for a session's state: one still going, else one that did not finish,
 else the newest. */
export const summary = (runs: Run[] | undefined): Run | undefined => {
  const l = latest(runs);
  return l.find((r) => RUN(r.status)[2] === 'live') || l.find((r) => unfinished(r.status)) || l[0];
};

export const ms = (at: number | string | null | undefined) => Date.parse(when(at)) || 0;
/** When a run was launched, or its last change where XNAT gave no history. */
export const launchedAt = (r: Run) => ms(r.launched ?? r.at);

// How long a launch waits for its run to show in XNAT, which starts runs from a queue. A run that
// fails before it starts leaves none behind.
export const STARTING_MS = 5 * 60 * 1000;
export const isLive = (r: Run) => RUN(r.status)[2] === 'live';
/** Runs by scan, then newest first. */
export const byScan = (runs: Run[]) =>
  [...runs].sort(
    (a, b) =>
      (a.scan ?? '').localeCompare(b.scan ?? '', undefined, { numeric: true }) ||
      (Number(b.id) || 0) - (Number(a.id) || 0),
  );
export const newestFirst = (a: Run, b: Run) =>
  launchedAt(b) - launchedAt(a) || (Number(b.id) || 0) - (Number(a.id) || 0);

/** The latest run of each command on each session or scan. */
export const latestOf = <T extends Run>(runs: T[]) => {
  const seen = new Set<string>();
  return [...runs].sort(newestFirst).filter((r) => {
    const key = `${r.wrapperId}:${r.session}:${r.scan ?? ''}`;
    if (seen.has(key)) return false;
    seen.add(key);
    return true;
  });
};

/** A launch's runs to run again: those that failed or were cancelled, unless a later run of the
 same command on the same session or scan is going or finished. */
export const toRerun = <T extends Run>(l: { runs: T[] }, all: Run[]) => {
  const newest = new Map(
    latestOf(all).map((r) => [`${r.wrapperId}:${r.session}:${r.scan ?? ''}`, r]),
  );
  return latestOf(l.runs).filter(
    (r) =>
      unfinished(r.status) &&
      newest.get(`${r.wrapperId}:${r.session}:${r.scan ?? ''}`)?.id === r.id,
  );
};

export const RERUN = ['Failed', 'Cancelled', 'Did not start'];
// States of a launch from the worklist that has no run in XNAT yet.
export const WAITING = ['Starting', 'Did not start', 'Launched'];
// A launch is recorded once XNAT has taken all its runs, so its runs may show up shortly before
// it, and those of a large launch, sent 200 at a time, well before.
const LAUNCH_NEAR_MS = 60_000;
const LAUNCH_LONG_MS = 30 * 60_000;
type ItemLaunch = Pick<WorklistItem, 'launchedBy' | 'launchedAt'>;
/** The reader's own launch from this worklist that XNAT may not have started yet. */
export const justLaunched = (me: string, it: ItemLaunch) =>
  it.launchedBy === me && Date.now() - Date.parse(it.launchedAt || '') < STARTING_MS;
/** A processing item's state: from its runs XNAT shows the reader, unless its last launch from
 this worklist has none yet, since XNAT starts runs from a queue and shows a member only their
 own runs. */
export function runState(
  me: string,
  it: ItemLaunch,
  runs: Run[] | undefined,
): [string, Tone, RunPhase] {
  const at = Date.parse(it.launchedAt || '');
  const since = (before: number) => (runs || []).some((r) => launchedAt(r) >= at - before);
  if (!it.launchedBy || !at || since(LAUNCH_NEAR_MS)) return RUN(summary(runs)?.status);
  if (it.launchedBy !== me) return ['Launched', 'slate', 'final'];
  if (justLaunched(me, it)) return ['Starting', 'indigo', 'live'];
  return since(LAUNCH_LONG_MS) ? RUN(summary(runs)?.status) : ['Did not start', 'rose', 'final'];
}
