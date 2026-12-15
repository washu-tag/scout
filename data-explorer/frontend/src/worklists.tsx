/* Worklists: sessions to work through one at a time, alone or shared. Each has a kind that decides
 the task on every session: scan QC, annotation in XNAT Workstation, or an XNAT container run. Owners share a worklist, assign its sessions and change the task; readers take
 the next session and work it. A worklist holds session references only: everyone sees just the
 sessions their own XNAT access shows. Annotations and runs live in XNAT and are read back. */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { Ctx, Worklists } from './ctx';
import { EMPTY_FILTER, describeFilter } from './filters';
import { errorText } from './http';
import { fmt, iso } from './format';
import { xnatProject } from './inactive';
import { pool } from './pool';
import { PickCommand, sameCommand } from './process';
import { runState, when } from './runmodel';
import type {
  Api,
  Filter,
  ItemResult,
  ItemState,
  Member,
  QcResult,
  Run,
  Session,
  Tone,
  Worklist,
  WorklistCommand,
  WorklistItem,
  WorklistKind,
  WorklistPatch,
  WorklistSummary,
  LaunchTarget,
} from './types';
import {
  Avatar,
  Icon,
  MenuButton,
  Modal,
  Notice,
  PeopleFound,
  Pill,
  Tile,
  usePeople,
  usePoll,
  useSessions,
  useWaitMs,
} from './ui';

interface KindInfo {
  label: string;
  icon: string;
  tone: Tone;
  about: string;
}
/** An item with its QC result and annotation count read out of ``result``. */
export type Item = WorklistItem & { qc: QcResult | null; found: number };
export type LoadedWorklist = Omit<Worklist, 'items'> & { items: Item[] };
export type ItemBody = { state: ItemState; result?: ItemResult };

const MAX_ITEMS = 1000;
export const KINDS: Record<WorklistKind, KindInfo> = {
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
    about: 'Annotate in XNAT Workstation.',
  },
  process: {
    label: 'Process',
    icon: 'orchestrator',
    tone: 'cyan',
    about: 'Run a container command on every session.',
  },
};
const KIND_LIST = Object.entries(KINDS) as [WorklistKind, KindInfo][];
export const pname = (ctx: Ctx, id: string) => ctx.projects.find((p) => p.id === id)?.name ?? id;
/** The worklist's sessions the user can still read, looked up once per set of items. */
export type Known = ReturnType<typeof useSessions>;
export const nameOf = (w: { members: Member[] } | null, username: string | null | undefined) => {
  const m = w && w.members && w.members.find((x) => x.username === username);
  return (m && m.name) || username || undefined;
};
export const youOr = (ctx: Ctx, w: { members: Member[] }, username: string | null | undefined) =>
  username === ctx.me.username ? 'you' : nameOf(w, username);

export function status(w: LoadedWorklist, it: Item, runs: Run[] | undefined): [string, Tone] {
  if (w.kind === 'process') {
    const [l, t] = runState(it, runs);
    return [l, t];
  }
  if (it.state === 'skipped') return ['Skipped', 'amber'];
  if (it.state === 'todo') return ['To do', 'slate'];
  if (w.kind === 'qc')
    return it.qc && it.qc.verdict === 'fail' ? ['Failed QC', 'rose'] : ['Passed QC', 'emerald'];
  if (w.kind === 'annotate') return ['Annotated', 'emerald'];
  return ['Done', 'emerald'];
}
export function progress(w: LoadedWorklist, runs: RunMap | null) {
  const done =
    w.kind === 'process'
      ? w.items.filter((i) => runState(i, runs?.get(i.id))[2] === 'final').length
      : w.items.filter((i) => i.state !== 'todo').length;
  return {
    done,
    total: w.items.length,
    pct: w.items.length ? Math.round((done / w.items.length) * 100) : 0,
  };
}
export const Bar = ({ pct, label }: { pct: number; label: string }) => (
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
export const KindPill = ({ kind }: { kind: WorklistKind }) => {
  const k = KINDS[kind];
  return (
    <Pill tone={k.tone}>
      <Icon name={k.icon} />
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
const readKey = (launch: string, session: string) => `${launch}\n${session}`;
/** An item with what XNAT made of its last launch's targets on it, once every launch is read. */
const itemTargets = <I extends WorklistItem>(i: I, read: Map<string, LaunchTarget[]>): I => {
  const keys = (i.launchIds || []).map((l) => readKey(l, i.id));
  return keys.length && keys.every((k) => read.has(k))
    ? { ...i, targets: keys.flatMap((k) => read.get(k)!) }
    : i;
};
/** The XNAT project whose runs an item's are among. */
export const projectOf = (i: WorklistItem, known: Known) => {
  const s = known.map.get(i.id);
  return s ? xnatProject(s) : i.project;
};
/** The worklist with what XNAT made of each item's last launch, as read so far. */
export const withTargets = <W extends { items: WorklistItem[] }>(
  w: W,
  read: Map<string, LaunchTarget[]>,
): W => ({ ...w, items: w.items.map((i) => itemTargets(i, read)) });
/** A processing worklist's runs, read project by project; a project XNAT fails to list is named
 in ``failed``, keeps what was read of it before, and is read again. The targets of every launch
 not settled yet are read too, the reader's own and other members', and kept once settled. */
export function useRuns(ctx: Ctx, w: LoadedWorklist | null, known: Known) {
  const [runs, setRuns] = useState<RunMap | null>(null);
  const [read, setRead] = useState<Map<string, LaunchTarget[]>>(() => new Map());
  const [failed, setFailed] = useState<string[]>([]);
  const [error, setError] = useState<Error | null>(null);
  const [lookup, setLookup] = useState<Error | null>(null);
  const [tick, setTick] = useState(0);
  const busy = useRef(false);
  const api = ctx.api;
  const me = ctx.me.username;
  const projectKey =
    w && w.kind === 'process'
      ? [...new Set(w.items.map((i) => projectOf(i, known)).filter(Boolean))].join()
      : '';
  const wrapperId = w?.command?.wrapperId;
  const lastLaunch = w?.launchedAt;
  // Every item's launches, which are read again when one changes.
  const launchKey =
    w && w.kind === 'process' ? w.items.map((i) => (i.launchIds || []).join(' ')).join('\n') : '';
  const items = useRef(w?.items || []);
  const last = useRef<RunMap | null>(null);
  const kept = useRef(read);
  useEffect(() => {
    items.current = w?.items || [];
    last.current = runs;
    kept.current = read;
  });
  useEffect(() => {
    if (!projectKey || wrapperId == null) return undefined;
    const stop = new AbortController();
    const m: RunMap = new Map();
    const projects = projectKey.split(',');
    const missed: string[] = [];
    let first: unknown = null;
    busy.current = true;
    pool(
      projects,
      6,
      async (p) => {
        try {
          for (const r of await api.runs(p))
            if (r.wrapperId === wrapperId) m.set(r.session, [...(m.get(r.session) || []), r]);
        } catch (e) {
          missed.push(p);
          first ??= e;
        }
      },
      { signal: stop.signal },
    )
      .then(async () => {
        if (missed.length === projects.length) throw first;
        if (missed.length)
          for (const [sid, l] of last.current || []) if (!m.has(sid)) m.set(sid, l);
        const open = items.current.filter(
          (i) =>
            (i.launchIds || []).length &&
            runState(itemTargets(i, kept.current), m.get(i.id))[2] === 'live',
        );
        const whose = (mine: boolean) => open.filter((i) => (i.launchedBy === me) === mine);
        const asked = [whose(true), whose(false)].map((its) => ({
          launches: [...new Set(its.flatMap((i) => i.launchIds!))],
          sessions: its.map((i) => i.id),
        }));
        try {
          const found = await Promise.all(
            asked.map((a, n) =>
              a.launches.length
                ? api.launchTargets(a.launches, n === 0, a.sessions)
                : Promise.resolve([]),
            ),
          );
          return { asked: open, found: found.flat(), lookup: null };
        } catch (e) {
          return { asked: [], found: [], lookup: e instanceof Error ? e : new Error(String(e)) };
        }
      })
      .then(
        (got) => {
          if (stop.signal.aborted) return;
          for (const l of m.values()) l.sort((a, b) => (Number(b.id) || 0) - (Number(a.id) || 0));
          setRuns(m);
          if (got.asked.length)
            setRead((before) => {
              const next = new Map(before);
              for (const i of got.asked)
                for (const l of i.launchIds!)
                  next.set(
                    readKey(l, i.id),
                    got.found.filter((t) => t.launch === l && t.session === i.id),
                  );
              return next;
            });
          setLookup(got.lookup);
          setFailed(missed.sort());
          setError(null);
        },
        (e: Error) => {
          if (stop.signal.aborted) return;
          setError(e);
          setFailed(projects.sort());
        },
      )
      .finally(() => {
        busy.current = false;
      });
    return () => stop.abort();
  }, [api, projectKey, wrapperId, tick, lastLaunch, launchKey, me]);
  const shown = w && withTargets(w, read);
  const live =
    !!runs && !!shown && shown.items.some((i) => runState(i, runs.get(i.id))[2] === 'live');
  const wait = useWaitMs(live);
  usePoll(
    () => setTick((n) => n + 1),
    wait ?? (failed.length || error || lookup ? 10000 : null),
    busy,
  );
  return { runs, read, failed, error, lookup, reload: () => setTick((n) => n + 1) };
}
export type Runs = ReturnType<typeof useRuns>;

/* ---------- the task for each session ---------- */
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
                    <Icon name={v.icon} /> {v.label}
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
          <span className="label">Command</span>
          <PickCommand
            ctx={ctx}
            sessions={sessions}
            command={command}
            setCommand={setCommand}
            name="wl-cmd"
          />
        </div>
      )}
    </>
  );
}

/* ---------- saving ---------- */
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
  const summary = describeFilter(filter, ctx.projects).join(' · ');
  const dated = `${ctx.me.username}_${iso(new Date()).slice(2).replace(/-/g, '')}`;
  const [name, setName] = useState(ask || dated);
  const [kind, setKind] = useState<WorklistKind>('qc');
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
          <span className="muted" style={{ fontSize: '13px' }}></span>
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
        <Notice kind="info" icon="lock" compact>
          {fmt.plural(known.missing.length, 'session')}
          {known.missing.length === 1 ? ' is' : ' are'}
          {' no longer visible to you and will be left out.'}
        </Notice>
      )}
      {matched > MAX_ITEMS && (
        <Notice kind="warning" compact>
          {'A worklist holds up to '}
          {fmt.num(MAX_ITEMS)}
          {' sessions. The first '}
          {fmt.num(MAX_ITEMS)}
          {' in the current order are saved.'}
        </Notice>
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
          <span />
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
              <Icon name="plus" />
              {' New worklist'}
            </b>
          </span>
        </label>
        {mine.map((w) => {
          const k = KINDS[w.kind];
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
                  <Icon name={k.icon} /> {w.name}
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
          You don't own any worklists yet.
        </p>
      )}
    </Modal>
  );
}

export function ChangeTask({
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
  const was = w.kind;
  const [kind, setKind] = useState<WorklistKind>(was);
  const [command, setCommand] = useState<WorklistCommand | null>(w.command || null);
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
          <span />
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
export function ShareModal({
  ctx,
  wl,
  onClose,
}: {
  ctx: Ctx;
  wl: OpenWorklist;
  onClose: () => void;
}) {
  const w = wl.w;
  const owner = w.role === 'owner';
  const [q, setQ] = useState('');
  const [role, setRole] = useState<Member['role']>('reader');
  const found = usePeople(ctx.api, q);
  const add = (username: string | null) => {
    const u = (username || q).trim();
    if (!u) return;
    setQ('');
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
          <span />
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
                onChange={(ev) => setQ(ev.target.value)}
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
            <PeopleFound
              people={suggestions}
              onPick={(p) => add(p.username)}
              empty={`No one by that name has opened Data Explorer yet. Add “${q.trim()}” as a username.`}
            />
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
                    <Icon name="x" />
                  </button>
                )}
          </div>
        ))}
      </div>
    </Modal>
  );
}

/* ---------- home cards ---------- */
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
        icon: KINDS[w.kind].icon,
        badge: complete(w) && <CompletePill />,
        onSelect: () => ctx.nav({ view: 'worklist', worklist: w.id }),
      }))}
    >
      <Icon name="report" />
      <span className="tl">Worklists</span>
    </MenuButton>
  );
}

export const Experimental = () => (
  <Notice kind="warning" title="Experimental feature">
    Worklists may be removed completely or fundamentally changed in a subsequent version.
  </Notice>
);

export function WorklistCards({ ctx }: { ctx: Ctx }) {
  const lists = ctx.worklists.all;
  if (!lists.length)
    return (
      <section className="sec">
        <div className="sec-h">
          <div>
            <h2>Worklists</h2>
            <span className="sub">None yet</span>
          </div>
        </div>
        <Experimental />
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
            {mine ? `${fmt.plural(mine, 'session')} assigned to you` : 'Yours and shared with you'}
          </span>
        </div>
      </div>
      <Experimental />
      <div className="grid3">
        {shown.map((w) => {
          const k = KINDS[w.kind];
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
export function useWorklist(ctx: Ctx, id: string) {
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
  usePoll(() => {
    if (document.visibilityState === 'visible') load();
  }, 15000);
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
export type OpenWorklist = WorklistHandle & { w: LoadedWorklist };
export const isOpen = (wl: WorklistHandle): wl is OpenWorklist => !!wl.w;

// Takes the reader's next session (their own first, then unassigned) and opens it.
export async function takeNext(
  ctx: Ctx,
  wl: OpenWorklist,
  after: string | null,
  still = () => true,
) {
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

/* ---------- the list of worklists, for the home page, crumbs and palette ---------- */
export function useWorklists(api: Api): Worklists {
  const [all, setAll] = useState<WorklistSummary[]>([]);
  const reload = useCallback(() => api.lists().then(setAll, () => {}), [api]);
  useEffect(() => {
    reload();
  }, [reload]);
  return useMemo(
    () => ({
      all,
      reload,
      get: (id) => all.find((w) => w.id === id),
      create: async (body) => {
        const r = await api.createList(body);
        await reload();
        return r.id;
      },
    }),
    [all, reload, api],
  );
}
