/* XNAT Container Service: choosing and launching a command, following its runs with their logs and
 details, and a project owner's settings for it. Every call goes to XNAT as the signed-in user, so
 XNAT decides what they may see and run. */
import { useEffect, useMemo, useState } from 'react';
import type { ReactNode } from 'react';
import type { Ctx } from './ctx';
import { OutLink, xnatHref } from './explorer';
import { fmt } from './format';
import { projectRoles, xnatProject } from './inactive';
import type {
  Api,
  Command,
  CommandInput,
  CommandLevel,
  InputValues,
  Launched,
  LogFile,
  Run,
  Scan,
  Session,
  Target,
  Tone,
  WorklistCommand,
  WorklistPatch,
} from './types';
import { Failed, Icon, Loading, Modal, Pill, useLoad } from './ui';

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
export const when = (at: number | string | null | undefined) =>
  at == null
    ? ''
    : new Date(typeof at === 'number' ? at : String(at).replace(' ', 'T')).toISOString();
const errorText = (e: unknown) => (e instanceof Error ? e.message : String(e));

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
    else if (ILLEGAL.some((s) => v.includes(s)))
      out.push(`${i.label} can't hold ; && || \` or (. XNAT refuses them.`);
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
          Data Explorer can't set this input. XNAT uses its default.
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

/** Launches a command on sessions, or on the scans it picks in each, after showing the inputs it
 takes for the first of them. Values that differ from the defaults go with every run; with
 ``onSave`` they, and the choice of scans, are kept for the next launch. A password is sent once
 and never kept. More than LAUNCH_MAX runs go to XNAT in turn. */
export function LaunchDialog({
  ctx,
  command,
  sessions,
  only,
  what,
  warn,
  canEdit,
  onSave,
  onLaunched,
  onClose,
}: {
  ctx: Ctx;
  command: WorklistCommand;
  sessions: Session[];
  /** A caution to read before launching. */
  warn?: string;
  /** For a scan command: exactly these scans of a session, whatever the choice of scans. */
  only?: Record<string, string[]>;
  /** What this launch is, as a sentence. */
  what: string;
  /** May change the inputs and scans; otherwise only a password can be typed. */
  canEdit: boolean;
  onSave?: (patch: Pick<WorklistPatch, 'inputs' | 'scans'>) => Promise<unknown>;
  onLaunched: (r: Launched) => void;
  onClose: () => void;
}) {
  const onScans = command.level === 'scan';
  const first = sessions.slice(0, 10);
  const fits = useMemo(() => typeCheck(ctx.api, command.wrapperId), [ctx.api, command.wrapperId]);
  const picked = useLoad(async () => {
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
  }, [onScans, command.wrapperId, first.map((s) => s.id).join()]);
  const sample = picked.data?.session;
  const sampleScan = onScans
    ? picked.data?.scans.find((x) => picked.data!.fit.has(x.id))?.id
    : undefined;
  const project = sample ? xnatProject(sample) : '';
  const got = useLoad(
    () =>
      sample
        ? ctx.api.commandInputs(project, command.wrapperId, command.root, sample.id, sampleScan)
        : Promise.resolve(null),
    [project, command.wrapperId, command.root, sample?.id, sampleScan],
  );
  const [values, setValues] = useState<InputValues>(() => ({ ...command.inputs }));
  const [secrets, setSecrets] = useState<InputValues>({});
  const [filter, setFilter] = useState(command.scans || '');
  const [busy, setBusy] = useState(false);
  const [progress, setProgress] = useState('');
  const inputs = got.data || [];
  const shown = (i: CommandInput) =>
    i.type === 'password' ? (secrets[i.name] ?? '') : (values[i.name] ?? i.default);
  const problems = got.data ? blockers(inputs, shown) : [];
  const several = new Set(sessions.map(xnatProject)).size > 1;
  const pname = ctx.projects.find((p) => p.id === project)?.name ?? project;
  const runsOn = (s: Session, scan: Scan) =>
    only?.[s.id] ? only[s.id].includes(scan.id) : picks(filter, scan);
  const words = sample && picked.data ? picked.data.scans.filter((x) => runsOn(sample, x)) : [];
  const matching = words.filter((x) => picked.data!.fit.has(x.id));
  // With the scans the words pick whose type XNAT doesn't list the command for, left out.
  const targets = async (): Promise<{ list: Target[]; skipped: number }> => {
    if (!onScans) return { list: sessions.map((s) => ({ session: s.id })), skipped: 0 };
    const out: Target[] = [];
    let skipped = 0;
    for (let i = 0; i < sessions.length; i += 6) {
      if (sessions.length > 6)
        setProgress(`Finding scans in ${fmt.num(i)} of ${fmt.num(sessions.length)} sessions…`);
      const found = await Promise.all(
        sessions.slice(i, i + 6).map(async (s) => {
          const picks = (await ctx.api.scans(s.id)).filter(
            (x) => SCAN_ID.test(x.id) && runsOn(s, x),
          );
          const ok = await Promise.all(picks.map((x) => fits(xnatProject(s), x)));
          skipped += ok.filter((x) => !x).length;
          return picks.filter((_, n) => ok[n]).map((x) => ({ session: s.id, scan: x.id }));
        }),
      );
      out.push(...found.flat());
    }
    return { list: out, skipped };
  };
  const launch = async () => {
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
    const total: Launched = {
      launched: 0,
      failed: 0,
      messages: [],
      sessions: [],
      at: Date.now(),
    };
    let list: Target[] = [];
    try {
      if (canEdit && onSave && Object.keys(patch).length && !(await onSave(patch))) {
        setBusy(false);
        return;
      }
      const chosen = await targets();
      list = chosen.list;
      const skipped = (total.skipped = chosen.skipped);
      if (!list.length) {
        ctx.toast(
          `No scan in these sessions matches.${skipped ? ` ${fmt.plural(skipped, 'scan')} matched, but XNAT doesn't take their type for this command.` : ''}`,
        );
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
      onLaunched(total);
    } catch (e) {
      if (total.launched)
        onLaunched({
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
  const basic = inputs.filter((i) => !i.advanced);
  const advanced = inputs.filter((i) => i.advanced);
  return (
    <Modal
      title={`Run ${command.label}`}
      wide
      onClose={onClose}
      foot={
        <>
          <span className="muted" style={{ fontSize: '13px' }}>
            {progress ||
              (!canEdit
                ? "The worklist's owners set what it runs with."
                : onSave
                  ? 'What you change is kept on the worklist for the next launch. A password never is.'
                  : '')}
          </span>
          <span className="actions">
            <button className="btn" onClick={onClose}>
              Cancel
            </button>
            <button
              className="btn primary"
              disabled={busy || !got.data || problems.length > 0}
              onClick={launch}
            >
              {busy ? 'Launching…' : `Launch on ${fmt.plural(sessions.length, 'session')}`}
            </button>
          </span>
        </>
      }
    >
      <p className="muted" style={{ margin: 0, fontSize: '13.5px' }}>
        {what}
        {onScans && ' It runs on scans, one run each.'}
        {' Each run creates output in XNAT.'}
        {several &&
          ` Defaults shown are ${pname}'s. Inputs left as they are use each project's own.`}
      </p>
      {warn && (
        <div className="note t-amber">
          <Icon name="alert" />
          {warn}
        </div>
      )}
      {onScans && (
        <div>
          <label className="label" htmlFor="run-scans">
            Scans
          </label>
          {only ? (
            <p className="muted" style={{ margin: 0, fontSize: '13.5px' }}>
              Only the scans whose last run did not finish.
            </p>
          ) : (
            <div className="inp">
              <div className="field">
                <input
                  id="run-scans"
                  autoComplete="off"
                  placeholder="Every scan"
                  value={filter}
                  disabled={busy || !canEdit}
                  onChange={(ev) => setFilter(ev.target.value)}
                />
              </div>
              <span className="inp-about">
                Words a scan's type or series description holds, separated by commas, such as T1,
                FLAIR. Leave it empty to run on every scan.
              </span>
            </div>
          )}
          {sample && picked.data && (
            <p className="muted" style={{ margin: '8px 0 0', fontSize: '13px' }}>
              {`In ${sample.label}: ${matching.length} of ${fmt.plural(picked.data.scans.length, 'scan')}`}
              {matching.length > 0 &&
                `, ${matching
                  .slice(0, 6)
                  .map((x) => `${x.id} ${x.type || x.desc}`.trim())
                  .join(', ')}${matching.length > 6 ? '…' : ''}`}
              .
              {words.length > matching.length &&
                ` ${fmt.plural(words.length - matching.length, 'more scan')} ${words.length - matching.length === 1 ? 'matches' : 'match'}, but XNAT doesn't take ${words.length - matching.length === 1 ? 'its' : 'their'} type for ${command.label}: ${words
                  .filter((x) => !picked.data!.fit.has(x.id))
                  .map((x) => `${x.id} ${x.type || x.desc}`.trim())
                  .slice(0, 3)
                  .join(', ')}.`}
            </p>
          )}
        </div>
      )}
      <div>
        <span className="label">Inputs</span>
        {(picked.loading || got.loading) && <Loading what="the command's inputs" />}
        {got.error && <Failed error={got.error} />}
        {picked.data === null && !picked.loading && (
          <p className="muted" style={{ margin: 0, fontSize: '13.5px' }}>
            {onScans
              ? 'None of the first sessions has a scan to read the inputs from.'
              : 'There is no session to run on.'}
          </p>
        )}
        {got.data && !inputs.length && (
          <p className="muted" style={{ margin: 0, fontSize: '13.5px' }}>
            This command has no inputs to set.
          </p>
        )}
        {inputs.length > 0 && (
          <div className="inputs">
            {basic.map(field)}
            {advanced.length > 0 && (
              <details>
                <summary>
                  {'More inputs '}
                  <span className="muted num">{advanced.length}</span>
                </summary>
                <div className="inputs">{advanced.map(field)}</div>
              </details>
            )}
          </div>
        )}
      </div>
      {problems.map((p) => (
        <div key={p} className="note t-amber">
          <Icon name="alert" />
          {p}
        </div>
      ))}
    </Modal>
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
          <span className="label">Log, stdout and stderr together</span>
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
          Earlier lines are left out. This shows the last 1 MiB.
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
  at == null
    ? ''
    : new Date(when(at)).toLocaleString(undefined, {
        month: 'short',
        day: 'numeric',
        hour: 'numeric',
        minute: '2-digit',
        ...(seconds ? { second: '2-digit' } : {}),
      });

// How long a launch waits for its run to show in XNAT, which starts runs from a queue. A run that
// fails before it starts leaves none behind.
export const STARTING_MS = 5 * 60 * 1000;
export const COMPLETE_AGAIN =
  'Each of these already has a complete run. Running again adds another set of output in XNAT.';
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

/** When a run was launched and by whom, as its row says it. */
export const launchedBy = (ctx: Ctx, r: Run, name: (username: string) => string = (u) => u) =>
  `Launched ${clock(r.launched ?? r.at, false)}${r.user ? ` by ${r.user === ctx.me.username ? 'you' : name(r.user)}` : ''}`;

/** A session's scans by ID, named by type or series description. */
export function useScanNames(ctx: Ctx, session: Session | undefined, on: boolean) {
  const scans = useLoad(
    () => (on && session ? ctx.api.scans(session.id) : Promise.resolve(null)),
    [on, session?.id],
  );
  return new Map((scans.data || []).map((s) => [s.id, s.type || s.desc]));
}

/** Runs in the order given, the latest of each command on each scan or session in full. Opening
 one shows its details and log; one that is going can be cancelled, one that is over run again. */
export function RunList({
  ctx,
  runs,
  what,
  place,
  project,
  open: first,
  canAct,
  onChanged,
  onRerun,
}: {
  ctx: Ctx;
  runs: Run[];
  /** What a run's row says it is. */
  what: (r: Run) => ReactNode;
  /** A run in words, as "the run on scan 3". */
  place: (r: Run) => string;
  /** The XNAT project a run is in. */
  project: (r: Run) => string;
  /** The run shown open at first. */
  open?: Run['id'];
  /** May cancel runs and run them again. */
  canAct: boolean;
  /** After a run was cancelled. */
  onChanged: () => void;
  onRerun?: (r: Run) => void;
}) {
  const [open, setOpen] = useState<Run['id'] | null>(first ?? null);
  const [busy, setBusy] = useState(false);
  const seen = new Set<string>();
  const newest = new Set(
    [...runs]
      .sort((a, b) => (Number(b.id) || 0) - (Number(a.id) || 0))
      .filter((r) => {
        const key = `${r.wrapperId}:${r.session}:${r.scan ?? ''}`;
        if (seen.has(key)) return false;
        seen.add(key);
        return true;
      })
      .map((r) => r.id),
  );
  const cancel = async (r: Run) => {
    if (!confirm(`Cancel ${place(r)}? XNAT stops it.`)) return;
    setBusy(true);
    const got = await cancelRuns(ctx, [{ project: project(r), run: r }]);
    setBusy(false);
    ctx.toast(got.done ? 'Cancelled.' : got.reason);
    onChanged();
  };
  return (
    <div className="run-list" aria-label="Runs">
      {runs.map((r) => {
        const [label, tone] = RUN(r.status);
        const on = open === r.id;
        return (
          <div key={r.id} className={`run-item${newest.has(r.id) ? '' : ' old'}`}>
            <div className="run-head">
              <button
                className="run-row"
                aria-expanded={on}
                onClick={() => setOpen(on ? null : r.id)}
              >
                <Icon name={on ? 'down' : 'right'} size={14} />
                <span className="run-what">{what(r)}</span>
                <Pill tone={tone} dot>
                  {label}
                </Pill>
                <span className="muted num" style={{ marginLeft: 'auto' }}>
                  {clock(r.at, false)}
                </span>
              </button>
              {canAct && isLive(r) && (
                <button
                  className="btn sm"
                  disabled={busy}
                  aria-label={`Cancel ${place(r)}`}
                  onClick={() => cancel(r)}
                >
                  Cancel
                </button>
              )}
            </div>
            {on && (
              <div className="run-more">
                <RunDetails ctx={ctx} run={r} />
                <LogView ctx={ctx} run={r} />
                {canAct && onRerun && !isLive(r) && (
                  <span className="actions">
                    <button className="btn sm" onClick={() => onRerun(r)}>
                      Run again
                    </button>
                  </span>
                )}
              </div>
            )}
          </div>
        );
      })}
    </div>
  );
}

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
          <dt>Launched by</dt>
          <dd>{d.user === ctx.me.username ? 'You' : d.user}</dd>
        </div>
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
          XNAT shows what a run ran with and made only to the person who launched it and the
          project's owners.
        </p>
      ) : (
        <>
          {d.inputs.length > 0 && (
            <div>
              <span className="label">Inputs</span>
              <dl className="run-facts run-inputs">
                {d.inputs.map((i) => (
                  <div key={i.name}>
                    <dt>{i.name}</dt>
                    <dd className="mono">{i.value}</dd>
                  </div>
                ))}
              </dl>
            </div>
          )}
          {d.outputs.length > 0 && (
            <div>
              <span className="label">Outputs</span>
              <ul className="run-lines">
                {d.outputs.map((o) => (
                  <li key={o.name}>
                    <b>{o.label || o.name}</b>
                    <span className="muted">{` ${o.type}`}</span>
                  </li>
                ))}
              </ul>
            </div>
          )}
          {d.history.length > 0 && (
            <div>
              <span className="label">History</span>
              <ol className="run-lines">
                {d.history.map((h, n) => (
                  <li key={n}>
                    <span className="muted num">{clock(h.at)}</span> <b>{h.status}</b>
                    {h.by && ` by ${h.by === ctx.me.username ? 'you' : h.by}`}
                    {h.message && <span className="muted">{` ${h.message}`}</span>}
                  </li>
                ))}
              </ol>
            </div>
          )}
        </>
      )}
    </div>
  );
}

/* ---------- choosing a command ---------- */
export type PickedCommand = Command & {
  where: string;
  level: CommandLevel;
  on: number;
  off: string[];
  /** The projects it is turned on in. */
  in: string[];
};
export const asCommand = (c: PickedCommand | undefined): WorklistCommand | null =>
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
const SAMPLED = 20;
const TYPES_PER_PROJECT = 10;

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

/** The commands XNAT lets the user run on these sessions or their scans, for each project and
 session type among the first of them, the most widely enabled first. */
export function CommandPicker({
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
  const [rev, setRev] = useState(0);
  const [settings, setSettings] = useState<{ command: PickedCommand; project: string } | null>(
    null,
  );
  const roles = projectRoles(ctx.projects);
  const owned = [...new Set(pairs.map(([p]) => p))].filter((p) => roles.get(p) === 'owner');
  const commands = useLoad<PickedCommand[]>(
    async () => {
      const types = await scanTypes(ctx.api, sessions, pairs);
      const asks: [string, CommandLevel, string][] = [
        ...pairs.map(([p, x]): [string, CommandLevel, string] => [p, 'session', x]),
        ...[...types].flatMap(([p, ts]) =>
          ts.map((t): [string, CommandLevel, string] => [p, 'scan', t]),
        ),
      ];
      const lists = await Promise.all(
        asks.map(([p, level, t]) => {
          const got = ctx.api.commands(p, t).then((l) => l.map((c) => ({ ...c, where: p, level })));
          return level === 'scan' ? got.catch(() => []) : got;
        }),
      );
      const m = new Map<string, PickedCommand>();
      for (const c of lists.flat()) {
        if (!c.root) continue;
        const key = `${c.level}:${c.wrapperId}`;
        const cur = m.get(key) || { ...c, on: 0, off: [], in: [] };
        if (c.enabled) {
          if (!cur.in.includes(c.where)) cur.in.push(c.where);
          cur.on = cur.in.length;
        } else if (!cur.off.includes(c.where)) cur.off.push(c.where);
        m.set(key, cur);
      }
      return [...m.values()].sort((a, b) => b.on - a.on || a.label.localeCompare(b.label));
    },
    [
      pairs.map((x) => x.join('|')).join(),
      sessions
        .slice(0, SAMPLED)
        .map((s) => s.id)
        .join(),
    ],
    { refresh: rev, keep: true },
  );
  useEffect(() => {
    if (
      commands.data?.length &&
      !commands.data.some((c) => c.on && sameCommand(asCommand(c), command))
    )
      setCommand(asCommand(commands.data.find((c) => c.on)));
  }, [commands.data, command, setCommand]);
  return (
    <div>
      <span className="label">XNAT command</span>
      {commands.loading && !commands.data && (
        <span className="muted">Looking up the commands enabled for these projects…</span>
      )}
      {commands.error && <Failed error={commands.error} />}
      {commands.data &&
        (commands.data.length ? (
          <div style={{ display: 'flex', flexDirection: 'column', gap: '6px' }}>
            {commands.data.map((c) => {
              const on = sameCommand(asCommand(c), command);
              return (
                <label key={`${c.level}:${c.wrapperId}`} className={`radio-card${on ? ' on' : ''}`}>
                  <input
                    type="radio"
                    name={name}
                    disabled={!c.on}
                    checked={on}
                    onChange={() => setCommand(asCommand(c))}
                  />
                  <span>
                    <b>
                      {c.label}{' '}
                      <span className="mono muted" style={{ fontWeight: 400, fontSize: '12px' }}>
                        {c.image}
                      </span>
                    </b>
                    <span>
                      {c.description.replace(/([^.!?])$/, '$1.')}
                      {c.level === 'scan' ? ' Runs on the scans you choose in each session.' : ''}
                      {c.off.length ? ` Not enabled in ${c.off.join(', ')}.` : ''}
                    </span>
                    {owned.map((p) => (
                      <button
                        key={p}
                        type="button"
                        className="link"
                        style={{ display: 'block', marginTop: '2px', fontSize: '13px' }}
                        onClick={() => setSettings({ command: c, project: p })}
                      >
                        {`Settings for ${ctx.projects.find((x) => x.id === p)?.name ?? p}`}
                      </button>
                    ))}
                  </span>
                </label>
              );
            })}
          </div>
        ) : (
          <div className="note t-amber">
            <Icon name="alert" />
            XNAT has no container command for these kinds of session. A site administrator adds
            commands in XNAT.
          </div>
        ))}
      {settings && (
        <CommandSettings
          ctx={ctx}
          command={asCommand(settings.command)!}
          project={settings.project}
          session={sessions.find((s) => xnatProject(s) === settings.project)!}
          enabled={settings.command.in.includes(settings.project)}
          onClose={() => setSettings(null)}
          onChanged={() => setRev((n) => n + 1)}
        />
      )}
    </div>
  );
}

/** A project owner's settings for one command there: on or off, and the inputs' defaults. Every
 change goes to XNAT at once and applies to everyone who runs the command in the project. */
function CommandSettings({
  ctx,
  command,
  project,
  session,
  enabled,
  onClose,
  onChanged,
}: {
  ctx: Ctx;
  command: WorklistCommand;
  project: string;
  /** A session in the project to read the inputs for. */
  session: Session;
  enabled: boolean;
  onClose: () => void;
  onChanged: () => void;
}) {
  const pname = ctx.projects.find((p) => p.id === project)?.name ?? project;
  const [on, setOn] = useState(enabled);
  const [busy, setBusy] = useState(false);
  const [values, setValues] = useState<InputValues>({});
  const [rev, setRev] = useState(0);
  const got = useLoad(async () => {
    const scan =
      command.level === 'scan'
        ? (await ctx.api.scans(session.id)).find((x) => SCAN_ID.test(x.id))?.id
        : undefined;
    return ctx.api.commandInputs(project, command.wrapperId, command.root, session.id, scan);
  }, [project, command.wrapperId, command.root, session.id, rev]);
  const inputs = (got.data || []).filter((i) => i.type !== 'other');
  const changed = Object.fromEntries(
    inputs
      .filter((i) => values[i.name] !== undefined && values[i.name] !== i.default)
      .map((i) => [i.name, values[i.name]]),
  );
  const unsafe = inputs.filter((i) => ILLEGAL.some((s) => (values[i.name] || '').includes(s)));
  const act = async (call: () => Promise<unknown>, done: string) => {
    setBusy(true);
    try {
      await call();
      ctx.toast(done);
      onChanged();
      return true;
    } catch (e) {
      ctx.toast(errorText(e));
      return false;
    } finally {
      setBusy(false);
    }
  };
  const toggle = async (next: boolean) => {
    if (
      !next &&
      !confirm(
        `Turn off ${command.label} for ${pname}? No one can run it on this project's sessions until an owner turns it back on.`,
      )
    )
      return;
    if (
      await act(
        () => ctx.api.setCommandEnabled(project, command.wrapperId, next),
        next
          ? `Turned on ${command.label} for ${pname}.`
          : `Turned off ${command.label} for ${pname}.`,
      )
    )
      setOn(next);
  };
  const save = async () => {
    if (
      await act(
        () => ctx.api.saveCommandDefaults(project, command.wrapperId, changed),
        `Saved the defaults for ${pname}.`,
      )
    ) {
      setValues({});
      setRev((n) => n + 1);
    }
  };
  return (
    <Modal
      title={`${command.label} in ${pname}`}
      wide
      onClose={onClose}
      foot={
        <>
          <span className="muted" style={{ fontSize: '13px' }}>
            Applies to everyone who runs it in this project, from Data Explorer or XNAT.
          </span>
          <span className="actions">
            <button className="btn" onClick={onClose}>
              Done
            </button>
            <button
              className="btn primary"
              disabled={busy || !Object.keys(changed).length || unsafe.length > 0}
              onClick={save}
            >
              Save defaults
            </button>
          </span>
        </>
      }
    >
      <div className="inp">
        <label className="inp-bool" htmlFor="cmd-on">
          <input
            id="cmd-on"
            type="checkbox"
            className="check"
            checked={on}
            disabled={busy}
            onChange={(ev) => toggle(ev.target.checked)}
          />
          <b>On for this project</b>
        </label>
        <span className="inp-about">
          While it is off, no one can run it on this project's sessions.
        </span>
      </div>
      <div>
        <span className="label">Defaults for this project</span>
        {got.loading && <Loading what="the command's inputs" />}
        {got.error && <Failed error={got.error} />}
        {got.data && !inputs.length && (
          <p className="muted" style={{ margin: 0, fontSize: '13.5px' }}>
            This command has no inputs to set.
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
      </div>
      {unsafe.map((i) => (
        <div key={i.name} className="note t-amber">
          <Icon name="alert" />
          {`${i.label} can't hold ; && || \` or (. XNAT refuses them.`}
        </div>
      ))}
    </Modal>
  );
}
