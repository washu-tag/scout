/* XNAT Container Service: choosing and launching a command, following runs with their logs and
 details, and a project's defaults for its commands. Every call goes to XNAT as the signed-in user,
 so XNAT decides what they may see and run. */
import { useEffect, useMemo, useRef, useState } from 'react';
import type { ReactNode, RefObject } from 'react';
import { createPortal } from 'react-dom';
import type { Ctx } from './ctx';
import { OutLink, xnatHref } from './explorer';
import { fmt } from './format';
import { errorText } from './http';
import { projectRoles, xnatProject } from './inactive';
import type {
  Api,
  Command,
  CommandInput,
  CommandLevel,
  InputValues,
  Launched,
  LogFile,
  Project,
  Run,
  Scan,
  Session,
  Target,
  Tone,
  WorklistCommand,
  WorklistPatch,
} from './types';
import { Failed, Icon, Loading, Notice, Modal, Pill, useEscape, useLoad } from './ui';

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
/** Each status's count among the latest runs, as words: "Complete 2 · Running 1". */
export const tallyOf = (runs: Run[]) => {
  const m = new Map<string, number>();
  for (const r of runs) m.set(RUN(r.status)[0], (m.get(RUN(r.status)[0]) || 0) + 1);
  return [...m].map(([l, n]) => `${l} ${n}`).join(' · ');
};

// Container Service refuses a value holding any of these.
const ILLEGAL = [';', '&&', '||', '`', '('];
const settable = (i: CommandInput) => i.type !== 'password' && i.type !== 'other';
// Scan IDs Data Explorer sends to Container Service; XNAT allows others, such as ones with spaces.
const SCAN_ID = /^[A-Za-z0-9_-][A-Za-z0-9_.-]{0,127}$/;
const LAUNCH_MAX = 200;
// The scan types one launch asks XNAT about; scans of any others are skipped.
const TYPES_PER_LAUNCH = 40;

/** Whether XNAT lists a command for a scan's type in a project, which it does for the command's
 own types and their children. Asked once per type; a type XNAT doesn't know takes no command. A
 scan whose type XNAT didn't give is kept. */
export function typeCheck(api: Api, wrapperId: number) {
  const asked = new Map<string, Promise<boolean>>();
  return (project: string, scan: Scan): Promise<boolean> => {
    if (!scan.xsiType) return Promise.resolve(true);
    const key = `${project}|${scan.xsiType}`;
    if (!asked.has(key)) {
      if (asked.size >= TYPES_PER_LAUNCH) return Promise.resolve(false);
      asked.set(
        key,
        api.commands(project, scan.xsiType).then(
          (l) => l.some((c) => c.wrapperId === wrapperId),
          () => false,
        ),
      );
    }
    return asked.get(key)!;
  };
}

/** The scans a filter picks: every scan when it is empty, else those whose type or series
 description holds one of its comma-separated words. */
export const picks = (filter: string, scan: Scan) => {
  const words = filter
    .split(',')
    .map((w) => w.trim().toLowerCase())
    .filter(Boolean);
  const names = `${scan.type} ${scan.desc}`.toLowerCase();
  return !words.length || words.some((w) => names.includes(w));
};

/** Why these values can't be launched, in words; none when they can. */
export function blockers(inputs: CommandInput[], value: (i: CommandInput) => string): string[] {
  const out: string[] = [];
  for (const i of inputs) {
    const v = value(i);
    if (i.type === 'other') {
      if (i.required && !i.hasDefault)
        out.push(`Data Explorer can't set ${i.label}. Launch this command from XNAT.`);
    } else if (i.required && !v && !(i.type === 'password' && i.hasDefault))
      out.push(`${i.label} needs a value.`);
    else if (ILLEGAL.some((s) => v.includes(s))) out.push(`${i.label} can't hold ; && || \` or (.`);
  }
  return out;
}

function InputField({
  input,
  value,
  disabled,
  onChange,
}: {
  input: CommandInput;
  value: string;
  disabled: boolean;
  onChange: (value: string) => void;
}) {
  const id = `inp-${input.name}`;
  const label = (
    <>
      <b>{input.label}</b>
      {input.required && <span className="muted"> · Required</span>}
    </>
  );
  const about = input.description && <span className="inp-about">{input.description}</span>;
  if (input.type === 'boolean')
    return (
      <div className="inp">
        <label className="inp-bool" htmlFor={id}>
          <input
            id={id}
            type="checkbox"
            className="check"
            checked={value === 'true'}
            disabled={disabled}
            onChange={(ev) => onChange(ev.target.checked ? 'true' : 'false')}
          />
          <span>{label}</span>
        </label>
        {about}
      </div>
    );
  if (input.type === 'select-many') {
    let picked: string[] = [];
    try {
      const v: unknown = JSON.parse(value || '[]');
      if (Array.isArray(v)) picked = v.map(String);
    } catch {
      picked = value ? [value] : [];
    }
    return (
      <fieldset className="inp">
        <legend>{label}</legend>
        {input.options.map((o) => (
          <label key={o} className="inp-bool">
            <input
              type="checkbox"
              className="check"
              checked={picked.includes(o)}
              disabled={disabled}
              onChange={(ev) =>
                onChange(
                  JSON.stringify(
                    ev.target.checked ? [...picked, o] : picked.filter((x) => x !== o),
                  ),
                )
              }
            />
            <span>{o}</span>
          </label>
        ))}
        {about}
      </fieldset>
    );
  }
  return (
    <div className="inp">
      <label htmlFor={id}>{label}</label>
      {input.type === 'select-one' ? (
        <select
          id={id}
          className="select"
          value={value}
          disabled={disabled}
          onChange={(ev) => onChange(ev.target.value)}
        >
          {(!input.required || !value) && <option value="">—</option>}
          {[...new Set([...input.options, ...(value ? [value] : [])])].map((o) => (
            <option key={o} value={o}>
              {o}
            </option>
          ))}
        </select>
      ) : input.type === 'other' ? (
        <span className="muted" style={{ fontSize: '13px' }}>
          Data Explorer can't set this input.
        </span>
      ) : (
        <div className="field">
          <input
            id={id}
            type={input.type === 'password' ? 'password' : 'text'}
            autoComplete="off"
            value={value}
            disabled={disabled}
            placeholder={input.type === 'password' && input.hasDefault ? 'As set in XNAT' : ''}
            onChange={(ev) => onChange(ev.target.value)}
          />
        </div>
      )}
      {about}
    </div>
  );
}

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
  useEffect(() => {
    let live = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let since: string | null = null;
    let text = '';
    let cut = false;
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
        setLog({ key, text, cut, done: r.done, tooLarge: r.tooLarge, error: null });
        if (!r.done) timer = setTimeout(poll, api.mode === 'sample' ? 1000 : 4000);
      } catch (e) {
        if (live)
          setLog({
            key,
            text,
            cut,
            done: true,
            tooLarge: false,
            error: e instanceof Error ? e : new Error(String(e)),
          });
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
export const ms = (at: number | string | null | undefined) => Date.parse(when(at)) || 0;
/** When a run was launched, or its last change where XNAT gave no history. */
export const launchedAt = (r: Run) => ms(r.launched ?? r.at);

// How long a launch waits for its run to show in XNAT, which starts runs from a queue. A run that
// fails before it starts leaves none behind.
export const STARTING_MS = 5 * 60 * 1000;
export const COMPLETE_AGAIN = 'Each of these already has a complete run.';
export const isLive = (r: Run) => RUN(r.status)[2] === 'live';
/** Runs by scan, then newest first. */
export const byScan = (runs: Run[]) =>
  [...runs].sort(
    (a, b) =>
      (a.scan ?? '').localeCompare(b.scan ?? '', undefined, { numeric: true }) ||
      (Number(b.id) || 0) - (Number(a.id) || 0),
  );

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
  const [label, tone] = RUN(run.status);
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
            const [label, tone] = RUN(r.status);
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

/* ---------- choosing a command ---------- */
/** A command XNAT offers for the sessions in hand: where, on what, and a session to read its
 inputs from. */
export type Offered = Command & {
  level: CommandLevel;
  projects: string[];
  /** The session or scan types XNAT listed it for. */
  types: string[];
  /** A session it runs on, to read its inputs from. */
  sample: string;
};
const offeredKey = (c: { wrapperId: number; level?: CommandLevel }) =>
  `${c.level || 'session'}:${c.wrapperId}`;
export const asCommand = (c: Offered | null | undefined): WorklistCommand | null =>
  c
    ? {
        wrapperId: c.wrapperId,
        name: c.name,
        label: c.label,
        description: c.description,
        image: c.image,
        root: c.root,
        ...(c.level === 'scan' ? { level: c.level } : {}),
      }
    : null;
export const sameCommand = (a: WorklistCommand | null, b: WorklistCommand | null) =>
  !!a && !!b && a.wrapperId === b.wrapperId && (a.level || 'session') === (b.level || 'session');
// The scan type that goes with a session type, as xnat:mrScanData with xnat:mrSessionData. XNAT
// lists a command made for scans only when asked about a scan type.
const scanType = (xsiType: string) =>
  /SessionData$/.test(xsiType) ? xsiType.replace(/SessionData$/, 'ScanData') : '';
// Sessions whose scans are read for their types, and the most types asked about per project.
export const SAMPLED = 20;
const TYPES_PER_PROJECT = 10;
/** A session or scan type in words: "CT" for xnat:ctScanData. */
export const typeName = (xsiType: string) => {
  const n = xsiType.replace(/^[a-z]+:/, '').replace(/(Scan|Session)Data$/, '');
  return n.length <= 3 ? n.toUpperCase() : n[0].toUpperCase() + n.slice(1);
};

/** The scan types to ask XNAT about, by project: those of the scans in a few sessions of each
 project and session type, else the type that goes with the session type. */
async function scanTypes(api: Api, sessions: Session[], pairs: [string, string][]) {
  const per = Math.max(1, Math.floor(SAMPLED / Math.max(1, pairs.length)));
  const out = new Map<string, Set<string>>();
  await Promise.all(
    pairs.map(async ([p, x]) => {
      const some = sessions.filter((s) => xnatProject(s) === p && s.xsiType === x).slice(0, per);
      const read = await Promise.all(some.map((s) => api.scans(s.id).catch(() => [] as Scan[])));
      const found = read
        .flat()
        .map((sc) => sc.xsiType || '')
        .filter(Boolean);
      const set = out.get(p) || new Set<string>();
      for (const t of found.length ? found : [scanType(x)].filter(Boolean)) set.add(t);
      out.set(p, set);
    }),
  );
  return new Map([...out].map(([p, s]) => [p, [...s].sort().slice(0, TYPES_PER_PROJECT)]));
}

/** The commands XNAT lets the user run on these sessions or their scans, asked for each project
 and session type among the first of them, by name. */
export function useCommands(ctx: Ctx, sessions: Session[], on = true) {
  const pairs = [
    ...new Map(
      sessions.map((s) => [
        `${xnatProject(s)}|${s.xsiType}`,
        [xnatProject(s), s.xsiType] as [string, string],
      ]),
    ).values(),
  ]
    .filter(([, x]) => x)
    .slice(0, 8);
  return useLoad<Offered[]>(
    async () => {
      if (!on || !pairs.length) return [];
      const types = await scanTypes(ctx.api, sessions, pairs);
      const asks: [string, CommandLevel, string][] = [
        ...pairs.map(([p, x]): [string, CommandLevel, string] => [p, 'session', x]),
        ...[...types].flatMap(([p, ts]) =>
          ts.map((t): [string, CommandLevel, string] => [p, 'scan', t]),
        ),
      ];
      const lists = await Promise.all(
        asks.map(([p, level, t]) => {
          const got = ctx.api
            .commands(p, t)
            .then((l) =>
              l.map((c) => ({ c, p, level, t, sample: firstIn(sessions, p, level, t) })),
            );
          return level === 'scan' ? got.catch(() => []) : got;
        }),
      );
      const m = new Map<string, Offered>();
      for (const { c, p, level, t, sample } of lists.flat()) {
        if (!c.root || !sample) continue;
        const key = offeredKey({ wrapperId: c.wrapperId, level });
        const cur = m.get(key) || { ...c, level, projects: [], types: [], sample };
        if (!cur.projects.includes(p)) cur.projects.push(p);
        if (!cur.types.includes(t)) cur.types.push(t);
        m.set(key, cur);
      }
      return [...m.values()].sort((a, b) => a.label.localeCompare(b.label));
    },
    [
      on,
      pairs.map((x) => x.join('|')).join(),
      sessions
        .slice(0, SAMPLED)
        .map((s) => s.id)
        .join(),
    ],
    { keep: true },
  );
}
// A session in a project that a command listed for this type runs on.
const firstIn = (sessions: Session[], project: string, level: CommandLevel, type: string) =>
  sessions.find((s) => xnatProject(s) === project && (level === 'scan' || s.xsiType === type))
    ?.id || '';

/** When each command was last launched in a project, among the runs XNAT shows the reader. */
export function useRecent(ctx: Ctx, project: string | null, on = true) {
  const got = useLoad(
    () => (on && project ? ctx.api.runs(project) : Promise.resolve([] as Run[])),
    [on, project],
    { keep: true },
  );
  return useMemo(() => {
    const m = new Map<number, number>();
    for (const r of got.data || []) {
      const at = launchedAt(r);
      if ((m.get(r.wrapperId) || 0) < at) m.set(r.wrapperId, at);
    }
    return m;
  }, [got.data]);
}

/** "For CT", from the sessions' modalities. */
const forLabel = (sessions: Session[]) => {
  const mods = [...new Set(sessions.map((s) => s.modality).filter(Boolean))].slice(0, 3);
  return mods.length ? `For ${mods.join(', ')}` : 'Commands';
};
const projectName = (ctx: Ctx, id: string) => ctx.projects.find((p) => p.id === id)?.name ?? id;

/** Commands to choose from, recent ones in the project first, with a search over all of them. */
function CommandChoice({
  commands,
  recent,
  where,
  heading,
  chosen,
  onChoose,
  name,
}: {
  commands: Offered[];
  recent: Map<number, number>;
  where: string;
  heading: string;
  chosen: WorklistCommand | null;
  onChoose: (c: Offered) => void;
  name: string;
}) {
  const [q, setQ] = useState('');
  const words = q.trim().toLowerCase();
  const recents = commands
    .filter((c) => recent.has(c.wrapperId))
    .sort((a, b) => recent.get(b.wrapperId)! - recent.get(a.wrapperId)!)
    .slice(0, 3);
  const rest = commands.filter((c) => !recents.includes(c));
  const found = commands.filter((c) =>
    `${c.label} ${c.name} ${c.description} ${c.image}`.toLowerCase().includes(words),
  );
  const row = (c: Offered) => {
    const on = sameCommand(asCommand(c), chosen);
    const at = recent.get(c.wrapperId);
    return (
      <label key={offeredKey(c)} className={`radio-card cmd-card${on ? ' on' : ''}`}>
        <input type="radio" name={name} checked={on} onChange={() => onChoose(c)} />
        <span>
          <b>{c.label}</b>
          {c.description && <span>{c.description}</span>}
        </span>
        <span className="cmd-meta">
          {at ? shortTime(at) : c.level === 'scan' ? 'Each scan' : ''}
        </span>
      </label>
    );
  };
  const section = (title: string, list: Offered[]) =>
    list.length > 0 && (
      <div className="cmd-group">
        <span className="label">{title}</span>
        {list.map(row)}
      </div>
    );
  return (
    <div className="cmd-choice">
      <div className="field">
        <Icon name="search" />
        <input
          aria-label="Search commands"
          placeholder={`Search ${fmt.plural(commands.length, 'command')}`}
          value={q}
          onChange={(ev) => setQ(ev.target.value)}
        />
      </div>
      {words ? (
        found.length ? (
          section(`${fmt.num(found.length)} found`, found)
        ) : (
          <p className="muted" style={{ margin: 0 }}>
            No command matches.
          </p>
        )
      ) : (
        <>
          {section(`Recent in ${where}`, recents)}
          {section(heading, rest)}
        </>
      )}
    </div>
  );
}

/** Choosing a command for sessions: XNAT's commands for them, recent ones first. Chooses the
 first when none is chosen. */
export function PickCommand({
  ctx,
  sessions,
  command,
  setCommand,
  name = 'cmd',
}: {
  ctx: Ctx;
  sessions: Session[];
  command: WorklistCommand | null;
  setCommand: (command: WorklistCommand | null) => void;
  name?: string;
}) {
  const offered = useCommands(ctx, sessions);
  const project = sessions[0] ? xnatProject(sessions[0]) : null;
  const recent = useRecent(ctx, project);
  const list = offered.data;
  useEffect(() => {
    if (!list?.length || list.some((c) => sameCommand(asCommand(c), command))) return;
    const latest = [...list].sort(
      (a, b) => (recent.get(b.wrapperId) || 0) - (recent.get(a.wrapperId) || 0),
    )[0];
    setCommand(asCommand(latest));
  }, [list, command, recent, setCommand]);
  if (offered.error) return <Failed error={offered.error} />;
  if (!list) return <Loading what="commands" />;
  if (!list.length)
    return (
      <Notice kind="warning" compact>
        No commands for these sessions.
      </Notice>
    );
  return (
    <CommandChoice
      commands={list}
      recent={recent}
      where={project ? projectName(ctx, project) : ''}
      heading={forLabel(sessions)}
      chosen={command}
      onChoose={(c) => setCommand(asCommand(c))}
      name={name}
    />
  );
}

/** The sessions a reader may run commands on: not those in projects where they collaborate. */
export const runnable = (ctx: Ctx, sessions: Session[]) => {
  const roles = projectRoles(ctx.projects);
  return sessions.filter((s) => roles.get(xnatProject(s)) !== 'collaborator');
};
export const COLLABORATOR = "Collaborators can't run commands.";

/** Runs a command on sessions, or on the scans it picks in each: one sheet to choose the command,
 unless it is given, check its inputs and run. Values that differ from the defaults go with every
 run; with ``onSave`` they, and the choice of scans, are kept for the next launch. A password is
 sent once and never kept. More than LAUNCH_MAX runs go to XNAT in turn. */
export function RunSheet({
  ctx,
  sessions: all,
  command: fixed,
  initial,
  only,
  title,
  warn,
  canEdit = true,
  onSave,
  onLaunched,
  onClose,
}: {
  ctx: Ctx;
  sessions: Session[];
  /** The command to run, as a worklist's; otherwise the reader chooses. */
  command?: WorklistCommand | null;
  initial?: WorklistCommand | null;
  /** For a scan command: exactly these scans of a session, whatever the choice of scans. */
  only?: Record<string, string[]>;
  title?: string;
  warn?: string;
  /** May change the inputs and scans; otherwise only a password can be typed. */
  canEdit?: boolean;
  onSave?: (patch: Pick<WorklistPatch, 'inputs' | 'scans'>) => Promise<unknown>;
  onLaunched: (command: WorklistCommand, r: Launched) => void;
  onClose: () => void;
}) {
  const sessions = useMemo(() => runnable(ctx, all), [ctx, all]);
  const skipped = all.length - sessions.length;
  const [chosen, setChosen] = useState<WorklistCommand | null>(initial ?? null);
  const command = fixed ?? chosen;
  const onScans = command?.level === 'scan';
  const first = sessions.slice(0, 10);
  const fits = useMemo(
    () => typeCheck(ctx.api, command?.wrapperId ?? 0),
    [ctx.api, command?.wrapperId],
  );
  const picked = useLoad(async () => {
    if (!command) return null;
    if (!onScans)
      return first.length
        ? { session: first[0], scans: [] as Scan[], fit: new Set<string>() }
        : null;
    for (const s of first) {
      const scans = (await ctx.api.scans(s.id)).filter((x) => SCAN_ID.test(x.id));
      const ok = await Promise.all(scans.map((x) => fits(xnatProject(s), x)));
      const fit = new Set(scans.filter((_, n) => ok[n]).map((x) => x.id));
      if (fit.size) return { session: s, scans, fit };
    }
    return null;
  }, [onScans, command?.wrapperId, first.map((s) => s.id).join()]);
  const sample = picked.data?.session;
  const sampleScan = onScans
    ? picked.data?.scans.find((x) => picked.data!.fit.has(x.id))?.id
    : undefined;
  const project = sample ? xnatProject(sample) : '';
  const got = useLoad(
    () =>
      sample && command
        ? ctx.api.commandInputs(project, command.wrapperId, command.root, sample.id, sampleScan)
        : Promise.resolve(null),
    [project, command?.wrapperId, command?.root, sample?.id, sampleScan],
  );
  const key = command ? offeredKey(command) : '';
  const [forKey, setForKey] = useState(key);
  const [values, setValues] = useState<InputValues>(() => ({ ...command?.inputs }));
  const [secrets, setSecrets] = useState<InputValues>({});
  const [filter, setFilter] = useState(command?.scans || '');
  const [open, setOpen] = useState(false);
  if (forKey !== key) {
    setForKey(key);
    setValues({ ...command?.inputs });
    setSecrets({});
    setFilter(command?.scans || '');
    setOpen(false);
  }
  const [busy, setBusy] = useState(false);
  const [progress, setProgress] = useState('');
  const inputs = got.data || [];
  const shown = (i: CommandInput) =>
    i.type === 'password' ? (secrets[i.name] ?? '') : (values[i.name] ?? i.default);
  const problems = got.data ? blockers(inputs, shown) : [];
  const runsOn = (s: Session, scan: Scan) =>
    only?.[s.id] ? only[s.id].includes(scan.id) : picks(filter, scan);
  const matching =
    sample && picked.data
      ? picked.data.scans.filter((x) => runsOn(sample, x) && picked.data!.fit.has(x.id))
      : [];
  const targets = async (): Promise<{ list: Target[]; skipped: number }> => {
    if (!onScans) return { list: sessions.map((s) => ({ session: s.id })), skipped: 0 };
    const out: Target[] = [];
    let left = 0;
    for (let i = 0; i < sessions.length; i += 6) {
      if (sessions.length > 6)
        setProgress(`Finding scans in ${fmt.num(i)} of ${fmt.num(sessions.length)} sessions…`);
      const found = await Promise.all(
        sessions.slice(i, i + 6).map(async (s) => {
          const scans = (await ctx.api.scans(s.id)).filter(
            (x) => SCAN_ID.test(x.id) && runsOn(s, x),
          );
          const ok = await Promise.all(scans.map((x) => fits(xnatProject(s), x)));
          left += ok.filter((x) => !x).length;
          return scans.filter((_, n) => ok[n]).map((x) => ({ session: s.id, scan: x.id }));
        }),
      );
      out.push(...found.flat());
    }
    return { list: out, skipped: left };
  };
  const launch = async () => {
    if (!command) return;
    const overrides: InputValues = {};
    for (const i of inputs.filter(settable))
      if (values[i.name] !== undefined && values[i.name] !== i.default)
        overrides[i.name] = values[i.name];
    const typed = Object.fromEntries(Object.entries(secrets).filter(([, v]) => v));
    const kept = command.inputs || {};
    const patch: Pick<WorklistPatch, 'inputs' | 'scans'> = {};
    if (
      Object.keys(overrides).length !== Object.keys(kept).length ||
      Object.entries(overrides).some(([k, v]) => kept[k] !== v)
    )
      patch.inputs = overrides;
    if (onScans && !only && filter.trim() !== (command.scans || '')) patch.scans = filter.trim();
    setBusy(true);
    const total: Launched = { launched: 0, failed: 0, messages: [], sessions: [], at: Date.now() };
    let list: Target[] = [];
    try {
      if (canEdit && onSave && Object.keys(patch).length && !(await onSave(patch))) {
        setBusy(false);
        return;
      }
      const chosenTargets = await targets();
      list = chosenTargets.list;
      total.skipped = chosenTargets.skipped;
      if (!list.length) {
        ctx.toast('No scan in these sessions matches.');
        setBusy(false);
        setProgress('');
        return;
      }
      for (let i = 0; i < list.length; i += LAUNCH_MAX) {
        if (list.length > LAUNCH_MAX)
          setProgress(`Launched ${fmt.num(i)} of ${fmt.num(list.length)}…`);
        const r = await ctx.api.launch(
          command.wrapperId,
          command.root,
          list.slice(i, i + LAUNCH_MAX),
          { ...overrides, ...typed },
        );
        total.launched += r.launched;
        total.failed += r.failed;
        total.messages.push(...r.messages);
        total.sessions!.push(...(r.sessions || []));
      }
      if (total.launched) ctx.watchRuns();
      onLaunched(command, total);
    } catch (e) {
      if (total.launched) ctx.watchRuns();
      if (total.launched)
        onLaunched(command, {
          launched: total.launched,
          failed: list.length - total.launched,
          messages: [errorText(e), ...total.messages],
          sessions: total.sessions,
          at: total.at,
        });
      else {
        ctx.toast(errorText(e));
        setBusy(false);
        setProgress('');
      }
    }
  };
  const field = (i: CommandInput) => (
    <InputField
      key={i.name}
      input={i}
      value={shown(i)}
      disabled={busy || (!canEdit && i.type !== 'password')}
      onChange={(v) =>
        i.type === 'password'
          ? setSecrets((s) => ({ ...s, [i.name]: v }))
          : setValues((s) => ({ ...s, [i.name]: v }))
      }
    />
  );
  const set = inputs.filter((i) => i.hasDefault).length;
  const changed = inputs.filter(
    (i) => settable(i) && values[i.name] !== undefined && values[i.name] !== i.default,
  ).length;
  const showFields = open || problems.length > 0;
  const n = sessions.length;
  return (
    <Modal
      title={title || `Run on ${fmt.plural(n, 'session')}`}
      wide
      onClose={onClose}
      foot={
        <>
          <span className="muted" style={{ fontSize: '13px' }}>
            {progress ||
              (skipped ? `${fmt.plural(skipped, 'session')} skipped: you collaborate there` : '')}
          </span>
          <span className="actions">
            <button className="btn" onClick={onClose}>
              Cancel
            </button>
            <button
              className="btn primary"
              disabled={busy || !n || !command || !got.data || problems.length > 0}
              onClick={launch}
            >
              {busy ? 'Launching…' : `Run on ${fmt.plural(n, 'session')}`}
            </button>
          </span>
        </>
      }
    >
      {n === 1 && <p className="sheet-on">{sessions[0].label}</p>}
      {!n && (
        <Notice kind="info" icon="lock" compact>
          {COLLABORATOR}
        </Notice>
      )}
      {warn && (
        <Notice kind="warning" compact>
          {warn}
        </Notice>
      )}
      {fixed ? (
        <div className="cmd-fixed">
          <b>{fixed.label}</b>
          {fixed.description && <span className="muted">{fixed.description}</span>}
        </div>
      ) : (
        n > 0 && (
          <PickCommand
            ctx={ctx}
            sessions={sessions}
            command={chosen}
            setCommand={setChosen}
            name="run-cmd"
          />
        )
      )}
      {command && n > 0 && (
        <div className="sheet-inputs">
          {onScans && !only && (
            <div className="inp">
              <label htmlFor="run-scans">Scans</label>
              <div className="field">
                <input
                  id="run-scans"
                  autoComplete="off"
                  placeholder="Every scan, or T1, FLAIR"
                  value={filter}
                  disabled={busy || !canEdit}
                  onChange={(ev) => setFilter(ev.target.value)}
                />
              </div>
              {sample && picked.data && (
                <span className="inp-about">
                  {`${fmt.num(matching.length)} of ${fmt.plural(picked.data.scans.length, 'scan')} in ${sample.label}`}
                </span>
              )}
            </div>
          )}
          {(picked.loading || got.loading) && <Loading what="inputs" />}
          {got.error && <Failed error={got.error} />}
          {picked.data === null && !picked.loading && onScans && (
            <p className="muted" style={{ margin: 0, fontSize: '13.5px' }}>
              No scan in the first sessions takes this command.
            </p>
          )}
          {inputs.length > 0 && (
            <div className="p-row">
              <span>
                <span className="label" style={{ display: 'inline' }}>
                  Inputs
                </span>
                <span className="muted" style={{ fontSize: '13px' }}>
                  {changed
                    ? ` · ${fmt.num(changed)} changed`
                    : set
                      ? ` · Project defaults · ${fmt.num(set)} set`
                      : ''}
                </span>
              </span>
              {!problems.length && (
                <button className="link" onClick={() => setOpen(!open)}>
                  {open ? 'Hide' : 'Change'}
                </button>
              )}
            </div>
          )}
          {showFields && inputs.length > 0 && (
            <div className="inputs">
              {inputs.filter((i) => !i.advanced).map(field)}
              {inputs.some((i) => i.advanced) && (
                <details>
                  <summary>
                    {'More inputs '}
                    <span className="muted num">{inputs.filter((i) => i.advanced).length}</span>
                  </summary>
                  <div className="inputs">{inputs.filter((i) => i.advanced).map(field)}</div>
                </details>
              )}
            </div>
          )}
          {problems.map((p) => (
            <Notice key={p} kind="warning" compact>
              {p}
            </Notice>
          ))}
        </div>
      )}
    </Modal>
  );
}

/** The Run button: a menu of recent commands and those for these sessions, each opening the run
 sheet, and All commands. Disabled, with the reason, where the reader only collaborates. */
export function RunMenu({
  ctx,
  sessions,
  onLaunched,
  cls = 'btn',
}: {
  ctx: Ctx;
  sessions: Session[];
  onLaunched: (command: WorklistCommand, r: Launched) => void;
  cls?: string;
}) {
  const btn = useRef<HTMLButtonElement>(null);
  const [rect, setRect] = useState<DOMRect | null>(null);
  const [sheet, setSheet] = useState<{ initial: WorklistCommand | null } | null>(null);
  const blocked = sessions.length > 0 && !runnable(ctx, sessions).length;
  return (
    <>
      <span title={blocked ? COLLABORATOR : undefined} style={{ display: 'flex' }}>
        <button
          ref={btn}
          type="button"
          className={cls}
          disabled={!sessions.length || blocked}
          aria-haspopup="menu"
          aria-expanded={!!rect}
          onClick={() => setRect(rect ? null : btn.current!.getBoundingClientRect())}
        >
          <Icon name="orchestrator" />
          <span className="tl">Run</span>
          <Icon name="down" />
        </button>
      </span>
      {rect && (
        <RunMenuList
          ctx={ctx}
          sessions={sessions}
          rect={rect}
          anchor={btn}
          onClose={() => setRect(null)}
          onPick={(c) => {
            setRect(null);
            setSheet({ initial: c });
          }}
        />
      )}
      {sheet &&
        createPortal(
          <RunSheet
            ctx={ctx}
            sessions={sessions}
            initial={sheet.initial}
            onLaunched={(c, r) => {
              setSheet(null);
              onLaunched(c, r);
            }}
            onClose={() => setSheet(null)}
          />,
          document.body,
        )}
    </>
  );
}

const MENU_WIDTH = 280;
function RunMenuList({
  ctx,
  sessions,
  rect,
  anchor,
  onClose,
  onPick,
}: {
  ctx: Ctx;
  sessions: Session[];
  rect: DOMRect;
  anchor: RefObject<HTMLButtonElement | null>;
  onClose: () => void;
  onPick: (c: WorklistCommand | null) => void;
}) {
  useEscape(onClose);
  useEffect(() => {
    const f = (ev: MouseEvent) => {
      const t = ev.target as Element;
      if (anchor.current?.contains(t) || t.closest?.('.act-menu')) return;
      onClose();
    };
    document.addEventListener('mousedown', f);
    return () => document.removeEventListener('mousedown', f);
  }, [anchor, onClose]);
  const can = useMemo(() => runnable(ctx, sessions), [ctx, sessions]);
  const offered = useCommands(ctx, can);
  const project = can[0] ? xnatProject(can[0]) : null;
  const recent = useRecent(ctx, project);
  const list = offered.data || [];
  const recents = list
    .filter((c) => recent.has(c.wrapperId))
    .sort((a, b) => recent.get(b.wrapperId)! - recent.get(a.wrapperId)!)
    .slice(0, 3);
  const rest = list.filter((c) => !recents.includes(c)).slice(0, 5);
  const item = (c: Offered, meta: string) => (
    <button
      key={offeredKey(c)}
      type="button"
      role="menuitem"
      className="menu-item"
      onClick={() => onPick(asCommand(c))}
    >
      <span className="run-what">{c.label}</span>
      {meta && <span className="muted cmd-meta">{meta}</span>}
    </button>
  );
  // Opens upwards from a button near the bottom, as the selection bar's.
  const up = window.innerHeight - rect.bottom < 280 && rect.top > window.innerHeight / 2;
  return createPortal(
    <div
      className="menu act-menu run-menu"
      role="menu"
      style={{
        left:
          Math.max(8, Math.min(rect.right - MENU_WIDTH, window.innerWidth - MENU_WIDTH - 8)) + 'px',
        ...(up
          ? { bottom: window.innerHeight - rect.top + 6 + 'px', maxHeight: rect.top - 16 + 'px' }
          : {
              top: rect.bottom + 6 + 'px',
              maxHeight: Math.max(160, window.innerHeight - rect.bottom - 16) + 'px',
            }),
        width: MENU_WIDTH + 'px',
        overflowY: 'auto',
      }}
    >
      {!offered.data && !offered.error && <div className="menu-note">Loading commands…</div>}
      {offered.error && <div className="menu-note">{errorText(offered.error)}</div>}
      {recents.length > 0 && project && (
        <>
          <div className="menu-head">{`Recent in ${projectName(ctx, project)}`}</div>
          {recents.map((c) => item(c, shortTime(recent.get(c.wrapperId)!)))}
        </>
      )}
      {rest.length > 0 && (
        <>
          <div className="menu-head">{forLabel(can)}</div>
          {rest.map((c) => item(c, c.level === 'scan' ? 'Each scan' : ''))}
        </>
      )}
      {offered.data && !list.length && (
        <div className="menu-note">No commands for these sessions.</div>
      )}
      <div className="menu-sep" />
      <button type="button" role="menuitem" className="menu-item" onClick={() => onPick(null)}>
        All commands…
      </button>
    </div>,
    document.body,
  );
}

/* ---------- a project's commands, for its owners ---------- */
/** The commands XNAT offers on a project's latest sessions: what each runs on, when it last ran
 there, and the project's defaults for its inputs. */
export function ProcessingTab({ ctx, project }: { ctx: Ctx; project: Project }) {
  const page = useLoad(
    () =>
      ctx.api.projectSessions(project.id, { sort: 'date', dir: 'desc', page: 1, size: SAMPLED }),
    [project.id],
  );
  const sessions = useMemo(() => page.data?.rows || [], [page.data]);
  const offered = useCommands(ctx, sessions, !!page.data);
  const recent = useRecent(ctx, project.id);
  const [open, setOpen] = useState<string | null>(null);
  const list = offered.data || [];
  const picked = list.find((c) => offeredKey(c) === open) || null;
  const error = page.error || offered.error;
  return (
    <div className="wrap" style={{ gap: '16px' }}>
      {error && <Failed error={error} />}
      {!error && !offered.data && <Loading what="commands" />}
      {!error &&
        offered.data &&
        (list.length ? (
          <div className="tbl">
            <table>
              <thead>
                <tr>
                  <th>Command</th>
                  <th>Runs on</th>
                  <th>Last run</th>
                  <th />
                </tr>
              </thead>
              <tbody>
                {list.map((c) => (
                  <tr key={offeredKey(c)} className={open === offeredKey(c) ? 'sel' : undefined}>
                    <td>
                      <b>{c.label}</b>
                      {c.description && <span className="row-l2 cmd-about">{c.description}</span>}
                    </td>
                    <td>
                      {c.level === 'scan'
                        ? `${c.types.map(typeName).join(', ')} scans`
                        : `${c.types.map(typeName).join(', ')} sessions`}
                    </td>
                    <td className="num">
                      {recent.get(c.wrapperId) ? shortTime(recent.get(c.wrapperId)!) : '—'}
                    </td>
                    <td style={{ textAlign: 'right' }}>
                      <button
                        className="btn sm"
                        aria-expanded={open === offeredKey(c)}
                        onClick={() => setOpen(open === offeredKey(c) ? null : offeredKey(c))}
                      >
                        Defaults
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <div className="panel empty">
            <Icon name="orchestrator" />
            <span>No commands for this project's sessions.</span>
          </div>
        ))}
      {picked && (
        <Defaults
          key={offeredKey(picked)}
          ctx={ctx}
          project={project}
          command={picked}
          onClose={() => setOpen(null)}
        />
      )}
    </div>
  );
}

/** A project's defaults for one command's inputs, read for one of its sessions. */
function Defaults({
  ctx,
  project,
  command,
  onClose,
}: {
  ctx: Ctx;
  project: Project;
  command: Offered;
  onClose: () => void;
}) {
  const [values, setValues] = useState<InputValues>({});
  const [busy, setBusy] = useState(false);
  const [rev, setRev] = useState(0);
  const fits = useMemo(() => typeCheck(ctx.api, command.wrapperId), [ctx.api, command.wrapperId]);
  const got = useLoad(async () => {
    let scan: string | undefined;
    if (command.level === 'scan') {
      for (const x of (await ctx.api.scans(command.sample)).filter((s) => SCAN_ID.test(s.id)))
        if (await fits(project.id, x)) {
          scan = x.id;
          break;
        }
    }
    return ctx.api.commandInputs(project.id, command.wrapperId, command.root, command.sample, scan);
  }, [project.id, command.wrapperId, command.root, command.sample, rev]);
  const inputs = (got.data || []).filter((i) => i.type !== 'other' && i.type !== 'password');
  const changed = Object.fromEntries(
    inputs
      .filter((i) => values[i.name] !== undefined && values[i.name] !== i.default)
      .map((i) => [i.name, values[i.name]]),
  );
  const unsafe = inputs.filter((i) => ILLEGAL.some((s) => (values[i.name] || '').includes(s)));
  const save = async () => {
    setBusy(true);
    try {
      await ctx.api.saveCommandDefaults(project.id, command.wrapperId, changed);
      ctx.toast('Saved.');
      setValues({});
      setRev((n) => n + 1);
    } catch (e) {
      ctx.toast(errorText(e));
    } finally {
      setBusy(false);
    }
  };
  return (
    <section className="panel task-panel" aria-label={`${command.label} defaults`}>
      <div className="p-row">
        <h3 style={{ margin: 0 }}>{command.label}</h3>
        <span className="muted" style={{ fontSize: '13px' }}>
          Defaults for this project
        </span>
      </div>
      {got.loading && <Loading what="inputs" />}
      {got.error && <Failed error={got.error} />}
      {got.data && !inputs.length && (
        <p className="muted" style={{ margin: 0, fontSize: '13.5px' }}>
          No inputs to set.
        </p>
      )}
      {inputs.length > 0 && (
        <div className="inputs">
          {inputs.map((i) => (
            <InputField
              key={i.name}
              input={i}
              value={values[i.name] ?? i.default}
              disabled={busy}
              onChange={(v) => setValues((s) => ({ ...s, [i.name]: v }))}
            />
          ))}
        </div>
      )}
      {unsafe.map((i) => (
        <Notice key={i.name} kind="warning" compact>
          {`${i.label} can't hold ; && || \` or (.`}
        </Notice>
      ))}
      <span className="actions" style={{ justifyContent: 'flex-end' }}>
        <button className="btn" onClick={onClose}>
          Close
        </button>
        <button
          className="btn primary"
          disabled={busy || !Object.keys(changed).length || unsafe.length > 0}
          onClick={save}
        >
          Save
        </button>
      </span>
    </section>
  );
}
