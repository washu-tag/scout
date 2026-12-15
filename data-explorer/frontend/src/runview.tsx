/* Following XNAT Container Service runs: a run's log and details, a table of runs, and cancelling
 them. Every call goes to XNAT as the signed-in user, so XNAT decides what they may see. */
import { useEffect, useRef, useState } from 'react';
import type { ReactNode } from 'react';
import type { Ctx } from './ctx';
import { OutLink, xnatHref } from './links';
import { fmt } from './format';
import { ApiError, errorText } from './http';
import { RUN, isLive, launchedAt, when } from './runmodel';
import type { LogFile, Run, Session } from './types';
import { Failed, Loading, Pill, useLoad } from './ui';

// The most of a log the page keeps while following a run; earlier lines go first.
const LOG_MAX = 1024 * 1024;
interface Shown {
  key: string;
  text: string;
  cut: boolean;
  done: boolean;
  tooLarge: boolean;
  error: Error | null;
}

/** A run's stdout or stderr, followed while the run goes on. Kubernetes keeps both in one log,
 which Container Service gives as stdout. */
export function LogView({ ctx, run }: { ctx: Ctx; run: Run }) {
  const [file, setFile] = useState<LogFile>('stdout');
  const [log, setLog] = useState<Shown | null>(null);
  const key = `${run.id}:${file}`;
  const api = ctx.api;
  const going = useRef(isLive(run));
  useEffect(() => {
    going.current = isLive(run);
  });
  useEffect(() => {
    let live = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let since: string | null = null;
    let text = '';
    let cut = false;
    let failed = 0;
    const poll = async () => {
      try {
        const r = await api.runLog(run.id, file, since);
        if (!live) return;
        text = r.whole ? r.text : text + r.text;
        cut = !r.whole && cut;
        if (text.length > LOG_MAX) {
          text = text.slice(-LOG_MAX);
          cut = true;
        }
        since = r.since;
        failed = 0;
        setLog({ key, text, cut, done: r.done, tooLarge: r.tooLarge, error: null });
        if (!r.done) timer = setTimeout(poll, 4000);
      } catch (e) {
        if (!live) return;
        // A live run's log is read again, each time after longer, unless XNAT refused it.
        const again = going.current && !(e instanceof ApiError && e.status < 500);
        setLog({
          key,
          text,
          cut,
          done: !again,
          tooLarge: false,
          error: e instanceof Error ? e : new Error(String(e)),
        });
        if (again) timer = setTimeout(poll, Math.min(4000 * 2 ** failed++, 60_000));
      }
    };
    poll();
    return () => {
      live = false;
      clearTimeout(timer);
    };
  }, [api, run.id, file, key]);
  const shown = log && log.key === key ? log : null;
  return (
    <div className="run-log">
      <div className="p-row">
        {run.backend === 'kubernetes' ? (
          <span className="label">Log</span>
        ) : (
          <div className="seg" role="tablist" aria-label="Log">
            {(['stdout', 'stderr'] as const).map((f) => (
              <button
                key={f}
                role="tab"
                aria-selected={file === f}
                className={file === f ? 'on' : ''}
                onClick={() => setFile(f)}
              >
                {f}
              </button>
            ))}
          </div>
        )}
        {shown && !shown.done && (
          <span className="muted" style={{ fontSize: '13px' }}>
            Following the run…
          </span>
        )}
      </div>
      {!shown && <Loading what="the log" />}
      {shown?.error && <Failed error={shown.error} />}
      {shown?.tooLarge && (
        <p className="muted" style={{ margin: 0, fontSize: '13.5px' }}>
          {'This log is over 1 MiB, too large to show here. '}
          <OutLink
            ctx={ctx}
            href={xnatHref(
              ctx,
              `/xapi/containers/${encodeURIComponent(String(run.id))}/logs/${file}`,
            )}
            cls="link"
          >
            Open it in XNAT
          </OutLink>
        </p>
      )}
      {shown?.cut && (
        <p className="muted" style={{ margin: 0, fontSize: '13px' }}>
          Showing the last 1 MiB.
        </p>
      )}
      {shown &&
        !shown.error &&
        !shown.tooLarge &&
        (shown.text ? (
          <pre className="text-pv">{shown.text}</pre>
        ) : (
          <p className="muted" style={{ margin: 0, fontSize: '13.5px' }}>
            {shown.done ? 'This log is empty.' : 'Nothing logged yet.'}
          </p>
        ))}
    </div>
  );
}

const clock = (at: number | string | null, seconds = true) =>
  !when(at)
    ? ''
    : new Date(when(at)).toLocaleString(undefined, {
        month: 'short',
        day: 'numeric',
        hour: 'numeric',
        minute: '2-digit',
        ...(seconds ? { second: '2-digit' } : {}),
      });
/** A time as a table shows it: the clock for today, else the day. */
export const shortTime = (at: number) => {
  if (!at) return '';
  const d = new Date(at);
  return d.toDateString() === new Date().toDateString()
    ? d.toLocaleTimeString(undefined, { hour: 'numeric', minute: '2-digit' })
    : d.toLocaleDateString(undefined, { month: 'short', day: 'numeric' });
};
export const COMPLETE_AGAIN = 'Each of these already has a complete run.';
export const STARTING_AGAIN = 'XNAT has not started these yet; this starts another run.';
/** Cancels runs one after another: how many XNAT stopped, how many it refused, and why. */
export async function cancelRuns(ctx: Ctx, list: { project: string; run: Run }[]) {
  let done = 0;
  let refused = 0;
  let reason = '';
  for (const { project, run } of list) {
    try {
      await ctx.api.kill(project, run.id);
      done++;
    } catch (e) {
      refused++;
      reason ||= errorText(e);
    }
  }
  return { done, refused, reason };
}

/** What cancelling runs did, in a sentence. */
export const cancelledText = (got: { done: number; refused: number; reason: string }) =>
  `Cancelled ${fmt.plural(got.done, 'run')}.${got.refused ? ` XNAT did not let you cancel ${got.refused}: ${got.reason}` : ''}`;
/** A button's words for rerunning these runs, or items, by how they ended. */
export const rerunText = (n: number, states: string[]) => {
  const ended = new Set(states.map((s) => s.toLowerCase()));
  return `Rerun ${fmt.num(n)} ${ended.size > 1 ? 'failed or cancelled' : ended.has('cancelled') ? 'cancelled' : 'failed'}`;
};

/** The reader as XNAT names them in its runs. */
export const xnatMe = (ctx: Ctx) => ctx.me.xnatLogin ?? ctx.me.username;
/** Who launched a run: "You" for the reader. */
export const byWho = (
  ctx: Ctx,
  user: string | undefined,
  name: (u: string) => string = (u) => u,
) => (!user ? '' : user === xnatMe(ctx) ? 'You' : name(user));

/** A session's scans by ID, named by type or series description. */
export function useScanNames(ctx: Ctx, session: Session | undefined, on: boolean) {
  const scans = useLoad(
    () => (on && session ? ctx.api.scans(session.id) : Promise.resolve(null)),
    [on, session?.id],
  );
  return new Map((scans.data || []).map((s) => [s.id, s.type || s.desc]));
}

// What a run ran on, as Container Service records it: a session's or a scan's archive path.
const ON = /\/experiments\/([^/]+)(?:\/scans\/([^/]+))?$/;
const inputValue = (value: string) => {
  const m = value.match(ON);
  return m ? (m[2] ? `Scan ${m[2]}` : 'Session') : value;
};

/** What a run ran with and made, and how it went, as XNAT shows it to the reader. */
export function RunDetails({ ctx, run }: { ctx: Ctx; run: Run }) {
  const got = useLoad(() => ctx.api.runDetail(run.id), [run.id, run.status], { keep: true });
  const d = got.data;
  if (got.error) return <Failed error={got.error} />;
  if (!d) return <Loading what="the run" />;
  return (
    <div className="run-detail">
      <dl className="run-facts">
        <div>
          <dt>Image</dt>
          <dd className="mono">{d.image}</dd>
        </div>
        {d.exitCode != null && (
          <div>
            <dt>Exit code</dt>
            <dd className="num">{d.exitCode}</dd>
          </div>
        )}
        <div>
          <dt>Run</dt>
          <dd className="mono">{String(d.id)}</dd>
        </div>
      </dl>
      {d.redacted ? (
        <p className="muted" style={{ margin: 0, fontSize: '13px' }}>
          Details hidden.
        </p>
      ) : (
        <>
          {d.inputs.length > 0 && (
            <dl className="run-facts run-inputs">
              {d.inputs.map((i) => (
                <div key={i.name}>
                  <dt>{i.name}</dt>
                  <dd className={ON.test(i.value) ? undefined : 'mono'}>{inputValue(i.value)}</dd>
                </div>
              ))}
            </dl>
          )}
          {d.outputs.length > 0 && (
            <ul className="run-lines">
              {d.outputs.map((o) => (
                <li key={o.name}>
                  <b>{o.label || o.name}</b>
                  <span className="muted">{` ${o.type}`}</span>
                </li>
              ))}
            </ul>
          )}
          {d.history.length > 0 && (
            <ol className="run-lines">
              {d.history
                .filter((h, n, all) => n === 0 || h.status !== all[n - 1].status)
                .map((h, n) => (
                  <li key={n}>
                    <span className="muted num">{clock(h.at)}</span> <b>{h.status}</b>
                    {h.by && ` by ${h.by === xnatMe(ctx) ? 'you' : h.by}`}
                    {h.message && <span className="muted">{` ${h.message}`}</span>}
                  </li>
                ))}
            </ol>
          )}
        </>
      )}
    </div>
  );
}

/** One run picked from a list: its state, cancel or run again, its log, and on request what it
 ran with and its history. */
export function RunPanel({
  ctx,
  run,
  title,
  project,
  onChanged,
  onRerun,
}: {
  ctx: Ctx;
  run: Run;
  title: ReactNode;
  project: string;
  onChanged: () => void;
  onRerun?: (r: Run) => void;
}) {
  const [busy, setBusy] = useState(false);
  const [label, tone] = RUN(run);
  const cancel = async () => {
    if (!confirm('Cancel this run?')) return;
    setBusy(true);
    const got = await cancelRuns(ctx, [{ project, run }]);
    setBusy(false);
    ctx.toast(got.done ? 'Cancelled.' : got.reason);
    onChanged();
  };
  return (
    <div className="run-panel">
      <div className="p-row">
        <span className="run-what">{title}</span>
        <span className="actions">
          <Pill tone={tone} dot>
            {label}
          </Pill>
          {ctx.me.canLaunch && isLive(run) && (
            <button className="btn sm" disabled={busy} onClick={cancel}>
              Cancel
            </button>
          )}
          {ctx.me.canLaunch && onRerun && !isLive(run) && (
            <button className="btn sm" onClick={() => onRerun(run)}>
              Run again
            </button>
          )}
        </span>
      </div>
      <LogView ctx={ctx} run={run} />
      <details>
        <summary>Inputs and history</summary>
        <RunDetails ctx={ctx} run={run} />
      </details>
    </div>
  );
}

/** Runs as table rows: the columns given, then status, who and when. A row opens its run. */
export function RunTable({
  ctx,
  runs,
  cols,
  picked,
  onPick,
  name,
}: {
  ctx: Ctx;
  runs: Run[];
  cols: [string, (r: Run) => ReactNode][];
  picked: Run['id'] | null;
  onPick: (r: Run) => void;
  name?: (u: string) => string;
}) {
  return (
    <div className="tbl">
      <table>
        <thead>
          <tr>
            {cols.map(([h]) => (
              <th key={h}>{h}</th>
            ))}
            <th>Status</th>
            <th>By</th>
            <th>Started</th>
          </tr>
        </thead>
        <tbody>
          {runs.map((r) => {
            const [label, tone] = RUN(r);
            return (
              <tr
                key={r.id}
                className={`click${picked === r.id ? ' sel' : ''}`}
                onClick={() => onPick(r)}
              >
                {cols.map(([h, cell], n) => (
                  <td key={h}>
                    {n === 0 ? (
                      <button
                        className="link row-link"
                        aria-pressed={picked === r.id}
                        onClick={(ev) => {
                          ev.stopPropagation();
                          onPick(r);
                        }}
                      >
                        {cell(r)}
                      </button>
                    ) : (
                      cell(r)
                    )}
                  </td>
                ))}
                <td>
                  <Pill tone={tone} dot>
                    {label}
                  </Pill>
                </td>
                <td>{byWho(ctx, r.user, name)}</td>
                <td className="num">{shortTime(launchedAt(r))}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}
