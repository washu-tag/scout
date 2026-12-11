/* XNAT Container Service runs outside worklists: a session's runs, running a command on one or
 more sessions, and the runs page. XNAT shows a user the runs they launched and, in projects they
 own, everyone's. */
import { useEffect, useMemo, useState } from 'react';
import type { Ctx } from './ctx';
import { fmt } from './format';
import { INACTIVE, projectRoles, xnatProject } from './inactive';
import {
  COMPLETE_AGAIN,
  CommandPicker,
  LaunchDialog,
  RUN,
  RunList,
  STARTING_MS,
  cancelRuns,
  isLive,
  launchedBy,
  unfinished,
  useScanNames,
  when,
} from './process';
import type { InputValues, Launched, Run, Session, Tone, WorklistCommand } from './types';
import { Failed, Icon, Loading, Modal, Pill, useLoad, useSessions } from './ui';

const errorText = (e: unknown) => (e instanceof Error ? e.message : String(e));
export const ms = (at: number | string | null | undefined) =>
  at == null ? 0 : Date.parse(when(at));
/** When a run was launched, or its last change where XNAT gave no history. */
export const launchedAt = (r: Run) => ms(r.launched ?? r.at);
/** Whether a launch at this time may still have runs to start. */
const recent = (at: number) => Date.now() - at < STARTING_MS;
export const newestFirst = (a: Run, b: Run) =>
  launchedAt(b) - launchedAt(a) || (Number(b.id) || 0) - (Number(a.id) || 0);

/** How runs' commands are named: by their wrappers' labels, else their image. */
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
  return (r: Run) => named.get(r.wrapperId) || r.image || `Command ${r.wrapperId}`;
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

/** What a launch did, in a sentence. */
export const launchSummary = (r: Launched) =>
  `Launched ${fmt.plural(r.launched, 'run')}${r.failed ? `. ${r.failed} did not start: ${r.messages[0] || 'see XNAT'}` : '.'}${r.skipped ? ` ${fmt.plural(r.skipped, 'scan')} left out: XNAT doesn't take ${r.skipped === 1 ? 'its' : 'their'} type for this command.` : ''}`;

/** A launch from here whose runs XNAT has not shown yet. */
export interface Pending {
  wrapperId: number;
  label: string;
  at: number;
}

/** Every run on a session that XNAT shows the user, of any command and launcher, newest first,
 each with its details, log, cancel and rerun. A launch from the session page shows at once, as
 starting, until its run appears. */
export function SessionRuns({
  ctx,
  session,
  pending,
  onLaunched,
}: {
  ctx: Ctx;
  session: Session;
  pending: Pending | null;
  onLaunched: (p: Pending, r: Launched) => void;
}) {
  const project = xnatProject(session);
  const [tick, setTick] = useState(0);
  const [rerun, setRerun] = useState<{ command: WorklistCommand; run: Run } | null>(null);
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
  // Runs XNAT made before the launch; a pending launch shows until a newer one of its command.
  const [before, setBefore] = useState<{ at: number; id: number } | null>(null);
  if (pending && got.data && before?.at !== pending.at)
    setBefore({ at: pending.at, id: Math.max(0, ...runs.map((r) => Number(r.id) || 0)) });
  const waiting =
    !!pending &&
    !!got.data &&
    !runs.some(
      (r) =>
        r.wrapperId === pending.wrapperId &&
        ((before?.at === pending.at && (Number(r.id) || 0) > before.id) ||
          launchedAt(r) >= pending.at - 60_000),
    );
  const starting = waiting && !!pending && recent(pending.at);
  const live = starting || runs.some(isLive);
  const mode = ctx.api.mode;
  useEffect(() => {
    if (!live) return undefined;
    const t = setTimeout(
      () => setTick((n) => n + 1),
      mode === 'sample' ? 1500 : starting ? 3000 : 8000,
    );
    return () => clearTimeout(t);
  }, [live, starting, got.data, mode]);
  const again = async (r: Run) => {
    try {
      setRerun({ command: await commandOf(ctx, r, label(r)), run: r });
    } catch (e) {
      ctx.toast(errorText(e));
    }
  };
  return (
    <div className="panel task-panel" aria-label="Runs on this session">
      <p className="muted" style={{ margin: 0, fontSize: '13.5px' }}>
        XNAT shows you the runs you launched and, in projects you own, everyone's. Output appears
        under Files.
      </p>
      {got.error && <Failed error={got.error} />}
      {!got.data && got.loading && <Loading what="the runs" />}
      {waiting && (
        <div className="note t-indigo">
          <Icon name="orchestrator" />
          {starting
            ? `${pending!.label}: launched ${fmt.rel(new Date(pending!.at).toISOString())}. XNAT starts runs from a queue; it appears here when it starts.`
            : `${pending!.label}: XNAT has no run for the launch yet, so it may have failed before it started. The session's history in the legacy view says why.`}
        </div>
      )}
      {got.data &&
        (runs.length ? (
          <RunList
            ctx={ctx}
            runs={runs}
            what={(r) => (
              <>
                <b>{label(r)}</b>
                {r.scan && (
                  <span>
                    {` · Scan ${r.scan}`}
                    {scanNames.get(r.scan) && (
                      <span className="muted"> {scanNames.get(r.scan)}</span>
                    )}
                  </span>
                )}
                <span className="muted">{` · ${launchedBy(ctx, r)}`}</span>
              </>
            )}
            place={(r) => `the ${label(r)} run${r.scan ? ` on scan ${r.scan}` : ''}`}
            project={() => project}
            canAct={ctx.me.canLaunch}
            onChanged={() => setTick((n) => n + 1)}
            onRerun={again}
          />
        ) : (
          !waiting && (
            <p className="muted" style={{ margin: 0, fontSize: '13.5px' }}>
              No runs on this session that XNAT shows you.
            </p>
          )
        ))}
      {rerun && (
        <LaunchDialog
          ctx={ctx}
          command={rerun.command}
          sessions={[session]}
          only={rerun.run.scan ? { [session.id]: [rerun.run.scan] } : undefined}
          what={`On ${rerun.run.scan ? `scan ${rerun.run.scan} of ` : ''}${session.label}, again.`}
          warn={RUN(rerun.run.status)[0] === 'Complete' ? COMPLETE_AGAIN : undefined}
          canEdit
          onLaunched={(r) => {
            setRerun(null);
            onLaunched(
              {
                wrapperId: rerun.command.wrapperId,
                label: rerun.command.label,
                at: r.at || Date.now(),
              },
              r,
            );
            setTick((n) => n + 1);
          }}
          onClose={() => setRerun(null)}
        />
      )}
    </div>
  );
}

/** Runs a command on sessions outside any worklist: choose the command, then its inputs and,
 for a scan command, its scans. */
export function RunCommand({
  ctx,
  sessions,
  onLaunched,
  onClose,
}: {
  ctx: Ctx;
  sessions: Session[];
  onLaunched: (command: WorklistCommand, r: Launched) => void;
  onClose: () => void;
}) {
  const [command, setCommand] = useState<WorklistCommand | null>(null);
  const [next, setNext] = useState(false);
  const one = sessions.length === 1;
  if (next && command)
    return (
      <LaunchDialog
        ctx={ctx}
        command={command}
        sessions={sessions}
        what={one ? `On ${sessions[0].label}.` : `On ${fmt.plural(sessions.length, 'session')}.`}
        canEdit
        onLaunched={(r) => onLaunched(command, r)}
        onClose={() => setNext(false)}
      />
    );
  return (
    <Modal
      title={
        one
          ? `Run a command on ${sessions[0].label}`
          : `Run a command on ${fmt.plural(sessions.length, 'session')}`
      }
      wide
      onClose={onClose}
      foot={
        <>
          <span className="muted" style={{ fontSize: '13px' }}>
            Next, set the command's inputs.
          </span>
          <span className="actions">
            <button className="btn" onClick={onClose}>
              Cancel
            </button>
            <button className="btn primary" disabled={!command} onClick={() => setNext(true)}>
              Next
            </button>
          </span>
        </>
      }
    >
      <CommandPicker
        ctx={ctx}
        sessions={sessions}
        command={command}
        setCommand={setCommand}
        name="run-cmd"
      />
    </Modal>
  );
}

/* ---------- the runs page ---------- */
// The most projects whose runs the page reads, one listing each.
export const RUNS_PROJECTS = 25;
// Runs of one command by one person made within this of each other count as one launch: XNAT
// makes a launch's runs one after another from a queue.
const LAUNCH_GAP_MS = 3 * 60 * 1000;
// How far a launch's runs may seem to precede it, for the clocks of this browser and XNAT.
const SKEW_MS = 2 * 60 * 1000;
const ORDER = ['owner', 'member', 'collaborator', 'viewer'];
type Placed = Run & { project: string };
interface Launch {
  key: string;
  wrapperId: number;
  user: string;
  from: number;
  runs: Placed[];
}
const STATUS: [string, string, (r: Run) => boolean][] = [
  ['all', 'All', () => true],
  ['running', 'Running', isLive],
  ['failed', 'Failed', (r) => RUN(r.status)[0] === 'Failed'],
  ['cancelled', 'Cancelled', (r) => RUN(r.status)[0] === 'Cancelled'],
  ['complete', 'Complete', (r) => RUN(r.status)[0] === 'Complete'],
];

async function inTurn<T, U>(items: T[], n: number, fn: (x: T) => Promise<U>): Promise<U[]> {
  const out: U[] = [];
  for (let i = 0; i < items.length; i += n)
    out.push(...(await Promise.all(items.slice(i, i + n).map(fn))));
  return out;
}

/** Runs grouped by launch: one command by one person, made close together. */
export function launches(runs: Placed[]): Launch[] {
  const open = new Map<string, Launch>();
  const out: Launch[] = [];
  for (const r of [...runs].sort((a, b) => launchedAt(a) - launchedAt(b))) {
    const key = `${r.user || ''}|${r.wrapperId}`;
    const cur = open.get(key);
    const at = launchedAt(r);
    if (cur && at - launchedAt(cur.runs[cur.runs.length - 1]) <= LAUNCH_GAP_MS) cur.runs.push(r);
    else {
      const l = {
        key: `${key}|${at}`,
        wrapperId: r.wrapperId,
        user: r.user || '',
        from: at,
        runs: [r],
      };
      open.set(key, l);
      out.push(l);
    }
  }
  return out.sort(
    (a, b) => launchedAt(b.runs[b.runs.length - 1]) - launchedAt(a.runs[a.runs.length - 1]),
  );
}

/** The runs XNAT shows the user across their projects, grouped by launch, newest first. */
export function RunsPage({ ctx }: { ctx: Ctx }) {
  const roles = projectRoles(ctx.projects);
  const all = [...roles]
    .filter(([id, role]) => id !== INACTIVE && role !== 'none')
    .sort((a, b) => ORDER.indexOf(a[1]) - ORDER.indexOf(b[1]))
    .map(([id]) => id);
  const projects = all.slice(0, RUNS_PROJECTS);
  const [tick, setTick] = useState(0);
  const [status, setStatus] = useState('all');
  const [open, setOpen] = useState<Set<string>>(() => new Set());
  const [rerun, setRerun] = useState<{
    command: WorklistCommand;
    sessions: Session[];
    only?: Record<string, string[]>;
  } | null>(null);
  const [cancelling, setCancelling] = useState<string | null>(null);
  const command = ctx.route.command;
  const since = ctx.route.since;
  const got = useLoad(
    async () => {
      const lists = await inTurn(projects, 4, (p) =>
        ctx.api.runs(p).then(
          (l) => ({ p, runs: l.map((r): Placed => ({ ...r, project: p })), failed: false }),
          () => ({ p, runs: [] as Placed[], failed: true }),
        ),
      );
      return {
        runs: lists.flatMap((l) => l.runs),
        failed: lists.filter((l) => l.failed).map((l) => l.p),
      };
    },
    [projects.join()],
    { refresh: tick, keep: true },
  );
  const runs = useMemo(() => got.data?.runs || [], [got.data]);
  const ids = useMemo(
    () => [...new Set([...runs].sort(newestFirst).map((r) => r.session))].slice(0, 1000),
    [runs],
  );
  const known = useSessions(ctx.api, ids);
  const label = useCommandNames(ctx, runs);
  const shown = (r: Run) =>
    (STATUS.find(([k]) => k === status) || STATUS[0])[2](r) &&
    (!command || r.wrapperId === command) &&
    (!since || launchedAt(r) >= since - SKEW_MS) &&
    (!since || r.user === ctx.me.username);
  const groups = launches(runs)
    .map((l) => ({ ...l, shown: l.runs.filter(shown) }))
    .filter((l) => l.shown.length);
  const waiting = !!since && got.data && !groups.length && recent(since);
  const live = waiting || runs.some(isLive);
  const mode = ctx.api.mode;
  useEffect(() => {
    if (!live) return undefined;
    const t = setTimeout(() => setTick((n) => n + 1), mode === 'sample' ? 2000 : 10000);
    return () => clearTimeout(t);
  }, [live, got.data, mode]);
  const commands = [...new Map(runs.map((r) => [r.wrapperId, label(r)])).entries()].sort((a, b) =>
    a[1].localeCompare(b[1]),
  );
  const who = (u: string) => (u === ctx.me.username ? 'you' : u);
  const nameOf = (r: Run) => known.map.get(r.session)?.label || r.session;
  const rerunLaunch = async (l: Launch) => {
    const failed = latestOf(l.runs).filter((r) => unfinished(r.status));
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
    setRerun({ command: await commandOf(ctx, failed[0], label(failed[0])), sessions, only });
  };
  const rerunOne = async (r: Placed) => {
    const s = known.map.get(r.session);
    if (!s) return ctx.toast('This session is not visible to you now.');
    setRerun({
      command: await commandOf(ctx, r, label(r)),
      sessions: [s],
      only: r.scan ? { [s.id]: [r.scan] } : undefined,
    });
  };
  const cancelLaunch = async (l: Launch) => {
    const going = l.runs.filter(isLive);
    if (!confirm(`Cancel ${fmt.plural(going.length, 'run')}? XNAT stops each one.`)) return;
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
  return (
    <div className="wrap" style={{ gap: '16px' }}>
      <div className="wl-tools">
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
          aria-label="Command"
          value={command || ''}
          onChange={(ev) =>
            ctx.nav({ view: 'runs', command: Number(ev.target.value) || undefined, since })
          }
        >
          <option value="">Every command</option>
          {commands.map(([id, l]) => (
            <option key={id} value={id}>
              {l}
            </option>
          ))}
        </select>
        <button className="btn sm" onClick={() => setTick((n) => n + 1)}>
          Refresh
        </button>
      </div>
      {since && (
        <div className="note t-indigo" style={{ alignItems: 'center' }}>
          <Icon name="orchestrator" />
          <span style={{ flex: 1 }}>
            {`Runs${command ? ` of ${commands.find(([id]) => id === command)?.[1] || 'this command'}` : ''} you launched since ${new Date(since).toLocaleTimeString(undefined, { hour: 'numeric', minute: '2-digit' })}.`}
            {waiting && ' XNAT starts runs from a queue; they show here as it makes them.'}
          </span>
          <button className="btn sm" onClick={() => ctx.nav({ view: 'runs' })}>
            Show every run
          </button>
        </div>
      )}
      {all.length > projects.length && (
        <p className="muted" style={{ margin: 0, fontSize: '13px' }}>
          {`Runs from ${fmt.plural(projects.length, 'project')} you own or work in are listed; ${fmt.plural(all.length - projects.length, 'more project')} ${all.length - projects.length === 1 ? 'is' : 'are'} left out.`}
        </p>
      )}
      {got.data?.failed.length ? (
        <div className="note t-amber">
          <Icon name="alert" />
          {`XNAT did not list the runs in ${got.data.failed.join(', ')}.`}
        </div>
      ) : null}
      {got.error && <Failed error={got.error} />}
      {!got.data && <Loading what="your runs" />}
      {got.data && !groups.length && !waiting && (
        <div className="panel empty">
          <Icon name="orchestrator" />
          <span>
            No runs here that XNAT shows you. XNAT shows you the runs you launched and, in projects
            you own, everyone's.
          </span>
        </div>
      )}
      {groups.map((l) => {
        const last = latestOf(l.runs);
        const going = l.runs.filter(isLive).length;
        const ended = new Set(
          last.filter((r) => unfinished(r.status)).map((r) => RUN(r.status)[0]),
        );
        const failed = last.filter((r) => unfinished(r.status)).length;
        const sessions = new Set(l.runs.map((r) => r.session)).size;
        const expanded = open.has(l.key) || groups.length === 1 || !!since;
        const counts = new Map<string, [number, Tone]>();
        for (const r of last) {
          const [k, tone] = RUN(r.status);
          counts.set(k, [(counts.get(k)?.[0] || 0) + 1, tone]);
        }
        return (
          <section
            key={l.key}
            className="panel task-panel"
            aria-label={`${label(l.runs[0])} launch`}
          >
            <div className="p-row">
              <button
                className="link run-launch"
                aria-expanded={expanded}
                onClick={() =>
                  setOpen((s) => {
                    const x = new Set(s);
                    if (x.has(l.key)) x.delete(l.key);
                    else x.add(l.key);
                    return x;
                  })
                }
              >
                <Icon name={expanded ? 'down' : 'right'} size={14} />
                <b>{label(l.runs[0])}</b>
                <span className="muted">
                  {` · ${fmt.plural(l.runs.length, 'run')} on ${fmt.plural(sessions, 'session')} · launched ${new Date(l.from).toLocaleString(undefined, { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' })} by ${who(l.user)}`}
                </span>
              </button>
              <span className="actions">
                {[...counts].map(([k, [n, tone]]) => (
                  <Pill key={k} tone={tone} dot>
                    {`${k} ${n}`}
                  </Pill>
                ))}
                {ctx.me.canLaunch && going > 0 && (
                  <button
                    className="btn sm"
                    disabled={cancelling === l.key}
                    onClick={() => cancelLaunch(l)}
                  >
                    {`Cancel ${fmt.num(going)} running`}
                  </button>
                )}
                {ctx.me.canLaunch && failed > 0 && (
                  <button
                    className="btn sm primary"
                    disabled={known.loading}
                    onClick={() => rerunLaunch(l)}
                  >
                    {`Rerun ${fmt.num(failed)} ${ended.size > 1 ? 'failed or cancelled' : ended.has('Cancelled') ? 'cancelled' : 'failed'}`}
                  </button>
                )}
              </span>
            </div>
            {expanded && (
              <RunList
                ctx={ctx}
                runs={[...l.shown].sort(
                  (a, b) =>
                    nameOf(a).localeCompare(nameOf(b)) ||
                    (a.scan ?? '').localeCompare(b.scan ?? '', undefined, { numeric: true }) ||
                    newestFirst(a, b),
                )}
                what={(r) => (
                  <>
                    <b>{nameOf(r)}</b>
                    {r.scan && <span>{` · Scan ${r.scan}`}</span>}
                    <span className="muted">{` · ${launchedBy(ctx, r)}`}</span>
                  </>
                )}
                place={(r) => `the run on ${nameOf(r)}${r.scan ? ` scan ${r.scan}` : ''}`}
                project={(r) => (r as Placed).project}
                canAct={ctx.me.canLaunch}
                onChanged={() => setTick((n) => n + 1)}
                onRerun={(r) => rerunOne(r as Placed)}
              />
            )}
          </section>
        );
      })}
      {rerun && (
        <LaunchDialog
          ctx={ctx}
          command={rerun.command}
          sessions={rerun.sessions}
          only={rerun.only}
          what={`On ${fmt.plural(rerun.sessions.length, 'session')}, again.`}
          canEdit
          onLaunched={(r) => {
            setRerun(null);
            ctx.toast(launchSummary(r));
            setTick((n) => n + 1);
          }}
          onClose={() => setRerun(null)}
        />
      )}
    </div>
  );
}

/** The latest run of each command on each session or scan. */
const latestOf = <T extends Run>(runs: T[]) => {
  const seen = new Set<string>();
  return [...runs].sort(newestFirst).filter((r) => {
    const key = `${r.wrapperId}:${r.session}:${r.scan ?? ''}`;
    if (seen.has(key)) return false;
    seen.add(key);
    return true;
  });
};

/** In the top bar: opens the runs page. */
export const RunsButton = ({ ctx }: { ctx: Ctx }) => (
  <button className="btn" onClick={() => ctx.nav({ view: 'runs' })} aria-label="Runs" title="Runs">
    <Icon name="orchestrator" />
    <span className="tl">Runs</span>
  </button>
);

/** Runs a command on selected sessions, then says what it launched and links to its runs. */
export function RunOnSelection({
  ctx,
  sessions,
  onClose,
}: {
  ctx: Ctx;
  sessions: Session[];
  onClose: () => void;
}) {
  const [done, setDone] = useState<{ command: WorklistCommand; r: Launched } | null>(null);
  if (!done)
    return (
      <RunCommand
        ctx={ctx}
        sessions={sessions}
        onLaunched={(command, r) => setDone({ command, r })}
        onClose={onClose}
      />
    );
  const { command, r } = done;
  return (
    <Modal
      title={`Launched ${command.label}`}
      onClose={onClose}
      foot={
        <>
          <span className="muted" style={{ fontSize: '13px' }}>
            XNAT starts runs from a queue. Their output appears under each session's Files.
          </span>
          <span className="actions">
            <button className="btn" onClick={onClose}>
              Done
            </button>
            <button
              className="btn primary"
              onClick={() => {
                onClose();
                ctx.nav({ view: 'runs', command: command.wrapperId, since: r.at || Date.now() });
              }}
            >
              See the runs
            </button>
          </span>
        </>
      }
    >
      <p style={{ margin: 0 }}>
        {`${launchSummary(r)} ${r.sessions?.length ? `XNAT took runs for ${fmt.plural(r.sessions.length, 'session')}.` : ''}`}
      </p>
    </Modal>
  );
}
