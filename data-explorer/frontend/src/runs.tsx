/* XNAT Container Service runs outside worklists: a session's runs, running a command on one or
 more sessions, and the runs page. XNAT shows a user the runs they launched and, in projects they
 own, everyone's. */
import { useEffect, useMemo, useState } from 'react';
import type { Ctx } from './ctx';
import { fmt } from './format';
import { xnatProject } from './inactive';
import {
  COMPLETE_AGAIN,
  CommandPicker,
  LaunchDialog,
  RUN,
  RunList,
  STARTING_MS,
  isLive,
  launchedBy,
  useScanNames,
  when,
} from './process';
import type { InputValues, Launched, Run, Session, WorklistCommand } from './types';
import { Failed, Icon, Loading, Modal, useLoad } from './ui';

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
export async function commandOf(ctx: Ctx, r: Run, label: string): Promise<WorklistCommand> {
  let inputs: InputValues = {};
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
  `Launched ${fmt.plural(r.launched, 'run')}${r.failed ? `. ${r.failed} did not start: ${r.messages[0] || 'see XNAT'}` : '.'}`;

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
