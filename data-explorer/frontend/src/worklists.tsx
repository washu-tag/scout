/* Worklists: sessions to work through one at a time, alone or shared. Each has a kind that decides
 the task on every session: a plain review, scan QC, annotation in the viewer, or an XNAT
 container run. Owners share a worklist, assign its sessions and change the task; readers take
 the next session and work it. A worklist holds session references only: everyone sees just the
 sessions their own XNAT access shows. Annotations and runs live in XNAT and are read back. */
import { useCallback, useEffect, useImperativeHandle, useMemo, useRef, useState } from 'react';
import type { Ref } from 'react';
import type { Ctx, Worklists } from './ctx';
import { Gone, OutLink, ScanView, SessionDetail, xnatHref } from './explorer';
import { EMPTY_FILTER } from './filters';
import { describeFilter } from './find';
import { fmt, iso } from './format';
import { isNonImage } from './scans';
import { projectRoles, xnatProject } from './inactive';
import { dropLegacyWorklists, legacyWorklists, type StoredWorklist } from './lists';
import {
  LaunchDialog,
  RUN,
  RunList,
  cancelRuns,
  isLive,
  latest,
  summary,
  tallyOf,
  unfinished,
  when,
} from './process';
import type { RunPhase } from './process';
import type {
  Activity as ActivityEntry,
  Api,
  Command,
  CommandLevel,
  Filter,
  ItemResult,
  ItemState,
  Launched,
  Member,
  Person,
  QcResult,
  Run,
  Scan,
  Session,
  Tone,
  Worklist,
  WorklistCommand,
  WorklistItem,
  WorklistKind,
  WorklistPatch,
  WorklistSummary,
} from './types';
import {
  Avatar,
  Failed,
  Icon,
  Loading,
  MenuButton,
  Mod,
  Modal,
  Pill,
  Thumb,
  Tile,
  useLoad,
  useSessions,
} from './ui';

interface KindInfo {
  label: string;
  icon: string;
  tone: Tone;
  about: string;
}
/** An item with its QC result and annotation count read out of ``result``. */
type Item = WorklistItem & { qc: QcResult | null; found: number };
type LoadedWorklist = Omit<Worklist, 'items'> & { items: Item[] };
type LegacyItem = WorklistItem & { qc?: ItemResult; found?: unknown };
type ItemBody = { state: ItemState; result?: ItemResult };
interface PanelHandle {
  verdict?: (v: 'pass' | 'fail') => void;
  key?: (ev: KeyboardEvent) => void;
  found?: number;
}

const MAX_ITEMS = 1000;
const KINDS: Record<WorklistKind, KindInfo> = {
  review: {
    label: 'Review',
    icon: 'eye',
    tone: 'indigo',
    about: 'Open each session and mark it done.',
  },
  qc: {
    label: 'Scan QC',
    icon: 'check',
    tone: 'emerald',
    about: 'Rate every scan usable, questionable or unusable, then pass or fail the session.',
  },
  annotate: {
    label: 'Annotate',
    icon: 'layers',
    tone: 'rose',
    about: 'Draw in the viewer. XNAT keeps the ROI collections, and the worklist checks for them.',
  },
  process: {
    label: 'Process',
    icon: 'orchestrator',
    tone: 'cyan',
    about: 'Run an XNAT container command on every session and follow the runs.',
  },
};
const KIND_LIST = Object.entries(KINDS) as [WorklistKind, KindInfo][];
const QUALITY: [string, string, Tone][] = [
  ['usable', 'Usable', 'emerald'],
  ['questionable', 'Questionable', 'amber'],
  ['unusable', 'Unusable', 'rose'],
];
const pname = (ctx: Ctx, id: string) => ctx.projects.find((p) => p.id === id)?.name ?? id;
/** The worklist's sessions the user can still read, looked up once per set of items. */
type Known = ReturnType<typeof useSessions>;
const nameOf = (w: { members: Member[] } | null, username: string | null | undefined) => {
  const m = w && w.members && w.members.find((x) => x.username === username);
  return (m && m.name) || username || undefined;
};
const youOr = (ctx: Ctx, w: { members: Member[] }, username: string | null | undefined) =>
  username === ctx.me.username ? 'you' : nameOf(w, username);
const errorText = (e: unknown) => (e instanceof Error ? e.message : String(e));
/** The full filter a saved worklist was made from: older ones may have kept only some fields. */
const fullFilter = (f: Partial<Filter> | null | undefined): Filter => ({ ...EMPTY_FILTER, ...f });

// How long a launch from here waits for its run to show in XNAT, which starts runs from a queue.
// A run that fails before it starts leaves none behind.
const STARTING_MS = 5 * 60 * 1000;
const RERUN = ['Failed', 'Cancelled', 'Did not start'];
/** A processing item's state: from its runs XNAT shows the reader, else from its last launch from
 this worklist, since XNAT shows a member only their own runs. */
function runState(me: string, it: Item, runs: Run[] | undefined): [string, Tone, RunPhase] {
  const run = summary(runs);
  if (run || !it.launchedBy) return RUN(run?.status);
  if (it.launchedBy !== me) return ['Launched', 'slate', 'final'];
  return Date.now() - Date.parse(it.launchedAt || '') < STARTING_MS
    ? ['Starting', 'indigo', 'live']
    : ['Did not start', 'rose', 'final'];
}
function status(w: LoadedWorklist, it: Item, runs: Run[] | undefined, me: string): [string, Tone] {
  if (w.kind === 'process') {
    const [l, t] = runState(me, it, runs);
    return [l, t];
  }
  if (it.state === 'skipped') return ['Skipped', 'amber'];
  if (it.state === 'todo') return ['To do', 'slate'];
  if (w.kind === 'qc')
    return it.qc && it.qc.verdict === 'fail' ? ['Failed QC', 'rose'] : ['Passed QC', 'emerald'];
  if (w.kind === 'annotate') return ['Annotated', 'emerald'];
  return ['Done', 'emerald'];
}
function progress(w: LoadedWorklist, runs: RunMap | null, me: string) {
  const done =
    w.kind === 'process'
      ? w.items.filter((i) => runState(me, i, runs?.get(i.id))[2] === 'final').length
      : w.items.filter((i) => i.state !== 'todo').length;
  return {
    done,
    total: w.items.length,
    pct: w.items.length ? Math.round((done / w.items.length) * 100) : 0,
  };
}
const Bar = ({ pct, label }: { pct: number; label: string }) => (
  <span
    className="progress"
    role="progressbar"
    aria-valuenow={pct}
    aria-valuemin={0}
    aria-valuemax={100}
    aria-label={label}
  >
    <i style={{ width: pct + '%' }} />
  </span>
);
const KindPill = ({ kind }: { kind: WorklistKind }) => {
  const k = KINDS[kind] || KINDS.review;
  return (
    <Pill tone={k.tone}>
      <Icon name={k.icon} size={13} />
      {k.label}
    </Pill>
  );
};
const normalize = (w: Worklist | LoadedWorklist): LoadedWorklist => ({
  ...w,
  items: w.items.map((i) => ({
    ...i,
    qc: w.kind === 'qc' && i.result && i.result.verdict ? i.result : null,
    found: (i.result && typeof i.result.found === 'number' && i.result.found) || 0,
  })),
});

/* ---------- runs from XNAT, for processing worklists ---------- */
/** A worklist's runs by session, newest first. */
type RunMap = Map<string, Run[]>;
function useRuns(ctx: Ctx, w: LoadedWorklist | null, known: Known) {
  const [runs, setRuns] = useState<RunMap | null>(null);
  const [error, setError] = useState<Error | null>(null);
  const [tick, setTick] = useState(0);
  const api = ctx.api;
  const projectKey =
    w && w.kind === 'process'
      ? [
          ...new Set(
            w.items
              .map((i) => {
                const s = known.map.get(i.id);
                return s ? xnatProject(s) : i.project;
              })
              .filter(Boolean),
          ),
        ]
          .slice(0, 20)
          .join()
      : '';
  const wrapperId = w?.command?.wrapperId;
  const launchedAt = w?.launchedAt;
  useEffect(() => {
    if (!projectKey || wrapperId == null) return;
    Promise.all(projectKey.split(',').map((p) => api.runs(p))).then((lists) => {
      const m: RunMap = new Map();
      for (const r of lists.flat())
        if (r.wrapperId === wrapperId) m.set(r.session, [...(m.get(r.session) || []), r]);
      for (const l of m.values()) l.sort((a, b) => (Number(b.id) || 0) - (Number(a.id) || 0));
      setRuns(m);
      setError(null);
    }, setError);
  }, [api, projectKey, wrapperId, tick, launchedAt]);
  const me = ctx.me.username;
  const live = !!runs && !!w && w.items.some((i) => runState(me, i, runs.get(i.id))[2] === 'live');
  const mode = api.mode;
  useEffect(() => {
    if (!live) return;
    const t = setTimeout(() => setTick((n) => n + 1), mode === 'sample' ? 2000 : 10000);
    return () => clearTimeout(t);
  }, [live, runs, mode]);
  return { runs, error, reload: () => setTick((n) => n + 1) };
}
type Runs = ReturnType<typeof useRuns>;

/* ---------- the task for each session ---------- */
type PickedCommand = Command & {
  where: string;
  level: CommandLevel;
  on: number;
  off: string[];
};
const asCommand = (c: PickedCommand | undefined): WorklistCommand | null =>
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
const sameCommand = (a: WorklistCommand | null, b: WorklistCommand | null) =>
  !!a && !!b && a.wrapperId === b.wrapperId && (a.level || 'session') === (b.level || 'session');
// The scan type that goes with a session type, as xnat:mrScanData with xnat:mrSessionData. XNAT
// lists a command made for scans only when asked about a scan type.
const scanType = (xsiType: string) =>
  /SessionData$/.test(xsiType) ? xsiType.replace(/SessionData$/, 'ScanData') : '';
function TaskPicker({
  ctx,
  sessions,
  kind,
  setKind,
  command,
  setCommand,
}: {
  ctx: Ctx;
  sessions: Session[];
  kind: WorklistKind;
  setKind: (kind: WorklistKind) => void;
  command: WorklistCommand | null;
  setCommand: (command: WorklistCommand | null) => void;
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
  const commands = useLoad<PickedCommand[] | null>(
    () =>
      kind !== 'process'
        ? Promise.resolve(null)
        : Promise.all(
            pairs.flatMap(([p, x]) =>
              (
                [
                  ['session', x],
                  ['scan', scanType(x)],
                ] as [CommandLevel, string][]
              )
                .filter(([, t]) => t)
                .map(([level, t]) =>
                  ctx.api.commands(p, t).then((l) => l.map((c) => ({ ...c, where: p, level }))),
                ),
            ),
          ).then((lists) => {
            const m = new Map<string, PickedCommand>();
            for (const c of lists.flat()) {
              if (!c.root) continue;
              const key = `${c.level}:${c.wrapperId}`;
              const cur = m.get(key) || { ...c, on: 0, off: [] };
              if (c.enabled) cur.on++;
              else if (!cur.off.includes(c.where)) cur.off.push(c.where);
              m.set(key, cur);
            }
            return [...m.values()].sort((a, b) => b.on - a.on || a.label.localeCompare(b.label));
          }),
    [kind, pairs.map((x) => x.join('|')).join()],
  );
  useEffect(() => {
    if (commands.data && !commands.data.some((c) => c.on && sameCommand(asCommand(c), command)))
      setCommand(asCommand(commands.data.find((c) => c.on)));
  }, [commands.data, command, setCommand]);
  return (
    <>
      <div>
        <span className="label">Task for each session</span>
        <div className="kinds" role="radiogroup" aria-label="Task for each session">
          {KIND_LIST.filter(([k]) => k !== 'process' || ctx.me.canLaunch || kind === 'process').map(
            ([k, v]) => (
              <label key={k} className={`radio-card${kind === k ? ' on' : ''}`}>
                <input
                  type="radio"
                  name="wl-kind"
                  checked={kind === k}
                  onChange={() => setKind(k)}
                />
                <span>
                  <b>
                    <Icon name={v.icon} size={14} /> {v.label}
                  </b>
                  <span>{v.about}</span>
                </span>
              </label>
            ),
          )}
        </div>
      </div>
      {kind === 'process' && (
        <div>
          <span className="label">XNAT command</span>
          {commands.loading && (
            <span className="muted">Looking up the commands enabled for these projects…</span>
          )}
          {commands.error && <Failed error={commands.error} />}
          {commands.data &&
            (commands.data.length ? (
              <div style={{ display: 'flex', flexDirection: 'column', gap: '6px' }}>
                {commands.data.map((c) => {
                  const on = sameCommand(asCommand(c), command);
                  return (
                    <label
                      key={`${c.level}:${c.wrapperId}`}
                      className={`radio-card${on ? ' on' : ''}`}
                    >
                      <input
                        type="radio"
                        name="wl-cmd"
                        disabled={!c.on}
                        checked={on}
                        onChange={() => setCommand(asCommand(c))}
                      />
                      <span>
                        <b>
                          {c.label}{' '}
                          <span
                            className="mono muted"
                            style={{ fontWeight: 400, fontSize: '12px' }}
                          >
                            {c.image}
                          </span>
                        </b>
                        <span>
                          {c.description.replace(/([^.!?])$/, '$1.')}
                          {c.level === 'scan'
                            ? ' Runs on the scans you choose in each session.'
                            : ''}
                          {c.off.length ? ` Not enabled in ${c.off.join(', ')}.` : ''}
                        </span>
                      </span>
                    </label>
                  );
                })}
              </div>
            ) : (
              <div className="note t-amber">
                <Icon name="alert" />
                No XNAT container command is enabled for these sessions. A project owner enables
                commands in the legacy view.
              </div>
            ))}
        </div>
      )}
    </>
  );
}

/* ---------- saving ---------- */
const WHERE: Record<ReturnType<Api['listsWhere']>, string> = {
  server: 'Only you see it until you share it.',
  browser: 'Saved in this browser.',
  sample: 'Sample data, saved in this browser.',
};
export function SaveWorklist({
  ctx,
  ids,
  total,
  ask,
  filter,
  onClose,
  onSaved,
}: {
  ctx: Ctx;
  ids: string[];
  /** How many sessions matched, where that is more than ``ids`` holds. */
  total?: number;
  ask: string;
  filter: Filter;
  onClose: () => void;
  onSaved?: () => void;
}) {
  const known = useSessions(ctx.api, ids);
  const sessions = useMemo(
    () => ids.map((id) => known.map.get(id)).filter((s): s is Session => !!s),
    [ids, known.map],
  );
  const summary = describeFilter(filter, ctx).join(' · ');
  const dated = `${ctx.me.username}_${iso(new Date()).slice(2).replace(/-/g, '')}`;
  const [name, setName] = useState(ask || dated);
  const [kind, setKind] = useState<WorklistKind>('review');
  const [command, setCommand] = useState<WorklistCommand | null>(null);
  const [busy, setBusy] = useState(false);
  const items = (known.loading ? ids : sessions.map((s) => s.id)).slice(0, MAX_ITEMS);
  const save = async () => {
    setBusy(true);
    try {
      const id = await ctx.worklists.create({
        name: name.trim() || dated,
        ask: ask || '',
        filter,
        kind,
        items: items.map((id) => ({ session: id })),
        command: kind === 'process' ? command : null,
      });
      onClose();
      if (onSaved) onSaved();
      ctx.nav({ view: 'worklist', worklist: id });
    } catch (e) {
      ctx.toast(errorText(e));
      setBusy(false);
    }
  };
  const matched = Math.max(total ?? 0, ids.length);
  const blocked = busy || known.loading || !items.length || (kind === 'process' && !command);
  return (
    <Modal
      title="New worklist"
      wide
      onClose={onClose}
      foot={
        <>
          <span className="muted" style={{ fontSize: '13px' }}>
            {WHERE[ctx.api.listsWhere()]}
            {' You can change the task later.'}
          </span>
          <span className="actions">
            <button className="btn" onClick={onClose}>
              Cancel
            </button>
            <button className="btn primary" disabled={blocked} onClick={save}>
              {'Save '}
              {fmt.plural(items.length, 'session')}
            </button>
          </span>
        </>
      }
    >
      <div>
        <label className="label" htmlFor="wl-name">
          Name
        </label>
        <div className="field">
          <input
            id="wl-name"
            autoFocus
            value={name}
            onChange={(ev) => setName(ev.target.value)}
            onKeyDown={(ev) => ev.key === 'Enter' && !blocked && save()}
          />
        </div>
      </div>
      <TaskPicker
        ctx={ctx}
        sessions={sessions.slice(0, MAX_ITEMS)}
        kind={kind}
        setKind={setKind}
        command={command}
        setCommand={setCommand}
      />
      {known.missing.length > 0 && (
        <div className="note t-slate">
          <Icon name="lock" />
          {fmt.plural(known.missing.length, 'session')}
          {known.missing.length === 1 ? ' is' : ' are'}
          {' no longer visible to you and will be left out.'}
        </div>
      )}
      {matched > MAX_ITEMS && (
        <div className="note t-amber">
          <Icon name="alert" />
          {'A worklist holds up to '}
          {fmt.num(MAX_ITEMS)}
          {' sessions. The first '}
          {fmt.num(MAX_ITEMS)}
          {' in the current order are saved.'}
        </div>
      )}
      {summary && (
        <p className="muted" style={{ margin: 0, fontSize: '13px' }}>
          {'Filters: '}
          {summary}
        </p>
      )}
    </Modal>
  );
}

// From the selection bar: start a worklist with the selected sessions, or add them to one you own.
// Adds sessions to a new worklist or one the user owns: from the selection bar, or from Find,
// which passes all its results (and the request and filters behind them) for a new worklist.
export function AddToWorklist({
  ctx,
  ids,
  total,
  ask,
  filter,
  onClose,
}: {
  ctx: Ctx;
  ids: string[];
  total?: number;
  ask?: string | null;
  filter?: Filter;
  onClose: () => void;
}) {
  const mine = ctx.worklists.all.filter((w) => w.role === 'owner');
  const [target, setTarget] = useState(mine.length ? mine[0].id : 'new');
  const [step, setStep] = useState<'pick' | 'new'>(mine.length ? 'pick' : 'new');
  const [busy, setBusy] = useState(false);
  if (step === 'new')
    return (
      <SaveWorklist
        ctx={ctx}
        ids={ids}
        total={total}
        ask={ask || ''}
        filter={filter || EMPTY_FILTER}
        onClose={onClose}
        onSaved={() => ctx.toggleSel(ids, false)}
      />
    );
  const go = async () => {
    if (target === 'new') {
      setStep('new');
      return;
    }
    setBusy(true);
    try {
      const r = await ctx.api.addItems(target, ids);
      const name = mine.find((x) => x.id === target)?.name;
      ctx.toast(
        r.added
          ? `Added ${fmt.plural(r.added, 'session')} to ${name}.`
          : `Those sessions are already in ${name}.`,
      );
      ctx.worklists.reload();
      ctx.toggleSel(ids, false);
      onClose();
      ctx.nav({ view: 'worklist', worklist: target });
    } catch (e) {
      ctx.toast(errorText(e));
      setBusy(false);
    }
  };
  return (
    <Modal
      title={`Add ${fmt.plural(ids.length, 'session')} to a worklist`}
      onClose={onClose}
      foot={
        <>
          <span className="muted" style={{ fontSize: '13px' }}>
            Sessions already in the worklist are skipped.
          </span>
          <span className="actions">
            <button className="btn" onClick={onClose}>
              Cancel
            </button>
            <button className="btn primary" disabled={busy} onClick={go}>
              {target === 'new' ? 'Next' : 'Add'}
            </button>
          </span>
        </>
      }
    >
      <div
        style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}
        role="radiogroup"
        aria-label="Worklist"
      >
        <label className={`radio-card${target === 'new' ? ' on' : ''}`}>
          <input
            type="radio"
            name="wl-target"
            checked={target === 'new'}
            onChange={() => setTarget('new')}
          />
          <span>
            <b>
              <Icon name="plus" size={14} />
              {' New worklist'}
            </b>
            <span>Choose a name and a task for these sessions.</span>
          </span>
        </label>
        {mine.map((w) => {
          const k = KINDS[w.kind] || KINDS.review;
          return (
            <label key={w.id} className={`radio-card${target === w.id ? ' on' : ''}`}>
              <input
                type="radio"
                name="wl-target"
                checked={target === w.id}
                onChange={() => setTarget(w.id)}
              />
              <span>
                <b>
                  <Icon name={k.icon} size={14} /> {w.name}
                </b>
                <span>
                  {k.label}
                  {' · '}
                  {fmt.plural(w.counts.total, 'session')}
                  {w.people > 1
                    ? ` · shared with ${fmt.plural(w.people - 1, 'person', 'people')}`
                    : ''}
                </span>
              </span>
            </label>
          );
        })}
      </div>
      {!mine.length && (
        <p className="muted" style={{ margin: 0, fontSize: '13px' }}>
          You don't own any worklists yet. Worklists shared with you as a reader can't take new
          sessions.
        </p>
      )}
    </Modal>
  );
}

function ChangeTask({
  ctx,
  wl,
  known,
  onClose,
}: {
  ctx: Ctx;
  wl: OpenWorklist;
  known: Known;
  onClose: () => void;
}) {
  const w = wl.w;
  const sessions = useMemo(
    () => w.items.map((i) => known.map.get(i.id)).filter((s): s is Session => !!s),
    [w.items, known.map],
  );
  const was = w.kind || 'review';
  const [kind, setKind] = useState<WorklistKind>(was);
  const [command, setCommand] = useState<WorklistCommand | null>(w.command || null);
  const started = w.items.filter((i) => i.state !== 'todo').length;
  const unchanged = kind === was && (kind !== 'process' || sameCommand(command, w.command || null));
  const blocked = unchanged || (kind === 'process' && !command);
  const save = async () => {
    if (
      await wl.update(
        { kind, command: kind === 'process' ? command : null },
        `Task changed to ${KINDS[kind].label}.`,
      )
    )
      onClose();
  };
  return (
    <Modal
      title="Change task"
      wide
      onClose={onClose}
      foot={
        <>
          <span className="muted" style={{ fontSize: '13px' }}>
            {kind !== was && started
              ? `Clears the progress on ${fmt.plural(started, 'session')}${w.members.length > 1 ? ', for everyone' : ''}.`
              : ''}
          </span>
          <span className="actions">
            <button className="btn" onClick={onClose}>
              Cancel
            </button>
            <button className="btn primary" disabled={blocked} onClick={save}>
              Change task
            </button>
          </span>
        </>
      }
    >
      <TaskPicker
        ctx={ctx}
        sessions={sessions}
        kind={kind}
        setKind={setKind}
        command={command}
        setCommand={setCommand}
      />
    </Modal>
  );
}

/* ---------- sharing ---------- */
function ShareModal({ ctx, wl, onClose }: { ctx: Ctx; wl: OpenWorklist; onClose: () => void }) {
  const w = wl.w;
  const owner = w.role === 'owner';
  const [q, setQ] = useState('');
  const [role, setRole] = useState<Member['role']>('reader');
  const [found, setFound] = useState<Person[]>([]);
  const api = ctx.api;
  useEffect(() => {
    if (!q.trim()) return undefined;
    const t = setTimeout(() => api.findPeople(q).then(setFound, () => setFound([])), 200);
    return () => clearTimeout(t);
  }, [q, api]);
  const query = (value: string) => {
    setQ(value);
    if (!value.trim()) setFound([]);
  };
  const add = (username: string | null) => {
    const u = (username || q).trim();
    if (!u) return;
    query('');
    wl.share(u, role);
  };
  const leave = async () => {
    if (
      confirm(`Leave “${w.name}”? Your sessions in it go back to unassigned.`) &&
      (await wl.unshare(ctx.me.username))
    ) {
      onClose();
      ctx.nav({});
    }
  };
  const owners = w.members.filter((m) => m.role === 'owner').length;
  const suggestions = found.filter((p) => !w.members.some((m) => m.username === p.username));
  return (
    <Modal
      title="Share"
      onClose={onClose}
      foot={
        <>
          <span className="muted" style={{ fontSize: '13px' }}>
            Each person sees only the sessions their own XNAT access shows.
          </span>
          <span className="actions">
            <button className="btn primary" onClick={onClose}>
              Done
            </button>
          </span>
        </>
      }
    >
      {owner && (
        <>
          <div className="share-add">
            <div className="field" style={{ flex: 1, minWidth: '200px' }}>
              <label className="sr" htmlFor="share-q">
                Add people
              </label>
              <input
                id="share-q"
                autoFocus
                autoComplete="off"
                placeholder="Add people by name or username"
                value={q}
                onChange={(ev) => query(ev.target.value)}
                onKeyDown={(ev) => {
                  if (ev.key === 'Enter')
                    add(suggestions.length === 1 ? suggestions[0].username : null);
                }}
              />
            </div>
            <select
              className="select"
              aria-label="Role"
              value={role}
              onChange={(ev) => setRole(ev.target.value as Member['role'])}
            >
              <option value="reader">Reader</option>
              <option value="owner">Owner</option>
            </select>
            <button
              className="btn"
              disabled={!q.trim()}
              onClick={() => add(suggestions.length === 1 ? suggestions[0].username : null)}
            >
              Add
            </button>
          </div>
          {q.trim() && (
            <div className="suggest" role="listbox" aria-label="People">
              {suggestions.map((p) => (
                <button
                  key={p.username}
                  className="li"
                  role="option"
                  onClick={() => add(p.username)}
                >
                  <Avatar name={p.name || p.username} />
                  <span className="row-main">
                    <span style={{ fontWeight: 600 }}>{p.name || p.username}</span>
                    <span className="row-l2">{p.username}</span>
                  </span>
                </button>
              ))}
              {!suggestions.length && (
                <p className="muted" style={{ margin: 0, fontSize: '13px' }}>
                  No one by that name has opened Data Explorer yet. Add “{q.trim()}” as a username
                  and the worklist appears when they sign in.
                </p>
              )}
            </div>
          )}
        </>
      )}
      <div className="list" aria-label="People with access">
        {w.members.map((m) => (
          <div key={m.username} className="li">
            <Avatar name={m.name || m.username} accent={m.username === ctx.me.username} />
            <span className="row-main">
              <span style={{ fontWeight: 600 }}>
                {m.name || m.username}
                {m.username === ctx.me.username && (
                  <>
                    {' '}
                    <span className="muted" style={{ fontWeight: 400 }}>
                      (you)
                    </span>
                  </>
                )}
              </span>
              <span className="row-l2">{m.username}</span>
            </span>
            {owner && !(m.role === 'owner' && owners === 1) ? (
              <select
                className="select sm"
                aria-label={`Role for ${m.username}`}
                value={m.role}
                onChange={(ev) => wl.share(m.username, ev.target.value as Member['role'])}
              >
                <option value="reader">Reader</option>
                <option value="owner">Owner</option>
              </select>
            ) : (
              <span className="muted" style={{ fontSize: '13px' }}>
                {m.role === 'owner' ? 'Owner' : 'Reader'}
              </span>
            )}
            {m.username === ctx.me.username
              ? !(m.role === 'owner' && owners === 1) && (
                  <button className="btn sm" onClick={leave}>
                    Leave
                  </button>
                )
              : owner && (
                  <button
                    className="btn ghost icon"
                    aria-label={`Remove ${m.username}`}
                    title="Remove"
                    onClick={() => wl.unshare(m.username)}
                  >
                    <Icon name="x" size={16} />
                  </button>
                )}
          </div>
        ))}
      </div>
      <p className="muted" style={{ margin: 0, fontSize: '13px' }}>
        Readers take sessions and work them. Owners also share, assign and change the task.
      </p>
    </Modal>
  );
}

/* ---------- home cards ---------- */
function MoveLocal({ ctx }: { ctx: Ctx }) {
  const [legacy, setLegacy] = useState<StoredWorklist[]>(() =>
    ctx.api.listsWhere() === 'server' ? legacyWorklists() : [],
  );
  const [busy, setBusy] = useState(false);
  if (!legacy.length) return null;
  const move = async () => {
    setBusy(true);
    const moved: string[] = [];
    for (const w of legacy) {
      let seen: Set<string>;
      try {
        seen = new Set((await ctx.api.lookup(w.items.map((i) => i.id))).map((s) => s.id));
      } catch (e) {
        ctx.toast(`${w.name}: ${errorText(e)}`);
        continue;
      }
      const items = w.items
        .filter((i) => seen.has(i.id))
        .slice(0, MAX_ITEMS)
        .map((i: LegacyItem) => ({
          session: i.id,
          state: i.state || 'todo',
          result: i.qc || (i.found ? { found: i.found } : null),
        }));
      if (!items.length) {
        moved.push(w.id);
        continue;
      }
      try {
        await ctx.api.createList({
          name: w.name,
          kind: w.kind || 'review',
          command: w.command || null,
          ask: w.ask || '',
          filter: w.filter || {},
          items,
        });
        moved.push(w.id);
      } catch (e) {
        ctx.toast(`${w.name}: ${errorText(e)}`);
      }
    }
    dropLegacyWorklists(moved);
    setLegacy(legacyWorklists());
    setBusy(false);
    ctx.worklists.reload();
    if (moved.length)
      ctx.toast(`Moved ${fmt.plural(moved.length, 'worklist')}. You can share them now.`);
  };
  return (
    <div className="note t-indigo" style={{ alignItems: 'center' }}>
      <Icon name="report" />
      <span style={{ flex: 1 }}>
        {fmt.plural(legacy.length, 'worklist')} {legacy.length === 1 ? 'is' : 'are'}
        {' saved only in this browser. Move '}
        {legacy.length === 1 ? 'it' : 'them'}
        {' to Data Explorer to share and keep '}
        {legacy.length === 1 ? 'it' : 'them'}.
      </span>
      <button className="btn sm" disabled={busy} onClick={move}>
        {busy ? 'Moving…' : 'Move'}
      </button>
    </div>
  );
}

export const WORKLIST_HOW =
  'Select sessions in a project or in Find results, then choose Add to worklist.';

/** Every session is done or skipped. Processing runs live in XNAT, so a processing list never is. */
const complete = (w: WorklistSummary) =>
  w.kind !== 'process' && w.counts.total > 0 && w.counts.todo === 0;
const CompletePill = () => <Pill tone="emerald">Complete</Pill>;

/** The header's menu of every worklist, the ones past the home page's first nine too. */
export function WorklistsButton({ ctx }: { ctx: Ctx }) {
  const lists = ctx.worklists.all;
  return (
    <MenuButton
      label="Worklists"
      cls="btn"
      width={300}
      head={lists.length ? undefined : `No worklists yet. ${WORKLIST_HOW}`}
      items={lists.map((w) => ({
        label: `${w.name} · ${fmt.plural(w.counts.total, 'session')}`,
        icon: (KINDS[w.kind] || KINDS.review).icon,
        badge: complete(w) && <CompletePill />,
        onSelect: () => ctx.nav({ view: 'worklist', worklist: w.id }),
      }))}
    >
      <Icon name="report" />
      <span className="tl">Worklists</span>
    </MenuButton>
  );
}

export function WorklistCards({ ctx }: { ctx: Ctx }) {
  const lists = ctx.worklists.all;
  const move = <MoveLocal ctx={ctx} />;
  if (!lists.length)
    return (
      <section className="sec">
        <div className="sec-h">
          <div>
            <h2>Worklists</h2>
            <span className="sub">None yet</span>
          </div>
        </div>
        {move}
        <p className="muted" style={{ margin: 0, fontSize: '13px' }}>
          {WORKLIST_HOW}
        </p>
      </section>
    );
  const mine = lists.reduce((n, w) => n + w.counts.mine, 0);
  const shown = [...lists].sort((a, b) => +complete(a) - +complete(b)).slice(0, 9);
  return (
    <section className="sec">
      <div className="sec-h">
        <div>
          <h2>Worklists</h2>
          <span className="sub">
            {mine
              ? `${fmt.plural(mine, 'session')} assigned to you`
              : ctx.api.listsWhere() === 'browser'
                ? 'Saved in this browser'
                : 'Yours and shared with you'}
          </span>
        </div>
      </div>
      {move}
      <div className="grid3">
        {shown.map((w) => {
          const k = KINDS[w.kind] || KINDS.review;
          const c = w.counts;
          const fin = c.done + c.skipped;
          const pct = c.total ? Math.round((fin / c.total) * 100) : 0;
          const from =
            w.createdBy === ctx.me.username
              ? w.people > 1
                ? `Shared with ${fmt.plural(w.people - 1, 'person', 'people')}`
                : 'Only you'
              : `From ${w.createdByName || w.createdBy}`;
          return (
            <button
              key={w.id}
              className={`card t-${k.tone}`}
              onClick={() => ctx.nav({ view: 'worklist', worklist: w.id })}
            >
              <Tile tone={k.tone} icon={k.icon} />
              <span className="card-body" style={{ minWidth: 0, flex: 1 }}>
                <span className="card-title trunc">{w.name}</span>
                {w.kind === 'process' ? (
                  <span className="stats">
                    <span>{w.command ? w.command.label : 'No command'}</span>
                    <span>
                      {w.launchedAt ? 'Launched ' + fmt.rel(when(w.launchedAt)) : 'Not launched'}
                    </span>
                  </span>
                ) : (
                  <span className="stats" style={{ alignItems: 'center' }}>
                    <Bar pct={pct} label={`${fin} of ${c.total} done`} />
                    <span className="num">
                      {fin}
                      {' / '}
                      {fmt.num(c.total)}
                    </span>
                    {c.mine > 0 && (
                      <Pill tone="indigo">
                        {c.mine}
                        {' yours'}
                      </Pill>
                    )}
                    {complete(w) && <CompletePill />}
                  </span>
                )}
                <p>
                  {k.label}
                  {' · '}
                  {fmt.plural(c.total, 'session')}
                  {' · '}
                  {from}
                </p>
              </span>
            </button>
          );
        })}
      </div>
    </section>
  );
}

/* ---------- one worklist, kept fresh while others work it ---------- */
function useWorklist(ctx: Ctx, id: string) {
  const [state, setState] = useState<{ id: string; w: LoadedWorklist | null; error: Error | null }>(
    {
      id,
      w: null,
      error: null,
    },
  );
  const api = ctx.api;
  const load = useCallback(
    () =>
      api.list(id).then(
        (x) => setState({ id, w: normalize(x), error: null }),
        (e: Error) => setState((s) => ({ id, w: s.id === id ? s.w : null, error: e })),
      ),
    [api, id],
  );
  useEffect(() => {
    load();
  }, [load]);
  useEffect(() => {
    if (api.listsWhere() !== 'server') return undefined;
    const t = setInterval(() => {
      if (document.visibilityState === 'visible') load();
    }, 15000);
    return () => clearInterval(t);
  }, [api, load]);
  const w = state.id === id ? state.w : null;
  const error = state.id === id ? state.error : null;
  // Every write reloads the worklist and the home cards. A failed write says why and returns null.
  const act = async <T,>(call: () => Promise<T>, message?: string) => {
    try {
      const r = await call();
      load();
      ctx.worklists.reload();
      if (message) ctx.toast(message);
      return r || true;
    } catch (e) {
      ctx.toast(errorText(e));
      load();
      return null;
    }
  };
  return {
    w,
    error,
    reload: load,
    setItem: (sid: string, body: ItemBody) => {
      setState((s) =>
        s.id === id && s.w
          ? {
              ...s,
              w: normalize({
                ...s.w,
                items: s.w.items.map((i) =>
                  i.id !== sid
                    ? i
                    : {
                        ...i,
                        ...body,
                        ...(body.state !== 'todo'
                          ? { doneBy: ctx.me.username, assignee: i.assignee || ctx.me.username }
                          : { doneBy: null }),
                      },
                ),
              }),
            }
          : s,
      );
      return act(() => ctx.api.setItem(id, sid, body));
    },
    update: (patch: WorklistPatch, message?: string) =>
      act(() => ctx.api.updateList(id, patch), message),
    assign: (body: Parameters<Api['assign']>[1], message?: string) =>
      act(() => ctx.api.assign(id, body), message),
    share: (who: string, role: Member['role']) => act(() => ctx.api.share(id, who, role)),
    unshare: (who: string) => act(() => ctx.api.unshare(id, who)),
    remove: () => act(() => ctx.api.deleteList(id)),
    next: (after: string | null) =>
      ctx.api.next(id, after).catch((e: unknown) => {
        ctx.toast(errorText(e));
        return null;
      }),
  };
}
type WorklistHandle = ReturnType<typeof useWorklist>;
type OpenWorklist = WorklistHandle & { w: LoadedWorklist };
const isOpen = (wl: WorklistHandle): wl is OpenWorklist => !!wl.w;

export function WorklistPage({ ctx }: { ctx: Ctx }) {
  const wl = useWorklist(ctx, ctx.route.worklist ?? '');
  const ids = useMemo(() => (wl.w ? wl.w.items.map((i) => i.id) : []), [wl.w]);
  const known = useSessions(ctx.api, ids);
  const runs = useRuns(ctx, wl.w, known);
  if (wl.error)
    return (
      <div className="page">
        <div className="wrap">
          <div className="empty">
            <Tile tone="slate" icon="report" />
            <p>{wl.error.message}</p>
            <button className="btn" onClick={() => ctx.nav({})}>
              Back to Data Explorer
            </button>
          </div>
        </div>
      </div>
    );
  if (!isOpen(wl))
    return (
      <div className="page">
        <div className="wrap">
          <Loading what="the worklist" />
        </div>
      </div>
    );
  return ctx.route.session ? (
    <Runner ctx={ctx} wl={wl} runs={runs} known={known} />
  ) : (
    <div className="page">
      <Overview ctx={ctx} wl={wl} runs={runs} known={known} />
    </div>
  );
}

function csv(rows: unknown[][]) {
  return rows
    .map((r) =>
      r
        .map((v) => {
          const s = String(v == null ? '' : v);
          return /[",\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
        })
        .join(','),
    )
    .join('\n');
}
function saveFile(name: string, text: string, toast: (text: string) => void) {
  try {
    const a = document.createElement('a');
    a.href = URL.createObjectURL(new Blob([text], { type: 'text/csv' }));
    a.download = name;
    document.body.appendChild(a);
    a.click();
    a.remove();
  } catch {
    toast('This browser blocked the download.');
  }
}

// Takes the reader's next session (their own first, then unassigned) and opens it.
async function takeNext(ctx: Ctx, wl: OpenWorklist, after: string | null, still = () => true) {
  const sid = await wl.next(after);
  if (!still()) return;
  if (sid) {
    ctx.nav({ view: 'worklist', worklist: wl.w.id, session: sid });
    wl.reload();
    return;
  }
  ctx.toast(
    after
      ? 'That was your last session in this worklist.'
      : 'Nothing is left for you in this worklist.',
  );
  if (after) ctx.nav({ view: 'worklist', worklist: wl.w.id });
}

type Show = 'all' | 'mine' | 'open' | 'done';
const SHOW: [Show, string][] = [
  ['all', 'All'],
  ['mine', 'Yours'],
  ['open', 'Unassigned'],
  ['done', 'Done'],
];
function Overview({
  ctx,
  wl,
  runs,
  known,
}: {
  ctx: Ctx;
  wl: OpenWorklist;
  runs: Runs;
  known: Known;
}) {
  const w = wl.w;
  const me = ctx.me.username;
  const owner = w.role === 'owner';
  const shared = ctx.api.listsWhere() !== 'browser';
  const p = progress(w, runs.runs, ctx.me.username);
  const go = (id: string) => ctx.nav({ view: 'worklist', worklist: w.id, session: id });
  const [checking, setChecking] = useState<{ done: number; total: number } | null>(null);
  const [launching, setLaunching] = useState<Session[] | null>(null);
  const [cancelling, setCancelling] = useState(false);
  const [modal, setModal] = useState<'share' | 'task' | null>(null);
  const [show, setShow] = useState<Show>('all');
  const [picked, setPicked] = useState<Set<string>>(() => new Set());
  const k = KINDS[w.kind] || KINDS.review;
  const runMap = runs.runs;
  const onScans = w.command?.level === 'scan';
  const goneIds = new Set(known.missing);
  const stateOf = (i: Item) => runState(me, i, runMap?.get(i.id));
  const notRun =
    w.kind === 'process' && runMap
      ? w.items.filter((i) => known.map.has(i.id) && stateOf(i)[0] === 'Not run')
      : [];
  const failed =
    w.kind === 'process' && runMap
      ? w.items.filter((i) => known.map.has(i.id) && RERUN.includes(stateOf(i)[0]))
      : [];
  const ended = new Set(
    failed.map((i) => (stateOf(i)[0] === 'Cancelled' ? 'cancelled' : 'failed')),
  );
  const toLaunch = notRun.length ? notRun : failed;
  // A scan command reruns only the scans whose last run did not finish.
  const failedScans = (ids: string[]) =>
    Object.fromEntries(
      ids
        .map((id) => [
          id,
          latest(runMap?.get(id))
            .filter((r) => unfinished(r.status) && r.scan)
            .map((r) => r.scan!),
        ])
        .filter(([, scans]) => scans.length),
    );
  const running =
    w.kind === 'process' && runMap
      ? w.items.flatMap((i) => {
          const s = known.map.get(i.id);
          return s
            ? latest(runMap.get(i.id))
                .filter(isLive)
                .map((run) => ({ project: xnatProject(s), run }))
            : [];
        })
      : [];
  const cancelAll = async () => {
    if (!confirm(`Cancel ${fmt.plural(running.length, 'run')}? XNAT stops each one.`)) return;
    setCancelling(true);
    const got = await cancelRuns(ctx, running);
    setCancelling(false);
    ctx.toast(
      `Cancelled ${fmt.plural(got.done, 'run')}.${got.refused ? ` XNAT did not let you cancel ${got.refused}: ${got.reason}` : ''}`,
    );
    runs.reload();
  };
  const counts = (list: string[]) => {
    const m: Record<string, number> = {};
    for (const x of list) m[x] = (m[x] || 0) + 1;
    return m;
  };
  const tally =
    w.kind === 'process'
      ? counts(w.items.map((i) => stateOf(i)[0]))
      : counts(w.items.map((i) => status(w, i, undefined, me)[0]));
  const todo = w.items.filter((i) => i.state === 'todo');
  const n: Record<Show, number> = {
    all: w.items.length,
    mine: todo.filter((i) => i.assignee === me).length,
    open: todo.filter((i) => !i.assignee).length,
    done: w.items.length - todo.length,
  };
  const rows = w.items
    .map((it, i) => [it, i] as const)
    .filter(([it]) =>
      show === 'mine'
        ? it.state === 'todo' && it.assignee === me
        : show === 'open'
          ? it.state === 'todo' && !it.assignee
          : show === 'done'
            ? it.state !== 'todo'
            : true,
    );
  const pickable = rows.filter(([it]) => it.state === 'todo').map(([it]) => it.id);
  const togglePick = (id: string) =>
    setPicked((s) => {
      const x = new Set(s);
      if (x.has(id)) x.delete(id);
      else x.add(id);
      return x;
    });
  const readers = w.members.filter((m) => m.role === 'reader').length;
  const multi = w.members.length > 1;

  const checkAnnotations = async () => {
    const list = w.items.filter(
      (i) =>
        i.state === 'todo' && known.map.has(i.id) && (!i.assignee || i.assignee === me || owner),
    );
    let found = 0;
    setChecking({ done: 0, total: list.length });
    for (let i = 0; i < list.length; i += 4) {
      await Promise.all(
        list.slice(i, i + 4).map(async (it) => {
          ctx.api.refresh(it.id);
          const x = await ctx.api.extras(it.id).catch(() => null);
          const c = x ? x.assessors.filter((a) => a.roi).length : 0;
          if (
            c &&
            (await ctx.api
              .setItem(w.id, it.id, { state: 'done', result: { found: c } })
              .catch(() => null))
          )
            found++;
        }),
      );
      setChecking({ done: Math.min(i + 4, list.length), total: list.length });
    }
    setChecking(null);
    wl.reload();
    ctx.worklists.reload();
    ctx.toast(
      found
        ? `Found annotations on ${fmt.plural(found, 'session')}.`
        : 'No new annotations in XNAT.',
    );
  };
  const launch = () =>
    setLaunching(
      toLaunch
        .map((i) => known.map.get(i.id))
        .filter((s): s is Session => !!s)
        .slice(0, 200),
    );
  const launched = (r: Launched) => {
    setLaunching(null);
    wl.update({ launched: true, count: r.launched, sessions: r.sessions });
    ctx.toast(
      `Launched ${fmt.plural(r.launched, 'run')}${r.failed ? `. ${r.failed} did not start: ${r.messages[0] || 'see XNAT'}` : '.'}`,
    );
    runs.reload();
  };
  const assign = async (assignee: string | null) => {
    const sessions = [...picked];
    if (
      await wl.assign(
        { sessions, assignee },
        assignee
          ? `Assigned ${fmt.plural(sessions.length, 'session')} to ${youOr(ctx, w, assignee)}.`
          : `Unassigned ${fmt.plural(sessions.length, 'session')}.`,
      )
    )
      setPicked(new Set());
  };
  const remove = async () => {
    if (
      confirm(
        `Delete the worklist “${w.name}”${multi ? ' for everyone it is shared with' : ''}?`,
      ) &&
      (await wl.remove())
    )
      ctx.nav({});
  };
  const exportQc = () =>
    saveFile(
      `${w.name.replace(/[^\w.-]+/g, '_')}-qc.csv`,
      csv([
        [
          'position',
          'session',
          'project',
          'subject',
          'exam_date',
          'accession',
          'verdict',
          'scan_ratings',
          'note',
          'rated_by',
          'rated_at',
        ],
        ...w.items.map((it, i) => {
          const s: Partial<Session> = known.map.get(it.id) || {};
          const q: QcResult = it.qc || {};
          return [
            i + 1,
            s.label || it.id,
            s.xnatProject || s.project,
            s.subjectLabel,
            s.date,
            s.accession,
            it.state === 'skipped' ? 'skipped' : q.verdict || '',
            Object.entries(q.scans || {})
              .map(([id, v]) => `${id}:${v}`)
              .join(' '),
            q.note || '',
            it.doneBy || '',
            it.doneAt || q.at || '',
          ];
        }),
      ]),
      ctx.toast,
    );
  const lede = [
    w.ask && `From “${w.ask}”.`,
    `${fmt.plural(w.items.length, 'session')}, created ${w.createdBy === me ? '' : `by ${nameOf(w, w.createdBy)} `}${fmt.rel(w.created)}.`,
  ]
    .filter(Boolean)
    .join(' ');
  const canWork = n.mine + n.open > 0;
  const filters = describeFilter(fullFilter(w.filter), ctx);

  return (
    <div className="wrap" style={{ gap: '24px' }}>
      <header className="head-row">
        <div style={{ minWidth: 0 }}>
          <div className="chips" style={{ marginBottom: '8px' }}>
            <KindPill kind={w.kind} />
            {multi && (
              <Pill tone="slate">
                <Icon name="users" size={13} />
                {'Shared · '}
                {owner ? 'owner' : 'reader'}
              </Pill>
            )}
          </div>
          <h1 className="h1">{w.name}</h1>
          <p className="lede">{lede}</p>
        </div>
        <div className="actions">
          {shared && (
            <button className="btn" onClick={() => setModal('share')}>
              <span className="faces">
                {w.members.slice(0, 3).map((m) => (
                  <Avatar key={m.username} name={m.name || m.username} />
                ))}
              </span>
              {owner ? 'Share' : 'People'}
            </button>
          )}
          {owner && (
            <button className="btn" onClick={() => setModal('task')}>
              <Icon name={k.icon} />
              Change task
            </button>
          )}
          {ctx.me.showDownloads && (
            <button className="btn" onClick={() => ctx.openDownload(w.items.map((i) => i.id))}>
              <Icon name="download" />
              Download
            </button>
          )}
          {w.kind === 'qc' && (
            <button className="btn" onClick={exportQc}>
              <Icon name="report" />
              Export QC
            </button>
          )}
          {(w.ask || filters.length > 0) && (
            <button
              className="btn"
              onClick={() => ctx.nav({ view: 'find', filter: fullFilter(w.filter), ask: w.ask })}
            >
              <Icon name="search" />
              Find matching sessions
            </button>
          )}
          {owner && (
            <button className="btn" onClick={remove}>
              Delete
            </button>
          )}
          {w.kind !== 'process' && canWork && (
            <button className="btn primary" onClick={() => takeNext(ctx, wl, null)}>
              {p.done ? 'Continue' : 'Start'}
              <Icon name="arrow" />
            </button>
          )}
        </div>
      </header>
      {w.kind === 'process' ? (
        <div className="panel task">
          <Tile tone="cyan" icon="orchestrator" />
          <div style={{ flex: 1, minWidth: 0 }}>
            <h3 style={{ margin: 0 }}>
              {w.command ? w.command.label : 'No command chosen'}{' '}
              {w.command && (
                <span className="mono muted" style={{ fontWeight: 400, fontSize: '12px' }}>
                  {w.command.image}
                </span>
              )}
            </h3>
            <p className="muted" style={{ margin: '4px 0 0', fontSize: '13.5px' }}>
              {w.command && (w.command.description || '').replace(/([^.!?])$/, '$1.')}
              {
                " XNAT shows you the runs you launched and, in projects you own, everyone's. Their output appears under each session's Files."
              }
            </p>
            <div className="stats" style={{ marginTop: '10px', alignItems: 'center' }}>
              <Bar pct={p.pct} label={`${p.done} of ${p.total} finished`} />
              {Object.entries(tally).map(([l, c]) => (
                <span key={l} className="num">
                  {l} {fmt.num(c)}
                </span>
              ))}
            </div>
          </div>
          <div className="actions">
            {runs.error && (
              <span className="muted" style={{ fontSize: '13px' }}>
                {runs.error.message}
              </span>
            )}
            <button className="btn" onClick={runs.reload}>
              Refresh
            </button>
            {ctx.me.canLaunch && running.length > 0 && (
              <button className="btn" disabled={cancelling} onClick={cancelAll}>
                {cancelling ? 'Cancelling…' : `Cancel ${fmt.num(running.length)} running`}
              </button>
            )}
            {ctx.me.canLaunch ? (
              (toLaunch.length > 0 || !runs.runs) && (
                <button
                  className="btn primary"
                  disabled={!w.command || !runs.runs || !!launching}
                  onClick={launch}
                >
                  {notRun.length || !runs.runs
                    ? `Launch on ${fmt.plural(Math.min(notRun.length, 200), 'session')}`
                    : `Rerun ${fmt.num(Math.min(failed.length, 200))} ${ended.size > 1 ? 'failed or cancelled' : ended.has('cancelled') ? 'cancelled' : 'failed'}`}
                </button>
              )
            ) : (
              <span className="note t-slate" style={{ maxWidth: '34ch' }}>
                <Icon name="lock" />
                Launching is turned off for Data Explorer here. An administrator turns it on in the
                chart.
              </span>
            )}
          </div>
        </div>
      ) : (
        <div
          className="panel"
          style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: '12px 24px' }}
        >
          <Bar pct={p.pct} label={`${p.done} of ${p.total} done`} />
          <span className="num">
            <b>{fmt.num(p.done)}</b>
            {' of '}
            {fmt.num(p.total)}
            {' done'}
          </span>
          {Object.entries(tally)
            .filter(([l]) => l !== 'To do')
            .map(([l, c]) => (
              <span key={l} className="muted num">
                {l} {fmt.num(c)}
              </span>
            ))}
          <span className="actions" style={{ marginLeft: 'auto' }}>
            {owner && multi && n.open > 0 && (
              <button
                className="btn sm"
                onClick={() =>
                  wl.assign(
                    { split: true },
                    `Split ${fmt.plural(n.open, 'session')} among ${readers ? 'the readers' : 'everyone'}.`,
                  )
                }
              >
                <Icon name="users" />
                {'Split '}
                {fmt.num(n.open)}
                {' unassigned among '}
                {readers ? fmt.plural(readers, 'reader') : 'everyone'}
              </button>
            )}
            {w.kind === 'annotate' && (
              <button className="btn sm" disabled={!!checking} onClick={checkAnnotations}>
                {checking
                  ? `Checked ${checking.done} of ${checking.total}…`
                  : 'Check XNAT for annotations'}
              </button>
            )}
          </span>
        </div>
      )}
      {filters.length > 0 && (
        <p className="muted" style={{ margin: '-12px 0 0', fontSize: '13px' }}>
          {'Filters: '}
          {filters.join(' · ')}
        </p>
      )}
      {known.missing.length > 0 && (
        <div className="note t-slate">
          <Icon name="lock" />
          {fmt.plural(known.missing.length, 'session')}
          {' in this worklist '}
          {known.missing.length === 1 ? 'is' : 'are'}
          {' no longer visible to you. '}
          {known.missing.length === 1 ? 'It was' : 'They were'}
          {" deleted, or moved to a project you can't open, so "}
          {known.missing.length === 1 ? 'it shows' : 'they show'}
          {' by ID only.'}
        </div>
      )}
      {known.error && <Failed error={known.error} />}
      {w.hidden > 0 && (
        <div className="note t-slate">
          <Icon name="lock" />
          {fmt.plural(w.hidden, 'more session')}
          {' in this worklist '}
          {w.hidden === 1 ? 'is' : 'are'}
          {" in XNAT projects you can't open, so "}
          {w.hidden === 1 ? 'it is' : 'they are'}
          {' left out here.'}
        </div>
      )}
      <div className="wl-tools">
        {(multi || n.mine > 0 || show !== 'all') && (
          <div className="seg" role="tablist" aria-label="Show">
            {SHOW.map(([key, label]) => (
              <button
                key={key}
                role="tab"
                aria-selected={show === key}
                className={show === key ? 'on' : ''}
                onClick={() => {
                  setShow(key);
                  setPicked(new Set());
                }}
              >
                {label} <span className="muted num">{fmt.num(n[key])}</span>
              </button>
            ))}
          </div>
        )}
        {owner && picked.size > 0 && (
          <div className="assign-bar" role="toolbar" aria-label="Assign">
            <span className="num">
              <b>{fmt.num(picked.size)}</b>
              {' selected'}
            </span>
            <select
              className="btn sm"
              aria-label="Assign to"
              value=""
              onChange={(ev) => {
                if (ev.target.value) assign(ev.target.value);
              }}
            >
              <option value="">Assign to…</option>
              {w.members.map((m) => (
                <option key={m.username} value={m.username}>
                  {m.username === me ? 'You' : m.name || m.username}
                </option>
              ))}
            </select>
            <button className="btn sm" onClick={() => assign(null)}>
              Unassign
            </button>
            <button className="btn ghost sm" onClick={() => setPicked(new Set())}>
              Clear
            </button>
          </div>
        )}
      </div>
      <div className="tbl">
        <table>
          <thead>
            <tr>
              {owner && (
                <th className="pick">
                  <input
                    type="checkbox"
                    aria-label="Select every session to do"
                    checked={pickable.length > 0 && pickable.every((id) => picked.has(id))}
                    disabled={!pickable.length}
                    onChange={(ev) => setPicked(ev.target.checked ? new Set(pickable) : new Set())}
                  />
                </th>
              )}
              <th>#</th>
              <th>Status</th>
              <th>Session</th>
              <th>Project</th>
              <th>Exam date</th>
              {multi && <th>{w.kind === 'process' ? 'Launched by' : 'Assigned to'}</th>}
              {w.kind === 'qc' && (
                <>
                  <th>Scans flagged</th>
                  <th>Note</th>
                </>
              )}
              {w.kind === 'annotate' && <th>ROI collections</th>}
              {w.kind === 'process' && <th>Updated</th>}
            </tr>
          </thead>
          <tbody>
            {rows.map(([it, i]) => {
              const s = known.map.get(it.id);
              const gone = goneIds.has(it.id);
              const run = summary(runMap?.get(it.id));
              const tried = onScans
                ? fmt.plural(latest(runMap?.get(it.id)).length, 'scan')
                : (runMap?.get(it.id)?.length || 0) > 1
                  ? fmt.plural(runMap!.get(it.id)!.length, 'run')
                  : '';
              const [l, t] = status(w, it, runMap?.get(it.id), me);
              const flagged = it.qc
                ? Object.values(it.qc.scans || {}).filter((v) => v !== 'usable').length
                : null;
              const by =
                w.kind === 'process'
                  ? run?.user || it.launchedBy
                  : it.state !== 'todo'
                    ? it.doneBy
                    : it.assignee;
              return (
                <tr key={it.id} className={s ? 'click' : ''} onClick={() => s && go(it.id)}>
                  {owner && (
                    <td className="pick" onClick={(ev) => ev.stopPropagation()}>
                      {it.state === 'todo' && (
                        <input
                          type="checkbox"
                          aria-label={`Select ${s ? s.label : it.id}`}
                          checked={picked.has(it.id)}
                          onChange={() => togglePick(it.id)}
                        />
                      )}
                    </td>
                  )}
                  <td className="num muted">{i + 1}</td>
                  <td>
                    <Pill tone={t} dot>
                      {l}
                    </Pill>
                    {tried && run && (
                      <div className="muted" style={{ fontSize: '12.5px', marginTop: '4px' }}>
                        {tried}
                      </div>
                    )}
                  </td>
                  <td style={{ fontWeight: 600 }}>
                    {s ? s.label : <span className="mono">{it.id}</span>}
                    {s && (
                      <div className="muted" style={{ fontSize: '12.5px', fontWeight: 400 }}>
                        {s.subjectLabel}
                      </div>
                    )}
                    {gone && (
                      <div className="muted" style={{ fontSize: '12.5px', fontWeight: 400 }}>
                        No longer visible to you
                      </div>
                    )}
                  </td>
                  <td>{s ? pname(ctx, s.project) : '—'}</td>
                  <td className="num">
                    {s ? fmt.date(s.date) : '—'}
                    {s && (
                      <>
                        {' '}
                        <Mod m={s.modality} />
                      </>
                    )}
                  </td>
                  {multi && (
                    <td>
                      {by ? (
                        <span className="who sm">
                          <Avatar name={nameOf(w, by)} accent={by === me} />
                          <span className="trunc">{by === me ? 'You' : nameOf(w, by)}</span>
                        </span>
                      ) : (
                        <span className="muted">—</span>
                      )}
                    </td>
                  )}
                  {w.kind === 'qc' && (
                    <>
                      <td className="num">{flagged == null ? '—' : flagged}</td>
                      <td className="muted trunc" style={{ maxWidth: '240px' }}>
                        {(it.qc && it.qc.note) || ''}
                      </td>
                    </>
                  )}
                  {w.kind === 'annotate' && (
                    <td className="num">{it.found || (it.state === 'done' ? '✓' : '—')}</td>
                  )}
                  {w.kind === 'process' && (
                    <td className="muted">{run && run.at ? fmt.rel(when(run.at)) : '—'}</td>
                  )}
                </tr>
              );
            })}
            {!rows.length && (
              <tr>
                <td colSpan={9} className="muted" style={{ padding: '20px 16px' }}>
                  {show === 'mine'
                    ? 'Nothing is assigned to you here.'
                    : show === 'open'
                      ? 'Every session to do has someone assigned.'
                      : 'No sessions here.'}
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
      {multi && <Activity ctx={ctx} w={w} known={known} />}
      {modal === 'task' && (
        <ChangeTask ctx={ctx} wl={wl} known={known} onClose={() => setModal(null)} />
      )}
      {modal === 'share' && <ShareModal ctx={ctx} wl={wl} onClose={() => setModal(null)} />}
      {launching && w.command && (
        <LaunchDialog
          ctx={ctx}
          command={w.command}
          sessions={launching}
          only={onScans && !notRun.length ? failedScans(launching.map((s) => s.id)) : undefined}
          what={
            notRun.length
              ? `On ${fmt.plural(launching.length, 'session')} not run yet.`
              : `On ${fmt.plural(launching.length, 'session')} whose last run did not finish.`
          }
          canEdit={owner}
          onSave={(patch) => wl.update(patch)}
          onLaunched={launched}
          onClose={() => setLaunching(null)}
        />
      )}
    </div>
  );
}

interface ActivityDetail {
  items?: number;
  verdict?: string;
  with?: string;
  role?: string;
  to?: string | null;
  among?: string[];
  kind?: WorklistKind;
  command?: string | null;
  name?: string;
  sessions?: number;
}

function Activity({ ctx, w, known }: { ctx: Ctx; w: LoadedWorklist; known: Known }) {
  const label = (sid: string | null) => {
    const s = sid && known.map.get(sid);
    return s ? s.label : sid;
  };
  const who = (u: string | null | undefined) => youOr(ctx, w, u);
  const say = (e: ActivityEntry) => {
    const d: ActivityDetail = e.detail || {};
    switch (e.action) {
      case 'created':
        return `created this worklist with ${fmt.plural(d.items || 0, 'session')}`;
      case 'added':
        return `added ${fmt.plural(d.items || 0, 'session')}`;
      case 'done':
        return `${d.verdict === 'pass' ? 'passed' : d.verdict === 'fail' ? 'failed' : 'finished'} ${label(e.session)}`;
      case 'skipped':
        return `skipped ${label(e.session)}`;
      case 'todo':
        return `reopened ${label(e.session)}`;
      case 'shared':
        return `shared it with ${who(d.with)} as ${d.role === 'owner' ? 'an owner' : 'a reader'}`;
      case 'unshared':
        return d.with === e.actor ? 'left' : `removed ${who(d.with)}`;
      case 'assigned':
        return d.to
          ? `assigned ${fmt.plural(d.items || 0, 'session')} to ${who(d.to)}`
          : `unassigned ${fmt.plural(d.items || 0, 'session')}`;
      case 'split':
        return `split ${fmt.plural(d.items || 0, 'session')} among ${(d.among || []).map((u) => who(u)).join(', ')}`;
      case 'task':
        return `changed the task to ${((d.kind && KINDS[d.kind]) || KINDS.review).label}${d.command ? ` (${d.command})` : ''}`;
      case 'renamed':
        return `renamed it “${d.name}”`;
      case 'launched':
        return `launched ${fmt.plural(d.sessions || 0, 'run')}`;
      case 'inputs':
        return "changed the command's inputs";
      case 'scans':
        return 'changed the scans the command runs on';
      default:
        return e.action;
    }
  };
  if (!w.activity || !w.activity.length) return null;
  return (
    <section className="sec" aria-label="Activity">
      <div className="sec-h">
        <div>
          <h2>Activity</h2>
        </div>
      </div>
      <div className="panel list">
        {w.activity.slice(0, 12).map((e, i) => (
          <div key={i} className="li">
            <Avatar name={nameOf(w, e.actor)} accent={e.actor === ctx.me.username} />
            <span className="row-main">
              <span>
                <b>{e.actor === ctx.me.username ? 'You' : nameOf(w, e.actor)}</b> {say(e)}
              </span>
            </span>
            <span className="muted" style={{ fontSize: '13px', whiteSpace: 'nowrap' }}>
              {fmt.rel(e.at)}
            </span>
          </div>
        ))}
      </div>
    </section>
  );
}

/* ---------- working through one session ---------- */
function Runner({
  ctx,
  wl,
  runs,
  known,
}: {
  ctx: Ctx;
  wl: OpenWorklist;
  runs: Runs;
  known: Known;
}) {
  const w = wl.w;
  const me = ctx.me.username;
  const i = w.items.findIndex((x) => x.id === ctx.route.session);
  const item: Item | undefined = w.items[i];
  const session = ctx.route.session ? known.map.get(ctx.route.session) : undefined;
  const [rev, setRev] = useState(0);
  const p = progress(w, runs.runs, ctx.me.username);
  const nav = ctx.nav;
  const wid = w.id;
  const go = useCallback(
    (it: Item | null | undefined) =>
      nav(
        it
          ? { view: 'worklist', worklist: wid, session: it.id }
          : { view: 'worklist', worklist: wid },
      ),
    [nav, wid],
  );
  // Moves on only while the reader is still on the session they finished.
  const alive = useRef(true);
  useEffect(
    () => () => {
      alive.current = false;
    },
    [],
  );
  const here = useRef(ctx.route.session);
  useEffect(() => {
    here.current = ctx.route.session;
  });
  const finish = async (patch: ItemBody) => {
    if (!item) return;
    const sid = item.id;
    const still = () => alive.current && here.current === sid;
    if ((await wl.setItem(sid, patch)) && still()) takeNext(ctx, wl, sid, still);
  };
  const panel = useRef<PanelHandle | null>(null);
  const theirs = !!(item && item.assignee && item.assignee !== me && w.role !== 'owner');
  useEffect(() => {
    const f = (ev: KeyboardEvent) => {
      if (
        /INPUT|TEXTAREA|SELECT/.test((ev.target as Element).tagName) ||
        ev.metaKey ||
        ev.ctrlKey ||
        ev.altKey
      )
        return;
      if (ev.key === ']') {
        ev.preventDefault();
        go(w.items[i + 1]);
      }
      if (ev.key === '[') {
        ev.preventDefault();
        go(w.items[i - 1]);
      }
      if (!theirs && panel.current && panel.current.key) panel.current.key(ev);
    };
    window.addEventListener('keydown', f);
    return () => window.removeEventListener('keydown', f);
  }, [i, w, theirs, go]);
  if (!item)
    return (
      <div className="page">
        <div className="wrap">
          <Failed
            error={
              new Error(
                'This session is not in the worklist, or it is in a project you cannot open.',
              )
            }
          />
        </div>
      </div>
    );
  const run = summary(runs.runs?.get(item.id));
  const [label, tone] = status(w, item, runs.runs?.get(item.id), me);
  const by =
    w.kind === 'process'
      ? run?.user || item.launchedBy
      : item.state !== 'todo'
        ? item.doneBy
        : item.assignee;
  const actions =
    w.kind === 'process' ? null : theirs ? (
      <span className="muted" style={{ fontSize: '13px' }}>
        {'Only '}
        {nameOf(w, item.assignee)}
        {' or an owner can mark this one.'}
      </span>
    ) : item.state !== 'todo' ? (
      <button className="btn sm" onClick={() => wl.setItem(item.id, { state: 'todo' })}>
        Mark to do
      </button>
    ) : w.kind === 'qc' ? (
      <>
        <button className="btn sm" onClick={() => finish({ state: 'skipped' })}>
          Skip
        </button>
        <button
          className="btn sm danger"
          onClick={() => panel.current?.verdict?.('fail')}
          title="Fail (F)"
        >
          Fail
        </button>
        <button
          className="btn sm primary"
          onClick={() => panel.current?.verdict?.('pass')}
          title="Pass (P)"
        >
          <Icon name="check" />
          Pass, next
        </button>
      </>
    ) : w.kind === 'annotate' ? (
      <>
        <button className="btn sm" onClick={() => finish({ state: 'skipped' })}>
          Skip
        </button>
        <button
          className="btn sm primary"
          onClick={() =>
            finish({
              state: 'done',
              result: { found: (panel.current && panel.current.found) || 0 },
            })
          }
        >
          <Icon name="check" />
          Annotated, next
        </button>
      </>
    ) : (
      <>
        <button className="btn sm" onClick={() => finish({ state: 'skipped' })}>
          Skip
        </button>
        <button className="btn sm primary" onClick={() => finish({ state: 'done' })}>
          <Icon name="check" />
          Done, next
        </button>
      </>
    );
  return (
    <div style={{ display: 'flex', flexDirection: 'column', flex: 1, minHeight: 0 }}>
      <div className="wl-bar" role="toolbar" aria-label="Worklist">
        <button className="btn ghost sm" onClick={() => go(null)}>
          <Icon name="left" />
          {w.name}
        </button>
        <span className="num muted" style={{ fontSize: '13px' }}>
          {i + 1}
          {' of '}
          {fmt.num(w.items.length)}
        </span>
        <Bar pct={p.pct} label={`${p.done} of ${p.total} done`} />
        <Pill tone={tone} dot>
          {label}
        </Pill>
        {w.members.length > 1 && by && (
          <span className="who sm">
            <Avatar name={nameOf(w, by)} accent={by === me} />
            <span className="muted" style={{ fontSize: '13px' }}>
              {item.state !== 'todo' || w.kind === 'process' ? 'by ' : ''}
              {by === me ? 'You' : nameOf(w, by)}
            </span>
          </span>
        )}
        <span className="actions" style={{ marginLeft: 'auto' }}>
          <button
            className="btn sm"
            disabled={i === 0}
            onClick={() => go(w.items[i - 1])}
            title="Previous ([)"
          >
            <Icon name="left" />
            Previous
          </button>
          <button
            className="btn sm"
            disabled={i === w.items.length - 1}
            onClick={() => go(w.items[i + 1])}
            title="Next (])"
          >
            Next
            <Icon name="right" />
          </button>
          {actions}
        </span>
      </div>
      <div className="page detail wl-page">
        {session ? (
          <>
            <div className="detail-in" style={{ paddingBottom: 0 }}>
              {w.kind === 'qc' && (
                <QcPanel
                  key={`${item.id}${item.qc ? item.qc.at : ''}`}
                  ctx={ctx}
                  item={item}
                  session={session}
                  ref={panel}
                  finish={finish}
                  readOnly={theirs}
                />
              )}
              {w.kind === 'annotate' && (
                <AnnotatePanel
                  key={item.id + rev}
                  ctx={ctx}
                  item={item}
                  session={session}
                  ref={panel}
                  recheck={() => {
                    ctx.api.refresh(session.id);
                    setRev((r) => r + 1);
                  }}
                />
              )}
              {w.kind === 'process' && (
                <ProcessPanel
                  ctx={ctx}
                  wl={wl}
                  item={item}
                  session={session}
                  run={run}
                  runs={runs}
                  refresh={() => {
                    ctx.api.refresh(session.id);
                    setRev((r) => r + 1);
                  }}
                />
              )}
            </div>
            {ctx.route.scan ? (
              <ScanView key={session.id + ctx.route.scan} ctx={ctx} session={session} />
            ) : (
              <SessionDetail
                key={session.id + rev}
                ctx={ctx}
                session={session}
                tab={w.kind === 'process' ? 'files' : undefined}
              />
            )}
          </>
        ) : known.loading ? (
          <div className="detail-in">
            <Loading what="the session" />
          </div>
        ) : (
          <div className="detail-in">
            <Gone what="session" id={item.id} error={known.error} />
          </div>
        )}
      </div>
    </div>
  );
}

const KEPT: Record<ReturnType<Api['listsWhere']>, string> = {
  server: ' · saved in Data Explorer',
  browser: ' · kept in this browser',
  sample: '',
};
function QcPanel({
  ctx,
  item,
  session,
  ref,
  finish,
  readOnly,
}: {
  ctx: Ctx;
  item: Item;
  session: Session;
  ref: Ref<PanelHandle>;
  finish: (patch: ItemBody) => void;
  readOnly: boolean;
}) {
  const scans = useLoad(() => ctx.api.scans(session.id), [session.id]);
  const list = (scans.data || []).filter((s) => !isNonImage(s));
  const [ratings, setRatings] = useState<Record<string, string>>(() => ({
    ...((item.qc && item.qc.scans) || {}),
  }));
  const [note, setNote] = useState((item.qc && item.qc.note) || '');
  const [at, setAt] = useState(0);
  const value = (s: Scan) =>
    ratings[s.id] || ctx.quality[session.id + '/' + s.id] || s.quality || '';
  const role = projectRoles(ctx.projects).get(xnatProject(session));
  const toXnat = role === 'owner' || role === 'member';
  const rate = (s: Scan, v: string) => {
    if (readOnly) return;
    setRatings((r) => ({ ...r, [s.id]: v }));
    if (toXnat) ctx.setQuality(session.id, s.id, v, true);
  };
  const verdict = (v: 'pass' | 'fail') => {
    const all = Object.fromEntries(list.map((s) => [s.id, value(s)]).filter(([, q]) => q));
    finish({
      state: 'done',
      result: {
        verdict: v,
        scans: all,
        note: note.trim().slice(0, 2000),
        at: new Date().toISOString(),
      },
    });
  };
  useImperativeHandle(ref, () => ({
    verdict,
    key: (ev: KeyboardEvent) => {
      const k = ev.key.toLowerCase();
      if (k === 'j' || k === 'k') {
        ev.preventDefault();
        setAt((a) => Math.max(0, Math.min(list.length - 1, a + (k === 'j' ? 1 : -1))));
      }
      if (['1', '2', '3'].includes(k) && list[at]) {
        ev.preventDefault();
        rate(list[at], QUALITY[+k - 1][0]);
        setAt((a) => Math.min(list.length - 1, a + 1));
      }
      if (k === 'p' && item.state === 'todo') {
        ev.preventDefault();
        verdict('pass');
      }
      if (k === 'f' && item.state === 'todo') {
        ev.preventDefault();
        verdict('fail');
      }
    },
  }));
  const flagged = list.filter((s) => value(s) && value(s) !== 'usable').length;
  return (
    <section className="panel task-panel" aria-label="Scan QC">
      <div className="p-row">
        <h3 style={{ margin: 0 }}>
          <Icon name="check" />
          {' Scan QC'}
        </h3>
        {!readOnly && (
          <span className="muted" style={{ fontSize: '12.5px' }}>
            <kbd>J</kbd> <kbd>K</kbd>
            {' move · '}
            <kbd>1</kbd> <kbd>2</kbd> <kbd>3</kbd>
            {' rate · '}
            <kbd>P</kbd>
            {' pass · '}
            <kbd>F</kbd>
            {' fail'}
          </span>
        )}
      </div>
      {scans.loading && <Loading what="scans" />}
      {scans.error && <Failed error={scans.error} />}
      <div className="qc-list">
        {list.map((s, n) => (
          <div key={s.id} className={`qc-row${n === at ? ' on' : ''}`} onClick={() => setAt(n)}>
            <span className="qc-thumb">
              <Thumb api={ctx.api} sessionId={session.id} scan={s} size={56} />
            </span>
            <span className="row-main">
              <span className="trunc" style={{ fontWeight: 600 }}>
                {s.id}
                {' · '}
                {s.desc}
              </span>
              <span className="row-l2">
                {s.frames ? fmt.plural(s.frames, 'image') : s.type}
                {s.quality && ratings[s.id] && ratings[s.id] !== s.quality
                  ? ` · XNAT says ${s.quality}`
                  : ''}
              </span>
            </span>
            <span className="seg" role="radiogroup" aria-label={`Quality of scan ${s.id}`}>
              {QUALITY.map(([v, l, t], qi) => (
                <button
                  key={v}
                  role="radio"
                  disabled={readOnly}
                  aria-checked={value(s) === v}
                  className={value(s) === v ? `on q-${t}` : ''}
                  onClick={(ev) => {
                    ev.stopPropagation();
                    setAt(n);
                    rate(s, v);
                  }}
                  title={`${l} (${qi + 1})`}
                >
                  {l}
                </button>
              ))}
            </span>
          </div>
        ))}
      </div>
      <div className="p-row" style={{ alignItems: 'flex-end' }}>
        <div className="field" style={{ flex: 1, minWidth: '240px' }}>
          <label className="sr" htmlFor="qc-note">
            Note
          </label>
          <input
            id="qc-note"
            disabled={readOnly}
            maxLength={2000}
            placeholder="Note for this session (optional)"
            value={note}
            onChange={(ev) => setNote(ev.target.value)}
          />
        </div>
        <span className="muted" style={{ fontSize: '13px' }}>
          {flagged ? `${fmt.plural(flagged, 'scan')} flagged` : 'No scans flagged'}
          {KEPT[ctx.api.listsWhere()]}
          {ctx.api.mode === 'sample'
            ? ''
            : toXnat
              ? '; ratings also set XNAT scan quality'
              : ', not in XNAT: only owners and members can set scan quality there'}
        </span>
      </div>
    </section>
  );
}

function AnnotatePanel({
  ctx,
  item,
  session,
  recheck,
  ref,
}: {
  ctx: Ctx;
  item: Item;
  session: Session;
  recheck: () => void;
  ref: Ref<PanelHandle>;
}) {
  const extras = useLoad(() => ctx.api.extras(session.id), [session.id]);
  const rois = ((extras.data && extras.data.assessors) || []).filter((a) => a.roi);
  useImperativeHandle(ref, () => ({ found: rois.length }), [rois.length]);
  return (
    <section className="panel task-panel" aria-label="Annotation">
      <div className="p-row">
        <h3 style={{ margin: 0 }}>
          <Icon name="layers" />
          {' Annotate in the viewer'}
        </h3>
        <span className="actions">
          <button className="btn sm" onClick={recheck}>
            Check again
          </button>
          <button className="btn sm primary" onClick={() => ctx.openViewer(session, recheck)}>
            <Icon name="eye" />
            Open viewer
          </button>
        </span>
      </div>
      {extras.loading ? (
        <span className="muted">Looking for annotations in XNAT…</span>
      ) : rois.length ? (
        <>
          <div className="list">
            {rois.map((a) => (
              <div key={a.id} className="li">
                <Tile tone="rose" icon="layers" />
                <span className="row-main">
                  <span style={{ fontWeight: 600 }}>{a.label || a.type}</span>
                  <span className="row-l2">
                    {a.detail}
                    {a.by ? ` · ${a.by}` : ''}
                    {a.date ? ` · ${fmt.date(a.date)}` : ''}
                  </span>
                </span>
              </div>
            ))}
          </div>
          {item.state === 'todo' && (
            <p className="muted" style={{ margin: '8px 0 0', fontSize: '13px' }}>
              {'XNAT has '}
              {fmt.plural(rois.length, 'annotation')}
              {" on this session. Mark it annotated when you're done."}
            </p>
          )}
        </>
      ) : (
        <p className="muted" style={{ margin: 0, fontSize: '14px' }}>
          No ROI collections or segmentations on this session yet. Draw in the viewer and save
          there, then check again.
        </p>
      )}
    </section>
  );
}

function ProcessPanel({
  ctx,
  wl,
  item,
  session,
  run,
  runs,
  refresh,
}: {
  ctx: Ctx;
  wl: OpenWorklist;
  item: Item;
  session: Session;
  run: Run | undefined;
  runs: Runs;
  refresh: () => void;
}) {
  const w = wl.w;
  const [launching, setLaunching] = useState(false);
  const all = runs.runs?.get(session.id) || [];
  const [state, , phase] = runState(ctx.me.username, item, all);
  const onScans = w.command?.level === 'scan';
  const failedScans = latest(all)
    .filter((r) => unfinished(r.status) && r.scan)
    .map((r) => r.scan!);
  const failedRun = latest(all).find((r) => RUN(r.status)[0] === 'Failed')?.id;
  const runStatus = run?.status;
  const prev = useRef(runStatus);
  useEffect(() => {
    if (runStatus && prev.current !== runStatus && RUN(runStatus)[2] === 'final') refresh();
    prev.current = runStatus;
  }, [runStatus, refresh]);
  const launched = (r: Launched) => {
    setLaunching(false);
    wl.update({ launched: true, count: r.launched, sessions: r.sessions });
    ctx.toast(r.launched > 1 ? `Launched ${fmt.plural(r.launched, 'run')}.` : 'Launched.');
    runs.reload();
  };
  const since = fmt.rel(item.launchedAt);
  return (
    <section className="panel task-panel" aria-label="Processing">
      <div className="p-row">
        <h3 style={{ margin: 0 }}>
          <Icon name="orchestrator" /> {w.command ? w.command.label : 'No command'}
        </h3>
        <span className="actions">
          {run && run.at && (
            <span className="muted" style={{ fontSize: '13px' }}>
              {'Updated '}
              {fmt.rel(when(run.at))}
            </span>
          )}
          {phase !== 'final' && (
            <button className="btn sm" onClick={runs.reload}>
              Check now
            </button>
          )}
          {w.command && ctx.me.canLaunch && (state === 'Not run' || RERUN.includes(state)) && (
            <button className="btn sm primary" onClick={() => setLaunching(true)}>
              {state === 'Not run'
                ? 'Run on this session'
                : onScans && failedScans.length
                  ? 'Rerun unfinished scans'
                  : 'Run again'}
            </button>
          )}
        </span>
      </div>
      <p className="muted" style={{ margin: 0, fontSize: '13.5px' }}>
        {!run
          ? state === 'Starting'
            ? `Launched ${since}. XNAT starts runs from a queue; this updates by itself.`
            : state === 'Did not start'
              ? `Launched ${since}, but XNAT has no run for it, so it failed before it started. The session's history in the legacy view says why. `
              : state === 'Launched'
                ? `${nameOf(w, item.launchedBy)} launched it ${since}. XNAT shows a run only to the person who launched it and the project's owners.`
                : 'Not run on this session yet.'
          : onScans
            ? `Last run on each scan: ${tallyOf(latest(all))}.`
            : RUN(run.status)[2] === 'live'
              ? 'Running in XNAT. This updates by itself.'
              : RUN(run.status)[0] === 'Complete'
                ? 'Finished. Its output is listed under Files below.'
                : `The run ended with status “${run.status}”.${run.id === failedRun ? ' Its log is below.' : ''}`}
        {state === 'Did not start' && (
          <OutLink
            ctx={ctx}
            href={xnatHref(ctx, `/data/experiments/${session.id}?format=html`)}
            cls="link"
          >
            Open the legacy view
          </OutLink>
        )}
      </p>
      {all.length > 0 && (
        <RunList
          key={failedRun ?? 'runs'}
          ctx={ctx}
          session={session}
          runs={all}
          open={failedRun}
          name={(u) => (u === ctx.me.username ? 'you' : nameOf(w, u) || u)}
          canCancel={ctx.me.canLaunch}
          onChanged={runs.reload}
        />
      )}
      {launching && w.command && (
        <LaunchDialog
          ctx={ctx}
          command={w.command}
          sessions={[session]}
          only={onScans && failedScans.length ? { [session.id]: failedScans } : undefined}
          what={`On ${session.label}${run ? ', again' : ''}.`}
          canEdit={w.role === 'owner'}
          onSave={(patch) => wl.update(patch)}
          onLaunched={launched}
          onClose={() => setLaunching(false)}
        />
      )}
    </section>
  );
}

/* ---------- the list of worklists, for the home page, crumbs and palette ---------- */
export function useWorklists(api: Api): Worklists {
  const [all, setAll] = useState<WorklistSummary[]>([]);
  const reload = useCallback(() => api.lists().then(setAll, () => {}), [api]);
  useEffect(() => {
    reload();
  }, [reload]);
  return {
    all,
    reload,
    get: (id) => all.find((w) => w.id === id),
    create: async (body) => {
      const r = await api.createList(body);
      await reload();
      return r.id;
    },
  };
}
