/* XNAT Container Service runs: a session's runs, and the runs page, a table of launches with the
 one picked open beside it. XNAT shows a user the runs they launched and, in projects they own,
 everyone's. */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { Ctx } from './ctx';
import { fmt } from './format';
import { ApiError, errorText } from './http';
import { xnatProject } from './inactive';
import {
  COMPLETE_AGAIN,
  RunPanel,
  RunSheet,
  RunTable,
  byWho,
  cancelRuns,
  shortTime,
  useScanNames,
} from './process';
import { RUN, isLive, latestOf, launchedAt, newestFirst, toRerun, unfinished } from './runmodel';
import type { Api, InputValues, Launched, Run, Session, Tone, WorklistCommand } from './types';
import { Failed, Icon, Loading, Notice, Pill, useLoad, usePoll, useSessions } from './ui';

// How often a page reads runs again: soon while some run, else now and then.
const pollMs = (live: boolean, starting = false) => (starting ? 3000 : live ? 8000 : 60000);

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

/** The bulk launches XNAT ran a launch in, one per project and batch. */
export const launchesOf = (r: Launched) => [...new Set(Object.values(r.launchIds || {}))];

/** What a launch did, in a sentence. */
export const launchSummary = (r: Launched) =>
  `Launched ${fmt.plural(r.launched, 'run')}${r.failed ? `. ${r.failed} did not start: ${r.messages[0] || 'see XNAT'}` : '.'}${r.skipped ? ` ${fmt.plural(r.skipped, 'scan')} left out: this command doesn't take ${r.skipped === 1 ? 'its' : 'their'} type.` : ''}`;

/** A launch from here on one session: its launch ID and how many targets it took, or why XNAT
 took no run for it. */
export interface Pending {
  label: string;
  launchId: string | null;
  targets: number;
  refused: string | null;
}
export const pendingOf = (label: string, session: string, r: Launched): Pending => ({
  label,
  launchId: r.launchIds?.[session] ?? null,
  targets: r.scans?.[session]?.launched.length || 1,
  refused: r.refused?.[session] ?? null,
});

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
  const runs = useMemo(
    () => (got.data || []).filter((r) => r.session === session.id).sort(newestFirst),
    [got.data, session.id],
  );
  const label = useCommandNames(ctx, runs);
  const scanNames = useScanNames(
    ctx,
    session,
    runs.some((r) => r.scan),
  );
  const launchId = pending?.launchId ?? null;
  const ran = !!launchId && runs.some((r) => r.launch === launchId);
  const asking = !!launchId && !!got.data && !ran;
  const gone = useLoad(
    () => (asking && launchId ? ctx.api.unstarted([launchId]) : Promise.resolve([])),
    [asking, launchId],
    { refresh: tick, keep: true },
  );
  const given = gone.data?.find((u) => u.session === session.id && u.launch === launchId);
  const reason =
    pending && !ran
      ? (pending.refused ?? (given && given.count >= pending.targets ? given.reason : null))
      : null;
  const waiting = asking && reason === null;
  const live = waiting || runs.some(isLive);
  usePoll(() => setTick((n) => n + 1), pollMs(live, waiting));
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
      {pending && (waiting || reason !== null) && (
        <Notice kind="info" icon="orchestrator">
          {waiting
            ? `${pending.label}: waiting to start.`
            : `${pending.label}: launched, but it didn't start: ${reason}`}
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
          reason === null && (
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
 once when the app opens, then while any is going or one was just launched. A look the server
 fails or never answers is tried again, each time after twice the wait. Returns what to call after
 a launch. */
export function useRunNotices(api: Api, on: boolean) {
  const [launched, setLaunched] = useState(0);
  useEffect(() => {
    if (!on) return undefined;
    let stopped = false;
    let timer: number | undefined;
    let grace = launched ? NEW_LAUNCH_LOOKS : 0;
    let failed = 0;
    const look = () =>
      api.notifyRuns().then(
        (r) => {
          failed = 0;
          if (stopped || (!r.pending && grace-- <= 0)) return;
          timer = window.setTimeout(look, RUN_NOTICE_MS);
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
  /** XNAT's bulk launch ID, or '' for a run without one. */
  launch: string;
  wrapperId: number;
  project: string;
  user: string;
  from: number;
  runs: Placed[];
}
const STATUS: [string, string, (l: Launch) => boolean][] = [
  ['all', 'All', () => true],
  ['running', 'Running', (l) => l.runs.some(isLive)],
  ['failed', 'Failed', (l) => latestOf(l.runs).some((r) => RUN(r)[0] === 'Failed')],
];

/** Runs grouped by the launch that queued them, as Container Service's launch ID says; a run
 without one is a launch of its own. Newest first. */
export function launches(runs: Placed[]): Launch[] {
  const m = new Map<string, Launch>();
  for (const r of runs) {
    const key = r.launch ? `${r.project}|${r.launch}` : `${r.project}|run:${r.id}`;
    const l = m.get(key) || {
      key,
      launch: r.launch || '',
      wrapperId: r.wrapperId,
      project: r.project,
      user: r.user || '',
      from: launchedAt(r),
      runs: [],
    };
    l.runs.push(r);
    l.from = Math.min(l.from, launchedAt(r) || l.from);
    m.set(key, l);
  }
  return [...m.values()].sort((a, b) => b.from - a.from);
}

const TONES: Tone[] = ['emerald', 'rose', 'amber', 'indigo', 'slate'];
/** A launch's progress: a bar of its latest runs by state, and how far it is in words. */
function Progress({ runs }: { runs: Run[] }) {
  const last = latestOf(runs);
  const counts = new Map<string, [number, Tone]>();
  for (const r of last) {
    const [k, tone] = RUN(r);
    counts.set(k, [(counts.get(k)?.[0] || 0) + 1, isLive(r) ? 'slate' : tone]);
  }
  const parts = [...counts].sort((a, b) => TONES.indexOf(a[1][1]) - TONES.indexOf(b[1][1]));
  const going = last.filter(isLive).length;
  const words = going
    ? `${fmt.num(last.length - going)} of ${fmt.num(last.length)}`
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
  const ids = useMemo(
    () => [...new Set([...runs].sort(newestFirst).map((r) => r.session))].slice(0, 1000),
    [runs],
  );
  const known = useSessions(ctx.api, ids);
  const label = useCommandNames(ctx, runs);
  const all = launches(runs);
  const groups = all.filter(
    (l) =>
      (STATUS.find(([k]) => k === status) || STATUS[0])[2](l) &&
      (!where || l.project === where) &&
      (!named || named.includes(l.launch)),
  );
  // The named launches with no run yet, and those of their sessions XNAT gave up on.
  const missing = got.data ? (named || []).filter((x) => !all.some((l) => l.launch === x)) : [];
  const asked = useLoad(
    () => (missing.length ? ctx.api.unstarted(missing) : Promise.resolve([])),
    [missing.join()],
    { refresh: tick, keep: true },
  );
  const gone = (asked.data || []).filter((u) => missing.includes(u.launch));
  const waiting = missing.some((x) => !gone.some((u) => u.launch === x));
  const live = waiting || runs.some(isLive);
  usePoll(() => setTick((n) => n + 1), pollMs(live, waiting));
  const open =
    groups.find((l) => l.key === picked) || (named || groups.length === 1 ? groups[0] : null);
  const nameOf = (r: Run) => known.map.get(r.session)?.label || r.session;
  const projectName = (id: string) => ctx.projects.find((p) => p.id === id)?.name ?? id;
  const rerunLaunch = async (l: Launch) => {
    const failed = toRerun(l.runs, runs);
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
    ctx.toast(
      `Cancelled ${fmt.plural(done.done, 'run')}.${done.refused ? ` XNAT did not let you cancel ${done.refused}: ${done.reason}` : ''}`,
    );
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
      {gone.length > 0 && (
        <Notice kind="warning">
          {`${fmt.plural(new Set(gone.map((u) => u.session)).size, 'session')} did not start: ${gone[0].reason}`}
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
                        <b>{label(l.runs[0])}</b>
                      </button>
                    </td>
                    <td>{projectName(l.project)}</td>
                    <td>
                      <Progress runs={l.runs} />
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
              label={label(open.runs[0])}
              rerun={toRerun(open.runs, runs)}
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
  nameOf: (r: Run) => string;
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
  const sessions = new Set(l.runs.map((r) => r.session)).size;
  const ended = new Set(rerun.map((r) => RUN(r)[0]));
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
          {`${projectName(l.project)} · ${fmt.plural(sessions, 'session')} · by ${who === 'You' ? 'you' : who} at ${shortTime(l.from)}`}
        </p>
      </div>
      {ctx.me.canLaunch && (going > 0 || rerun.length > 0) && (
        <span className="actions">
          {rerun.length > 0 && (
            <button className="btn sm primary" disabled={busy} onClick={onRerun}>
              {`Rerun ${fmt.num(rerun.length)} ${ended.size > 1 ? 'failed or cancelled' : ended.has('Cancelled') ? 'cancelled' : 'failed'}`}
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
          project={l.project}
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
