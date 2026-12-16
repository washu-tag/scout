/* One worklist's page: its sessions and their state, who works them, and its activity. */
import { useMemo, useState } from 'react';
import type { Ctx } from './ctx';
import { clickLink } from './links';
import { describeFilter, toFilter } from './filters';
import { fmt } from './format';
import { annotations } from './dicom';
import { xnatProject } from './inactive';
import { RunSheet } from './process';
import { COMPLETE_AGAIN, STARTING_AGAIN, cancelledText, cancelRuns, rerunText } from './runview';
import { pool } from './pool';
import { launchSummary } from './runs';
import {
  RERUN,
  WAITING,
  isLive,
  latestOf,
  canStartAgain,
  itemRuns,
  ownRuns,
  runState,
  scansToRerun,
  scansToStart,
  summary,
  when,
} from './runmodel';
import type { Activity as ActivityEntry, Launched, QcResult, Session, WorklistKind } from './types';
import { Avatar, Failed, Icon, Loading, Mod, Notice, Pill, Tile, useSessions } from './ui';
import {
  Bar,
  ChangeTask,
  Experimental,
  KindPill,
  KINDS,
  ShareModal,
  isOpen,
  nameOf,
  pname,
  progress,
  projectOf,
  status,
  takeNext,
  useRuns,
  withTargets,
  useWorklist,
  youOr,
  type Item,
  type Known,
  type LoadedWorklist,
  type OpenWorklist,
  type Runs,
} from './worklists';
import { Runner } from './runner';

export function WorklistPage({ ctx }: { ctx: Ctx }) {
  const wl = useWorklist(ctx, ctx.route.worklist ?? '');
  const ids = useMemo(() => (wl.w ? wl.w.items.map((i) => i.id) : []), [wl.w]);
  const known = useSessions(ctx.api, ids);
  const runs = useRuns(ctx, wl.w, known);
  const w = useMemo(() => wl.w && withTargets(wl.w, runs.read), [wl.w, runs.read]);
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
  const open = { ...wl, w: w! };
  return ctx.route.session ? (
    <Runner ctx={ctx} wl={open} runs={runs} known={known} />
  ) : (
    <div className="page">
      <Overview ctx={ctx} wl={open} runs={runs} known={known} />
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
    clickLink(URL.createObjectURL(new Blob([text], { type: 'text/csv' })), { download: name });
  } catch {
    toast('This browser blocked the download.');
  }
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
  const p = progress(w, runs.runs);
  const go = (id: string) => ctx.nav({ view: 'worklist', worklist: w.id, session: id });
  const [checking, setChecking] = useState<{ done: number; total: number } | null>(null);
  // What the run sheet runs on, fixed when it opens: for a scan command's rerun or start again,
  // exactly these scans.
  const [launching, setLaunching] = useState<{
    sessions: Session[];
    rerun: boolean;
    again?: boolean;
    only?: Record<string, string[]>;
  } | null>(null);
  const [cancelling, setCancelling] = useState(false);
  const [modal, setModal] = useState<'share' | 'task' | null>(null);
  const [show, setShow] = useState<Show>('all');
  const [picked, setPicked] = useState<Set<string>>(() => new Set());
  const k = KINDS[w.kind];
  const started = !!w.launchedAt || w.items.some((i) => i.state !== 'todo' || i.result);
  const runMap = runs.runs;
  const onScans = w.command?.level === 'scan';
  const goneIds = new Set(known.missing);
  const stateOf = (i: Item) => runState(i, runMap?.get(i.id));
  // Sessions in a project whose runs aren't current: XNAT failed to list them this time.
  const current = (i: Item) =>
    known.map.has(i.id) && !runs.failed.includes(projectOf(i, known) || '');
  const notRun =
    w.kind === 'process' && runMap
      ? w.items.filter((i) => current(i) && stateOf(i)[0] === 'Not run')
      : [];
  // A scan command reruns a session only where some scan is left to rerun.
  const failed =
    w.kind === 'process' && runMap
      ? w.items.filter(
          (i) =>
            current(i) &&
            RERUN.includes(stateOf(i)[0]) &&
            (!onScans || scansToRerun(i, runMap.get(i.id) || []).length > 0),
        )
      : [];
  const complete =
    w.kind === 'process' && runMap
      ? w.items.filter((i) => current(i) && stateOf(i)[0] === 'Complete')
      : [];
  const starting =
    w.kind === 'process' && runMap
      ? w.items.filter((i) => current(i) && canStartAgain(i, runMap.get(i.id) || [], onScans))
      : [];
  // A scan command reruns only the scans whose last run did not finish or that did not start, and
  // starts again only those XNAT has no workflow of yet.
  const scansOf = (ids: string[], pick: typeof scansToRerun) =>
    Object.fromEntries(
      w.items
        .filter((i) => ids.includes(i.id))
        .map((i) => [i.id, pick(i, runMap?.get(i.id) || [])])
        .filter(([, scans]) => scans.length),
    );
  const running =
    w.kind === 'process' && runMap
      ? w.items.flatMap((i) => {
          const s = known.map.get(i.id);
          return s && i.launchedBy
            ? latestOf(ownRuns(i, itemRuns(i, runMap.get(i.id))))
                .filter(isLive)
                .map((run) => ({ project: xnatProject(s), run }))
            : [];
        })
      : [];
  const cancelAll = async () => {
    if (!confirm(`Cancel ${fmt.plural(running.length, 'run')}?`)) return;
    setCancelling(true);
    const got = await cancelRuns(ctx, running);
    setCancelling(false);
    ctx.toast(cancelledText(got));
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
      : counts(w.items.map((i) => status(w, i, undefined)[0]));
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
    let done = 0;
    setChecking({ done, total: list.length });
    await pool(
      list,
      4,
      async (it) => {
        ctx.api.refresh(it.id);
        const x = await ctx.api.scans(it.id).catch(() => null);
        const c = x ? annotations(x).length : 0;
        if (
          c &&
          (await ctx.api
            .setItem(w.id, it.id, { state: 'done', result: { found: c } })
            .catch(() => null))
        )
          found++;
      },
      { onEach: () => setChecking({ done: ++done, total: list.length }) },
    );
    setChecking(null);
    wl.reload();
    ctx.worklists.reload();
    ctx.toast(
      found
        ? `Found annotations on ${fmt.plural(found, 'session')}.`
        : 'No new annotations in XNAT.',
    );
  };
  const launch = (items: Item[], rerun: boolean, again = false) =>
    setLaunching({
      sessions: items.map((i) => known.map.get(i.id)).filter((s): s is Session => !!s),
      rerun,
      again,
      only:
        onScans && (rerun || again)
          ? scansOf(
              items.map((i) => i.id),
              rerun ? scansToRerun : scansToStart,
            )
          : undefined,
    });
  const launched = (r: Launched) => {
    setLaunching(null);
    wl.reload();
    ctx.worklists.reload();
    ctx.toast(launchSummary(r));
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
  const filters = describeFilter(w.filter, ctx.projects);

  return (
    <div className="wrap" style={{ gap: '24px' }}>
      <Experimental />
      <header className="head-row">
        <div style={{ minWidth: 0 }}>
          <div className="chips" style={{ marginBottom: '8px' }}>
            <KindPill kind={w.kind} />
            {multi && (
              <Pill tone="slate">
                <Icon name="users" />
                {'Shared · '}
                {owner ? 'owner' : 'reader'}
              </Pill>
            )}
          </div>
          <h1 className="h1">{w.name}</h1>
          <p className="lede">{lede}</p>
        </div>
        <div className="actions">
          <button className="btn" onClick={() => setModal('share')}>
            <span className="faces">
              {w.members.slice(0, 3).map((m) => (
                <Avatar key={m.username} name={m.name || m.username} />
              ))}
            </span>
            {owner ? 'Share' : 'People'}
          </button>
          {owner && (
            <span
              title={started ? "Work has started, so the task can't change." : undefined}
              style={{ display: 'flex' }}
            >
              <button className="btn" disabled={started} onClick={() => setModal('task')}>
                <Icon name={k.icon} />
                Change task
              </button>
            </span>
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
              onClick={() => ctx.nav({ view: 'find', filter: toFilter(w.filter), ask: w.ask })}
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
            <h3 style={{ margin: 0 }}>{w.command ? w.command.label : 'No command chosen'}</h3>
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
            {!runs.error && runs.failed.length > 0 && (
              <span className="muted" style={{ fontSize: '13px' }}>
                {`XNAT did not list the runs in ${runs.failed.join(', ')}.`}
              </span>
            )}
            {runs.lookup && (
              <span className="muted" style={{ fontSize: '13px' }}>
                {`Couldn't read how the launches stand: ${runs.lookup.message} `}
                <button className="link" onClick={runs.reload}>
                  Try again
                </button>
              </span>
            )}
            {ctx.me.canLaunch ? (
              <>
                {running.length > 0 && (
                  <button className="btn" disabled={cancelling} onClick={cancelAll}>
                    {cancelling ? 'Cancelling…' : `Cancel ${fmt.num(running.length)} running`}
                  </button>
                )}
                {failed.length > 0 && (
                  <button
                    className={`btn${notRun.length ? '' : ' primary'}`}
                    disabled={!w.command || !!launching}
                    onClick={() => launch(failed, true)}
                  >
                    {rerunText(
                      failed.length,
                      failed.map((i) => (stateOf(i)[0] === 'Cancelled' ? 'cancelled' : 'failed')),
                    )}
                  </button>
                )}
                {(notRun.length > 0 || !runs.runs) && (
                  <button
                    className="btn primary"
                    disabled={!w.command || !runs.runs || !!launching}
                    onClick={() => launch(notRun, false)}
                  >
                    {`Run on ${fmt.num(notRun.length)} to do`}
                  </button>
                )}
                {starting.length > 0 && (
                  <button
                    className="btn"
                    disabled={!w.command || !!launching}
                    onClick={() => launch(starting, false, true)}
                  >
                    {`Run again on ${fmt.num(starting.length)} starting`}
                  </button>
                )}
                {runs.runs && !notRun.length && !failed.length && complete.length > 0 && (
                  <button
                    className="btn"
                    disabled={!w.command || !!launching}
                    onClick={() => launch(complete, false)}
                  >
                    {`Run again on ${fmt.num(complete.length)}`}
                  </button>
                )}
              </>
            ) : (
              <Notice kind="info" icon="lock" compact className="head-note">
                Launching is turned off here.
              </Notice>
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
        <Notice kind="info" icon="lock">
          {fmt.plural(known.missing.length, 'session')}
          {' in this worklist '}
          {known.missing.length === 1 ? 'is' : 'are'}
          {' no longer visible to you.'}
        </Notice>
      )}
      {known.error && <Failed error={known.error} />}
      {w.hidden > 0 && (
        <Notice kind="info" icon="lock">
          {fmt.plural(w.hidden, 'more session')}
          {' in this worklist '}
          {w.hidden === 1 ? 'is' : 'are'}
          {" in projects you can't open."}
        </Notice>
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
              {w.kind === 'annotate' && <th>Annotations</th>}
              {w.kind === 'process' && <th>Updated</th>}
            </tr>
          </thead>
          <tbody>
            {rows.map(([it, i]) => {
              const s = known.map.get(it.id);
              const gone = goneIds.has(it.id);
              const [l, t] = status(w, it, runMap?.get(it.id));
              const run = WAITING.includes(l)
                ? undefined
                : summary(ownRuns(it, itemRuns(it, runMap?.get(it.id))));
              const tried = onScans
                ? fmt.plural(latestOf(runMap?.get(it.id) || []).length, 'scan')
                : (runMap?.get(it.id)?.length || 0) > 1
                  ? fmt.plural(runMap!.get(it.id)!.length, 'run')
                  : '';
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
        <RunSheet
          ctx={ctx}
          command={w.command}
          sessions={launching.sessions}
          only={launching.only}
          title={
            launching.rerun
              ? `Rerun ${w.command.label}`
              : `Run ${w.command.label} on ${fmt.plural(launching.sessions.length, 'session')}`
          }
          warn={
            launching.rerun
              ? undefined
              : launching.sessions.every((s) => complete.some((i) => i.id === s.id))
                ? COMPLETE_AGAIN
                : launching.again
                  ? STARTING_AGAIN
                  : undefined
          }
          canEdit={owner}
          onSave={(patch) => wl.update(patch)}
          launchWith={(targets, inputs) => ctx.api.launchList(w.id, targets, inputs)}
          onLaunched={(_c, r) => launched(r)}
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
        return `changed the task${d.kind && KINDS[d.kind] ? ` to ${KINDS[d.kind].label}` : ''}${d.command ? ` (${d.command})` : ''}`;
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
