/* XNAT Container Service runs: a session's runs, and the runs page, a table of launches with the
 one picked open beside it. XNAT shows a user the runs they launched and, in projects they own,
 everyone's. */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { Ctx } from './ctx';
import { fmt } from './format';
import { ApiError, errorText } from './http';
import { xnatProject } from './inactive';
import { RunSheet } from './process';
import {
  COMPLETE_AGAIN,
  RunPanel,
  RunTable,
  byWho,
  cancelRuns,
  cancelledText,
  rerunText,
  shortTime,
  useScanNames,
} from './runview';
import {
  RUN,
  SETTLED,
  countedIn,
  effective,
  isLive,
  latestOf,
  launchIdsIn,
  launchedAt,
  merge,
  ms,
  newestFirst,
  runsWith,
  settle,
  settleLaunch,
  toRerun,
  unanswered,
  unfinished,
  type Expected,
  type RunPhase,
  type Settlement,
} from './runmodel';
import type {
  Api,
  FromHere,
  InputValues,
  LaunchTarget,
  Launched,
  Run,
  Session,
  Tone,
  WorklistCommand,
} from './types';
import {
  Failed,
  Icon,
  Loading,
  Notice,
  Pill,
  useLoad,
  usePoll,
  useSessions,
  useWaitMs,
} from './ui';

// How often a page reads runs again: soon while some run or launch is going, else now and then.
export const pollMs = (live: boolean) => (live ? 8000 : 60000);

/** How runs' commands are named: by their wrappers' labels, else, once those are in, their
 image. */
export function useCommandNames(ctx: Ctx, runs: Run[]) {
  const ids = [
    ...new Set(runs.map((r) => r.commandId).filter((x): x is number => typeof x === 'number')),
  ].sort((a, b) => a - b);
  const got = useLoad(
    () => Promise.all(ids.map((id) => ctx.api.commandWrappers(id).catch(() => []))),
    [ids.join()],
    { keep: true },
  );
  const named = new Map((got.data || []).flat().map((w) => [w.wrapperId, w.label || w.name]));
  return (r: Run) =>
    named.get(r.wrapperId) || (got.loading ? '…' : r.image || `Command ${r.wrapperId}`);
}

/** The command a run ran, to launch again with the inputs it ran with where XNAT shows them. */
export async function commandOf(ctx: Ctx, r: Run, fallback: string): Promise<WorklistCommand> {
  let inputs: InputValues = {};
  let label = fallback;
  try {
    const named = r.commandId ? await ctx.api.commandWrappers(r.commandId) : [];
    label = named.find((w) => w.wrapperId === r.wrapperId)?.label || fallback;
  } catch {
    // Named as the list names it.
  }
  try {
    const d = await ctx.api.runDetail(r.id);
    if (!d.redacted) inputs = Object.fromEntries(d.inputs.map((i) => [i.name, i.value]));
  } catch {
    // Launched with the defaults instead.
  }
  return {
    wrapperId: r.wrapperId,
    label,
    root: r.root || (r.scan ? 'scan' : 'session'),
    ...(r.scan ? { level: 'scan' as const } : {}),
    inputs,
  };
}

/** The bulk launches XNAT ran a launch in, one per project. */
export const launchesOf = (r: Launched) => [...new Set(Object.values(r.launchIds || {}))];

/** What a launch did, in a sentence. */
export const launchSummary = (r: Launched) =>
  `Launched ${fmt.plural(r.launched, 'run')}${r.failed ? `. ${r.failed} did not start: ${r.messages[0] || 'see XNAT'}` : '.'}${r.skipped ? ` ${fmt.plural(r.skipped, 'scan')} left out: this command doesn't take ${r.skipped === 1 ? 'its' : 'their'} type.` : ''}${r.unrecorded ? ` ${r.unrecorded}` : ''}`;

/** What a launch expected on one session, from its answer. */
export const expectedIn = (r: Launched, session: string): Expected => ({
  launches: r.launchIds?.[session] ? [r.launchIds[session]] : [],
  scans: r.scans?.[session]?.launched ?? null,
  refused: r.scans?.[session]?.refused ?? {},
  error: r.refused?.[session] ?? null,
});
/** A launch from here on one session, when it was made, and what it expected there. */
export interface Pending {
  label: string;
  at: string;
  expected: Expected;
}
export const pendingOf = (label: string, session: string, r: Launched): Pending => ({
  label,
  at: new Date().toISOString(),
  expected: expectedIn(r, session),
});
// What each launch made in this tab expected on each of its sessions, and when it was made, for
// the Runs page.
const made = new Map<string, Record<string, Expected>>();
const madeAt = new Map<string, string>();
/** Keeps what a launch expected, so the Runs page can tell when it is done. */
export function remember(r: Launched) {
  const at = new Date().toISOString();
  for (const s of Object.keys(r.launchIds || {})) {
    const e = expectedIn(r, s);
    for (const l of e.launches) {
      made.set(l, { ...made.get(l), [s]: e });
      if (!madeAt.has(l)) madeAt.set(l, at);
    }
  }
}

/** What XNAT made of the targets of launches, and what each launch from Data Explorer among them
 expects: those in ``asked`` are read while there are any, every 3 seconds for 2 minutes, then
 every 30, never while the last read is out, back to when the oldest of them was made where that
 is known (``since``). A launch keeps what was read of it last; a read that fails says so, and
 ``retry`` reads again at once. */
export function useLaunchTargets(api: Api, asked: string[], since: string | undefined) {
  const key = asked.join('\n');
  const [read, setRead] = useState<{
    got: Map<string, LaunchTarget[]>;
    fromHere: Record<string, FromHere>;
    error: Error | null;
  }>({ got: new Map(), fromHere: {}, error: null });
  const [tick, setTick] = useState(0);
  const busy = useRef(false);
  // Only the latest read may answer or end the wait, so one asked before the launches changed, or
  // were cleared, can't free a poll that would drop the read still out, or answer for nothing.
  const latest = useRef(0);
  useEffect(() => {
    const mine = ++latest.current;
    if (!key) {
      busy.current = false;
      return undefined;
    }
    busy.current = true;
    let on = true;
    const ours = () => on && latest.current === mine;
    const ls = key.split('\n');
    api
      .launchTargets(ls, since)
      .then(
        ({ targets, fromHere }) =>
          ours() &&
          setRead((r) => {
            const got = new Map(r.got);
            for (const l of ls)
              got.set(
                l,
                targets.filter((t) => t.launch === l),
              );
            return { got, fromHere: { ...r.fromHere, ...fromHere }, error: null };
          }),
        (error: Error) => ours() && setRead((r) => ({ ...r, error })),
      )
      .finally(() => {
        if (latest.current === mine) busy.current = false;
      });
    return () => {
      on = false;
    };
  }, [api, key, since, tick]);
  usePoll(() => setTick((n) => n + 1), useWaitMs(!!key), busy);
  return {
    got: read.got,
    fromHere: read.fromHere,
    error: read.error,
    retry: () => setTick((n) => n + 1),
  };
}
/** The targets of these launches, once every one is read. */
export const targetsOf = (got: Map<string, LaunchTarget[]>, launches: string[]) =>
  launches.every((l) => got.has(l)) ? launches.flatMap((l) => got.get(l)!) : undefined;

interface Rerun {
  command: WorklistCommand;
  sessions: Session[];
  only?: Record<string, string[]>;
  again: boolean;
}

/** Every run on a session that XNAT shows the user, of any command and launcher, newest first, as
 a table; the run picked opens below with its log. A launch from the session page shows at once,
 as starting, until a run with its launch ID appears or XNAT says it gave up on it. */
export function SessionRuns({
  ctx,
  session,
  pending,
  onLaunched,
  onEnded,
}: {
  ctx: Ctx;
  session: Session;
  pending: Pending | null;
  onLaunched: (p: Pending, r: Launched) => void;
  /** Called when a run shown going has ended. */
  onEnded?: () => void;
}) {
  const project = xnatProject(session);
  const [tick, setTick] = useState(0);
  const [picked, setPicked] = useState<Run['id'] | null>(null);
  const [rerun, setRerun] = useState<Rerun | null>(null);
  const got = useLoad(() => ctx.api.runs(project), [project], { refresh: tick, keep: true });
  const all = useMemo(
    () => (got.data || []).filter((r) => r.session === session.id).sort(newestFirst),
    [got.data, session.id],
  );
  const label = useCommandNames(ctx, all);
  const scanNames = useScanNames(
    ctx,
    session,
    all.some((r) => r.scan),
  );
  const launched = pending?.expected.launches || [];
  const [settled, setSettled] = useState(false);
  const read = useLaunchTargets(ctx.api, pending && !settled ? launched : [], pending?.at);
  const listed = targetsOf(read.got, launched)?.filter((t) => t.session === session.id);
  const runs = runsWith(all, listed);
  const own = runs.filter((r) => !!r.launch && launched.includes(r.launch));
  const where = pending ? settle(pending.expected, listed, all) : null;
  if (where && !where.live !== settled) setSettled(!where.live);
  const waiting = !!where?.live && !own.length;
  usePoll(
    () => setTick((n) => n + 1),
    pollMs(runs.some(isLive) || !!where?.live),
    () => got.busy,
  );
  const going = runs.filter(isLive).map((r) => String(r.id));
  const was = useRef<string[]>([]);
  useEffect(() => {
    if (was.current.some((id) => !going.includes(id))) onEnded?.();
    was.current = going;
  });
  const open = runs.find((r) => r.id === picked) || null;
  const again = async (r: Run) => {
    try {
      setRerun({
        command: await commandOf(ctx, r, label(r)),
        sessions: [session],
        only: r.scan ? { [session.id]: [r.scan] } : undefined,
        again: RUN(r)[0] === 'Complete',
      });
    } catch (e) {
      ctx.toast(errorText(e));
    }
  };
  const scanCell = (r: Run) =>
    r.scan ? (
      <>
        {r.scan}
        {scanNames.get(r.scan) && <span className="muted"> · {scanNames.get(r.scan)}</span>}
      </>
    ) : (
      <span className="muted">Session</span>
    );
  return (
    <div className="runs-tab">
      {got.error && <Failed error={got.error} />}
      {!got.data && got.loading && <Loading what="the runs" />}
      {pending && waiting && (
        <Notice kind="info" icon="orchestrator">{`${pending.label}: waiting to start.`}</Notice>
      )}
      {pending && where && where.notStarted.length > 0 && (
        <Notice kind="info" icon="orchestrator">
          {!where.live && !where.ended.length && !own.length
            ? `${pending.label}: launched, but it didn't start: ${where.notStarted[0]}`
            : `${pending.label}: ${fmt.plural(where.notStarted.length, 'run')} didn't start: ${where.notStarted[0]}`}
        </Notice>
      )}
      {pending && read.error && (
        <Notice kind="warning">
          {`Couldn't read how the launch stands: ${read.error.message} `}
          <button className="link" onClick={read.retry}>
            Try again
          </button>
        </Notice>
      )}
      {got.data &&
        (runs.length ? (
          <RunTable
            ctx={ctx}
            runs={runs}
            cols={[
              ['Command', (r) => <b>{label(r)}</b>],
              ['Scan', scanCell],
            ]}
            picked={picked}
            onPick={(r) => setPicked(picked === r.id ? null : r.id)}
          />
        ) : (
          !waiting &&
          !where?.notStarted.length && (
            <div className="panel empty">
              <Icon name="orchestrator" />
              <span>No runs on this session.</span>
            </div>
          )
        ))}
      {open && (
        <RunPanel
          key={open.id}
          ctx={ctx}
          run={open}
          title={
            <>
              <b>{label(open)}</b>
              {open.scan && <span className="muted">{` · Scan ${open.scan}`}</span>}
            </>
          }
          project={project}
          onChanged={() => setTick((n) => n + 1)}
          onRerun={again}
        />
      )}
      {rerun && (
        <RunSheet
          ctx={ctx}
          sessions={rerun.sessions}
          command={rerun.command}
          only={rerun.only}
          title={`Run ${rerun.command.label} again`}
          warn={rerun.again ? COMPLETE_AGAIN : undefined}
          onLaunched={(c, r) => {
            setRerun(null);
            onLaunched(pendingOf(c.label, session.id, r), r);
            setTick((n) => n + 1);
          }}
          onClose={() => setRerun(null)}
        />
      )}
    </div>
  );
}

/* ---------- telling the launchpad when launches end ---------- */
// How often to look again while a launch of the user's is going, how many looks a new launch gets
// before its runs show up as going, and the longest wait after a failed look.
export const RUN_NOTICE_MS = 45_000;
const NEW_LAUNCH_LOOKS = 3;
const RETRY_MAX_MS = 15 * 60_000;

/** Asks the server to send the launchpad notice for each of the user's launches that has ended:
 once when the app opens, then every RUN_NOTICE_MS while any is going or one was just launched, or
 while a notice is unsent; with nothing going, each time after twice the wait while the same
 number stay unsent. A look the server fails or never answers is tried again, each time after
 twice the wait. Returns what to call after a launch. */
export function useRunNotices(api: Api, on: boolean) {
  const [launched, setLaunched] = useState(0);
  useEffect(() => {
    if (!on) return undefined;
    let stopped = false;
    let timer: number | undefined;
    let grace = launched ? NEW_LAUNCH_LOOKS : 0;
    let failed = 0;
    let last = -1;
    let same = 0;
    const look = () =>
      api.notifyRuns().then(
        (r) => {
          failed = 0;
          if (stopped || (!r.going && !r.unsent && grace-- <= 0)) return;
          same = !r.going && r.unsent && r.unsent === last ? same + 1 : 0;
          last = r.going ? -1 : r.unsent;
          timer = window.setTimeout(look, Math.min(RUN_NOTICE_MS * 2 ** same, RETRY_MAX_MS));
        },
        (e: unknown) => {
          if (stopped || (e instanceof ApiError && e.status < 500)) return;
          timer = window.setTimeout(look, Math.min(RUN_NOTICE_MS * 2 ** failed++, RETRY_MAX_MS));
        },
      );
    look();
    return () => {
      stopped = true;
      window.clearTimeout(timer);
    };
  }, [api, on, launched]);
  return useCallback(() => setLaunched((n) => n + 1), []);
}

/* ---------- the runs page ---------- */
type Placed = Run & { project: string };
export interface Launch {
  key: string;
  /** XNAT's bulk launches: one per project for a launch from Data Explorer, else one, or none for
   a run without one. */
  launches: string[];
  projects: string[];
  user: string;
  from: number;
  /** Its runs, each as it stands with its workflow. */
  runs: Placed[];
  /** Its targets XNAT made a workflow for, run or not. */
  targets: LaunchTarget[];
  /** For a launch from Data Explorer, what it expects, as the server keeps it. */
  expect?: FromHere;
}
type State = [string, Tone, RunPhase];
const STARTING: State = ['Starting', 'indigo', 'live'];
const DID_NOT_START: State = ['Did not start', 'rose', 'final'];
/** Where a launch stands, the one result its progress, its filters and a wait on it read. Each
 target stands as ``effective`` reads it with its run, so one that ended without a run did not
 start; the launch is settled by the one settlement rule for each of its bulk launches whose
 expectations this tab or the server knows, and going while any target or run with no target
 listed is; its states add one starting for each target XNAT took that has no workflow yet and
 for each project still to answer. */
export interface Stand extends Settlement {
  states: State[];
}
export function stand(l: Launch): Stand {
  const last = latestOf(l.runs);
  const ran = new Map(last.flatMap((r) => (r.workflow ? [[r.workflow, r] as const] : [])));
  const targets = l.targets.map((t) => effective(t, ran.get(t.workflow)));
  const listed = new Set(l.targets.map((t) => t.workflow));
  const s = l.launches
    .map((x) => {
      const one = settleLaunch(x, made.get(x) || null, targets, l.expect && countedIn(l.expect, x));
      return made.has(x) || l.expect ? one : { ...one, live: false };
    })
    .reduce(merge, SETTLED);
  const states = [
    ...targets.map((t) => (t.phase === 'final' && !t.made ? DID_NOT_START : RUN(t))),
    ...last.filter((r) => !r.workflow || !listed.has(r.workflow)).map((r) => RUN(r)),
    ...Array<State>(s.missing + (l.expect ? unanswered(l.expect) : 0)).fill(STARTING),
  ];
  return { ...s, live: s.live || states.some(([, , p]) => p === 'live'), states };
}
const STATUS: [string, string, (s: Stand) => boolean][] = [
  ['all', 'All', () => true],
  ['running', 'Running', (s) => s.live],
  ['failed', 'Failed', (s) => s.states.some(([k]) => k === 'Failed' || k === DID_NOT_START[0])],
];

/** Runs and targets grouped by the launch that queued them: a launch from Data Explorer over all
 its projects, else Container Service's launch ID in a project; a workflow without one is a launch
 of its own. Newest first. */
export function launches(
  runs: Placed[],
  targets: LaunchTarget[] = [],
  fromHere: Record<string, FromHere> = {},
): Launch[] {
  const m = new Map<string, Launch>();
  const add = (
    one: { madeIn?: string; launch?: string; project: string; user?: string },
    own: string,
    at: number,
  ) => {
    const key = one.madeIn
      ? `made:${one.madeIn}`
      : one.launch
        ? `${one.project}|${one.launch}`
        : `${one.project}|${own}`;
    const l = m.get(key) || {
      key,
      launches: [],
      projects: [],
      user: one.user || '',
      from: at || Infinity,
      runs: [],
      targets: [],
      ...(one.madeIn && fromHere[one.madeIn] ? { expect: fromHere[one.madeIn] } : {}),
    };
    if (one.launch && !l.launches.includes(one.launch)) l.launches.push(one.launch);
    if (!l.projects.includes(one.project)) l.projects = [...l.projects, one.project].sort();
    l.user ||= one.user || '';
    l.from = Math.min(l.from, at || l.from);
    m.set(key, l);
    return l;
  };
  for (const t of targets) add(t, `wf:${t.workflow}`, ms(t.at)).targets.push(t);
  for (const r of runs)
    add(r, r.workflow ? `wf:${r.workflow}` : `run:${r.id}`, launchedAt(r)).runs.push(r);
  return [...m.values()]
    .map((l) => ({
      ...l,
      from: l.from === Infinity ? 0 : l.from,
      launches: l.expect ? [...new Set([...l.launches, ...launchIdsIn(l.expect)])] : l.launches,
    }))
    .sort((a, b) => b.from - a.from);
}

const TONES: Tone[] = ['emerald', 'rose', 'amber', 'indigo', 'slate'];
/** A launch's progress: a bar of its targets by state, and how far it is in words. */
function Progress({ states }: { states: State[] }) {
  const counts = new Map<string, [number, Tone]>();
  for (const [k, tone, phase] of states)
    counts.set(k, [(counts.get(k)?.[0] || 0) + 1, phase === 'live' ? 'slate' : tone]);
  const parts = [...counts].sort((a, b) => TONES.indexOf(a[1][1]) - TONES.indexOf(b[1][1]));
  const live = states.filter(([, , phase]) => phase === 'live').length;
  const words = live
    ? `${fmt.num(states.length - live)} of ${fmt.num(states.length)}`
    : parts.map(([k, [n]]) => `${fmt.num(n)} ${k.toLowerCase()}`).join(' · ');
  return (
    <span className="launch-progress">
      <span className="seg-bar" aria-hidden="true">
        {parts.map(([k, [n, tone]]) => (
          <i key={k} className={`t-${tone}`} style={{ flexGrow: n }} />
        ))}
      </span>
      <span className="num">{words}</span>
    </span>
  );
}

/** The user's runs, or every run XNAT shows them, in every project, as a table of launches,
 newest first, or only the launches the address names; the launch picked opens beside it with its
 runs, and the run picked with its log. */
export function RunsPage({ ctx }: { ctx: Ctx }) {
  const [mine, setMine] = useState(true);
  const [tick, setTick] = useState(0);
  const [status, setStatus] = useState('all');
  const [where, setWhere] = useState('');
  const [picked, setPicked] = useState<string | null>(null);
  const [run, setRun] = useState<Run['id'] | null>(null);
  const [rerun, setRerun] = useState<Rerun | null>(null);
  const [cancelling, setCancelling] = useState<string | null>(null);
  const named = ctx.route.launches;
  const got = useLoad(() => ctx.api.allRuns(mine), [mine], { refresh: tick, keep: true });
  const runs = useMemo(() => got.data?.runs || [], [got.data]);
  const listed = useMemo(() => got.data?.targets || [], [got.data]);
  const ids = useMemo(
    () =>
      [
        ...new Set([
          ...[...runs].sort(newestFirst).map((r) => r.session),
          ...listed.map((t) => t.session),
        ]),
      ].slice(0, 1000),
    [runs, listed],
  );
  const known = useSessions(ctx.api, ids);
  const label = useCommandNames(ctx, runs);
  const titleOf = (l: Launch) =>
    l.runs[0] ? label(l.runs[0]) : l.targets[0]?.pipeline || 'Command';
  // The launches named, and the other bulk launches the reader can read of the launches from Data
  // Explorer they were made in, are read whole by launch ID, with what each expects, until each
  // settles.
  const [settled, setSettled] = useState('');
  const [siblings, setSiblings] = useState('');
  const asked = [...new Set([...(named || []), ...siblings.split('\n').filter(Boolean)])];
  const unsettled = asked.filter((l) => !settled.split('\n').includes(l));
  const read = useLaunchTargets(
    ctx.api,
    unsettled,
    unsettled.every((l) => madeAt.has(l))
      ? unsettled.map((l) => madeAt.get(l)!).sort()[0]
      : undefined,
  );
  const fromHere = useMemo(
    () => ({ ...got.data?.fromHere, ...read.fromHere }),
    [got.data, read.fromHere],
  );
  const expects = (x: string) => Object.values(fromHere).find((h) => launchIdsIn(h).includes(x));
  const others = [
    ...new Set((named || []).flatMap((x) => launchIdsIn(expects(x) || { projects: {} }))),
  ].join('\n');
  if (others !== siblings) setSiblings(others);
  // A target is as the whole read of its launch has it where the page has one, else as listed.
  const whole = asked.flatMap((l) => read.got.get(l) || []);
  const wholeIds = new Set(whole.map((t) => t.workflow));
  const targets = [...whole, ...listed.filter((t) => !wholeIds.has(t.workflow))];
  const shown = runsWith(runs, targets);
  const all = launches(shown, targets, fromHere);
  const stands = new Map(all.map((l) => [l.key, stand(l)]));
  const groups = all.filter(
    (l) =>
      (STATUS.find(([k]) => k === status) || STATUS[0])[2](stands.get(l.key)!) &&
      (!where || l.projects.includes(where)) &&
      (!named || l.launches.some((x) => named.includes(x))),
  );
  const groupOf = (x: string) => all.find((l) => l.launches.includes(x));
  // A named launch with no workflow once read and nothing it expects has no runs to wait for,
  // until the listing of runs shows one.
  const empty = (named || []).filter(
    (x) => read.got.has(x) && !groupOf(x) && !made.has(x) && !expects(x),
  );
  const standOf = (x: string): Settlement => {
    const g = groupOf(x);
    const h = expects(x);
    if (!read.got.has(x)) return { ...SETTLED, live: true };
    if (g) return stands.get(g.key)!;
    if (empty.includes(x)) return SETTLED;
    return settleLaunch(x, made.get(x) || null, [], h && countedIn(h, x));
  };
  const namedStands = (named || []).map(standOf);
  const done = asked.filter((x) => !standOf(x).live);
  // A named launch that settles has the runs listed again at once, after any listing still out.
  const [relist, setRelist] = useState(false);
  if (named && done.join('\n') !== settled) {
    if (done.some((x) => !settled.split('\n').includes(x))) setRelist(true);
    setSettled(done.join('\n'));
  }
  if (relist && !got.busy) {
    setRelist(false);
    setTick((n) => n + 1);
  }
  const notStarted = [...new Set(namedStands)].flatMap((s) => s.notStarted);
  const going = namedStands.some((s) => s.live);
  const waiting = going && !!named?.some((x) => !groupOf(x));
  const live = going || [...stands.values()].some((s) => s.live);
  // The listing is read again while it still shows a run or target going, until it catches up
  // with what the reads by launch ID say.
  usePoll(
    () => setTick((n) => n + 1),
    pollMs(live || runs.some(isLive) || listed.some((t) => t.phase === 'live')),
    () => got.busy,
  );
  const open =
    groups.find((l) => l.key === picked) || (named || groups.length === 1 ? groups[0] : null);
  const nameOf = (r: { session: string }) => known.map.get(r.session)?.label || r.session;
  const projectName = (id: string) => ctx.projects.find((p) => p.id === id)?.name ?? id;
  const rerunLaunch = async (l: Launch) => {
    const failed = toRerun(l.runs, shown);
    const sessions = [...new Set(failed.map((r) => r.session))]
      .map((id) => known.map.get(id))
      .filter((s): s is Session => !!s);
    if (!sessions.length) return ctx.toast('None of these sessions is visible to you now.');
    const only = failed.some((r) => r.scan)
      ? Object.fromEntries(
          sessions.map((s) => [
            s.id,
            failed.filter((r) => r.session === s.id && r.scan).map((r) => r.scan!),
          ]),
        )
      : undefined;
    setRerun({
      command: await commandOf(ctx, failed[0], label(failed[0])),
      sessions,
      only,
      again: false,
    });
  };
  const rerunOne = async (r: Placed) => {
    const s = known.map.get(r.session);
    if (!s) return ctx.toast('This session is not visible to you now.');
    setRerun({
      command: await commandOf(ctx, r, label(r)),
      sessions: [s],
      only: r.scan ? { [s.id]: [r.scan] } : undefined,
      again: RUN(r)[0] === 'Complete',
    });
  };
  const cancelLaunch = async (l: Launch) => {
    const going = l.runs.filter(isLive);
    if (!confirm(`Cancel ${fmt.plural(going.length, 'run')}?`)) return;
    setCancelling(l.key);
    const done = await cancelRuns(
      ctx,
      going.map((r) => ({ project: r.project, run: r })),
    );
    setCancelling(null);
    ctx.toast(cancelledText(done));
    setTick((n) => n + 1);
  };
  const shownProjects = [...new Set(runs.map((r) => r.project))].sort();
  return (
    <div className="wrap" style={{ gap: '16px' }}>
      <div className="wl-tools">
        <div className="seg" role="tablist" aria-label="Launched by">
          {(
            [
              [true, 'Mine'],
              [false, 'Everyone'],
            ] as const
          ).map(([v, l]) => (
            <button
              key={l}
              role="tab"
              aria-selected={mine === v}
              className={mine === v ? 'on' : ''}
              onClick={() => setMine(v)}
            >
              {l}
            </button>
          ))}
        </div>
        <div className="seg" role="tablist" aria-label="Status">
          {STATUS.map(([k, l]) => (
            <button
              key={k}
              role="tab"
              aria-selected={status === k}
              className={status === k ? 'on' : ''}
              onClick={() => setStatus(k)}
            >
              {l}
            </button>
          ))}
        </div>
        <select
          className="select sm"
          aria-label="Project"
          value={where}
          onChange={(ev) => setWhere(ev.target.value)}
        >
          <option value="">Every project</option>
          {shownProjects.map((p) => (
            <option key={p} value={p}>
              {projectName(p)}
            </option>
          ))}
        </select>
        {named && (
          <button className="chip on" onClick={() => ctx.nav({ view: 'runs' })}>
            {named.length === 1 ? 'This launch' : 'These launches'}
            <Icon name="x" />
          </button>
        )}
        {live && (
          <span className="live" role="status">
            <i aria-hidden="true" />
            Live
          </span>
        )}
      </div>
      {got.data?.failed.length ? (
        <Notice kind="warning">
          {`XNAT did not list the runs in ${got.data.failed.join(', ')}.`}
        </Notice>
      ) : null}
      {got.data?.truncated && <Notice kind="info">Older runs aren't shown.</Notice>}
      {notStarted.length > 0 && (
        <Notice kind="warning">
          {`${fmt.plural(notStarted.length, 'run')} did not start: ${notStarted[0]}`}
        </Notice>
      )}
      {empty.length > 0 && (
        <Notice kind="info">
          {empty.length === 1
            ? 'No runs found for this launch.'
            : `No runs found for ${fmt.num(empty.length)} of these launches.`}
        </Notice>
      )}
      {read.error && (
        <Notice kind="warning">
          {`Couldn't read how the launches stand: ${read.error.message} `}
          <button className="link" onClick={read.retry}>
            Try again
          </button>
        </Notice>
      )}
      {got.error && <Failed error={got.error} />}
      {!got.data && <Loading what="your runs" />}
      {got.data && !groups.length && (
        <div className="panel empty">
          <Icon name="orchestrator" />
          <span>{waiting ? 'Waiting for XNAT to start the runs…' : 'No runs here.'}</span>
        </div>
      )}
      {groups.length > 0 && (
        <div className={`runs-split${open ? ' open' : ''}`}>
          <div className="tbl">
            <table>
              <thead>
                <tr>
                  <th>Command</th>
                  <th>Project</th>
                  <th>Progress</th>
                  <th>By</th>
                  <th>Started</th>
                </tr>
              </thead>
              <tbody>
                {groups.map((l) => (
                  <tr
                    key={l.key}
                    className={`click${open?.key === l.key ? ' sel' : ''}`}
                    onClick={() => {
                      setPicked(l.key);
                      setRun(null);
                    }}
                  >
                    <td>
                      <button
                        className="link row-link"
                        aria-pressed={open?.key === l.key}
                        onClick={(ev) => {
                          ev.stopPropagation();
                          setPicked(l.key);
                          setRun(null);
                        }}
                      >
                        <b>{titleOf(l)}</b>
                      </button>
                    </td>
                    <td>{l.projects.map(projectName).join(', ')}</td>
                    <td>
                      <Progress states={stands.get(l.key)!.states} />
                    </td>
                    <td>{byWho(ctx, l.user)}</td>
                    <td className="num">{shortTime(l.from)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {open && (
            <LaunchPanel
              key={open.key}
              ctx={ctx}
              launch={open}
              label={titleOf(open)}
              rerun={toRerun(open.runs, shown)}
              nameOf={nameOf}
              projectName={projectName}
              run={run}
              setRun={setRun}
              cancelling={cancelling === open.key}
              onCancel={() => cancelLaunch(open)}
              onRerun={() => rerunLaunch(open)}
              onRerunOne={(r) => rerunOne(r as Placed)}
              onChanged={() => setTick((n) => n + 1)}
              busy={known.loading}
            />
          )}
        </div>
      )}
      {rerun && (
        <RunSheet
          ctx={ctx}
          sessions={rerun.sessions}
          command={rerun.command}
          only={rerun.only}
          title={`Run ${rerun.command.label} again`}
          warn={rerun.again ? COMPLETE_AGAIN : undefined}
          onLaunched={(_c, r) => {
            setRerun(null);
            ctx.toast(launchSummary(r));
            remember(r);
            ctx.nav({ view: 'runs', launches: launchesOf(r) });
          }}
          onClose={() => setRerun(null)}
        />
      )}
    </div>
  );
}

/** One launch: who ran what where, cancel its running runs or rerun its failed ones, and its
 runs, the one picked open with its log. */
function LaunchPanel({
  ctx,
  launch: l,
  label,
  rerun,
  nameOf,
  projectName,
  run,
  setRun,
  cancelling,
  onCancel,
  onRerun,
  onRerunOne,
  onChanged,
  busy,
}: {
  ctx: Ctx;
  launch: Launch;
  label: string;
  rerun: Run[];
  nameOf: (r: { session: string }) => string;
  projectName: (id: string) => string;
  run: Run['id'] | null;
  setRun: (id: Run['id'] | null) => void;
  cancelling: boolean;
  onCancel: () => void;
  onRerun: () => void;
  onRerunOne: (r: Run) => void;
  onChanged: () => void;
  busy: boolean;
}) {
  const going = l.runs.filter(isLive).length;
  const sessions = new Set([...l.runs, ...l.targets].map((r) => r.session)).size;
  const ran = new Set(l.runs.map((r) => r.workflow));
  const unrun = l.targets.filter((t) => !ran.has(t.workflow));
  const list = [...l.runs].sort(
    (a, b) =>
      Number(isLive(b)) - Number(isLive(a)) ||
      Number(unfinished(b)) - Number(unfinished(a)) ||
      nameOf(a).localeCompare(nameOf(b)) ||
      (a.scan ?? '').localeCompare(b.scan ?? '', undefined, { numeric: true }),
  );
  const open = list.find((r) => r.id === run) || null;
  const who = byWho(ctx, l.user);
  return (
    <aside className="panel launch-panel" aria-label={`${label} launch`}>
      <div>
        <h3 style={{ margin: 0 }}>{label}</h3>
        <p className="muted" style={{ margin: '4px 0 0', fontSize: '13px' }}>
          {`${l.projects.map(projectName).join(', ')} · ${fmt.plural(sessions, 'session')} · by ${who === 'You' ? 'you' : who} at ${shortTime(l.from)}`}
        </p>
      </div>
      {ctx.me.canLaunch && (going > 0 || rerun.length > 0) && (
        <span className="actions">
          {rerun.length > 0 && (
            <button className="btn sm primary" disabled={busy} onClick={onRerun}>
              {rerunText(
                rerun.length,
                rerun.map((r) => RUN(r)[0]),
              )}
            </button>
          )}
          {going > 0 && (
            <button className="btn sm" disabled={cancelling} onClick={onCancel}>
              {`Cancel ${fmt.num(going)} running`}
            </button>
          )}
        </span>
      )}
      <ul className="launch-runs">
        {list.map((r) => {
          const [k, tone] = RUN(r);
          return (
            <li key={r.id}>
              <button
                className={`launch-run${r.id === run ? ' on' : ''}`}
                aria-pressed={r.id === run}
                onClick={() => setRun(r.id === run ? null : r.id)}
              >
                <span className="run-what">
                  {nameOf(r)}
                  {r.scan && <span className="muted">{` · Scan ${r.scan}`}</span>}
                </span>
                <Pill tone={tone} dot>
                  {k}
                </Pill>
              </button>
            </li>
          );
        })}
        {unrun.map((t) => {
          const [k, tone] = t.phase === 'final' && !t.made ? DID_NOT_START : RUN(t);
          return (
            <li key={`wf-${t.workflow}`}>
              <span className="launch-run">
                <span className="run-what">
                  {nameOf(t)}
                  {t.reason && <span className="muted">{` · ${t.reason}`}</span>}
                </span>
                <Pill tone={tone} dot>
                  {k}
                </Pill>
              </span>
            </li>
          );
        })}
      </ul>
      {open && (
        <RunPanel
          key={open.id}
          ctx={ctx}
          run={open}
          title={
            <>
              <b>{nameOf(open)}</b>
              {open.scan && <span className="muted">{` · Scan ${open.scan}`}</span>}
            </>
          }
          project={open.project}
          onChanged={onChanged}
          onRerun={onRerunOne}
        />
      )}
    </aside>
  );
}

/** In the top bar: opens the runs page. */
export const RunsButton = ({ ctx }: { ctx: Ctx }) => (
  <button className="btn" onClick={() => ctx.nav({ view: 'runs' })} aria-label="Runs" title="Runs">
    <Icon name="orchestrator" />
    <span className="tl">Runs</span>
  </button>
);
