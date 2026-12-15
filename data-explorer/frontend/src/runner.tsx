/* Working through a worklist one session at a time: its task beside the session's page, except
 scan QC, whose task shows the session's scans itself. */
import { useCallback, useEffect, useImperativeHandle, useRef, useState } from 'react';
import type { Ref } from 'react';
import type { Ctx } from './ctx';
import { ScanView, SessionDetail, maySetQuality, useAnnotations } from './session';
import { OutLink, WorkstationModal, openWorkstation, xnatHref } from './links';
import { ImageViewer } from './viewer';
import { fmt } from './format';
import { viewable } from './dicom';
import { xnatProject } from './inactive';
import { remember } from './lists';
import { RunSheet } from './process';
import { COMPLETE_AGAIN, STARTING_AGAIN, RunPanel, RunTable, useScanNames } from './runview';
import { launchSummary } from './runs';
import {
  RERUN,
  RUN,
  WAITING,
  byScan,
  latestOf,
  canStartAgain,
  itemRuns,
  ownRuns,
  runState,
  scansToRerun,
  scansToStart,
  summary,
  whyNotStarted,
} from './runmodel';
import type { Launched, Run, Scan, Session, Tone } from './types';
import { Avatar, Failed, Gone, Icon, Loading, Pill, Thumb, Tile, useLoad } from './ui';
import {
  Bar,
  nameOf,
  progress,
  status,
  takeNext,
  type Item,
  type ItemBody,
  type Known,
  type OpenWorklist,
  type Runs,
} from './worklists';

interface PanelHandle {
  verdict?: (v: 'pass' | 'fail') => void;
  key?: (ev: KeyboardEvent) => void;
  found?: number;
}

const QUALITY: [string, string, Tone][] = [
  ['usable', 'Usable', 'emerald'],
  ['questionable', 'Questionable', 'amber'],
  ['unusable', 'Unusable', 'rose'],
];

/* ---------- working through one session ---------- */
export function Runner({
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
  const p = progress(w, runs.runs);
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
  const below = !!ctx.route.scan || w.kind !== 'qc';
  const [label, tone] = status(w, item, runs.runs?.get(item.id));
  const run = WAITING.includes(label)
    ? undefined
    : summary(ownRuns(item, itemRuns(item, runs.runs?.get(item.id))));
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
            <div className="detail-in" style={below ? { paddingBottom: 0 } : undefined}>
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
                  key={item.id}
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
              below && (
                <SessionDetail
                  key={session.id + rev}
                  ctx={ctx}
                  session={session}
                  tab={w.kind === 'process' ? 'files' : undefined}
                />
              )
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
  useEffect(() => remember(session.id), [session.id]);
  const list = (scans.data || []).filter(viewable);
  const [ratings] = useState<Record<string, string>>(() => ({
    ...((item.qc && item.qc.scans) || {}),
  }));
  const [note, setNote] = useState((item.qc && item.qc.note) || '');
  const [at, setAt] = useState(0);
  const open = ctx.route.scan;
  const self = useRef<HTMLElement>(null);
  const rows = useRef<HTMLDivElement>(null);
  // Keys work as soon as the panel shows, wherever focus was before.
  useEffect(() => {
    if (!/INPUT|TEXTAREA|SELECT/.test(document.activeElement?.tagName || ''))
      self.current?.focus({ preventScroll: true });
  }, []);
  // The cursor starts on the open scan, such as one in a link.
  const [placed, setPlaced] = useState<string | undefined>();
  const opened = list.findIndex((s) => s.id === open);
  if (open !== placed && opened >= 0) {
    setPlaced(open);
    setAt(opened);
  }
  useEffect(() => {
    rows.current?.children[at]?.scrollIntoView({ block: 'nearest' });
  }, [at, open]);
  // While a scan is open, moving the cursor opens the scan it lands on.
  const move = (n: number) => {
    const to = Math.max(0, Math.min(list.length - 1, n));
    setAt(to);
    if (open && list[to] && list[to].id !== open)
      ctx.nav({ ...ctx.route, scan: list[to].id }, true);
  };
  const value = (s: Scan) =>
    ctx.quality[session.id + '/' + s.id] || ratings[s.id] || s.quality || '';
  const may = maySetQuality(ctx, session);
  const saving = (s: Scan) => ctx.savingQuality.has(session.id + '/' + s.id);
  const rate = (s: Scan, v: string) => {
    if (readOnly || !may || saving(s)) return;
    void ctx.setQuality(session.id, s.id, v, true);
  };
  const verdict = (v: 'pass' | 'fail') => {
    if ([...ctx.savingQuality].some((k) => k.startsWith(session.id + '/'))) {
      ctx.toast('Saving the ratings first. Try again in a moment.');
      return;
    }
    if (!scans.data) {
      ctx.toast(
        scans.error
          ? "Couldn't read the scans, so no verdict was saved."
          : 'Reading the scans first. Try again in a moment.',
      );
      return;
    }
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
        move(at + (k === 'j' ? 1 : -1));
      }
      if (k === 'o' && list[at]) {
        ev.preventDefault();
        ctx.nav({ ...ctx.route, scan: list[at].id });
      }
      if (['1', '2', '3'].includes(k) && list[at]) {
        ev.preventDefault();
        rate(list[at], QUALITY[+k - 1][0]);
        move(at + 1);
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
  const cur = list[at];
  const labelOf = (v: string) => (QUALITY.find((q) => q[0] === v) || [])[1];
  return (
    <section className="panel task-panel" aria-label="Scan QC" ref={self} tabIndex={-1}>
      <div className="p-row">
        <h3 style={{ margin: 0 }}>
          <Icon name="check" />
          {' Scan QC'}
        </h3>
        {!readOnly && (
          <span className="muted" style={{ fontSize: '12.5px' }}>
            <kbd>J</kbd> <kbd>K</kbd>
            {' move · '}
            <kbd>O</kbd>
            {' scan page · '}
            {may && (
              <>
                <kbd>1</kbd> <kbd>2</kbd> <kbd>3</kbd>
                {' rate · '}
              </>
            )}
            <kbd>P</kbd>
            {' pass · '}
            <kbd>F</kbd>
            {' fail'}
          </span>
        )}
      </div>
      {scans.loading && <Loading what="scans" />}
      {scans.error && <Failed error={scans.error} />}
      {cur && (
        <div className={`qc-one${open ? ' open' : ''}`}>
          <div className="qc-main">
            <div className="qc-rate">
              <span className="qc-at">
                <span className="num muted">
                  {'Scan '}
                  {at + 1}
                  {' of '}
                  {list.length}
                </span>
                <b className="trunc">
                  {cur.id}
                  {' · '}
                  {cur.desc}
                </b>
              </span>
              {may && (
                <span className="seg" role="radiogroup" aria-label={`Quality of scan ${cur.id}`}>
                  {QUALITY.map(([v, l, t], qi) => (
                    <button
                      key={v}
                      role="radio"
                      disabled={readOnly || saving(cur)}
                      aria-checked={value(cur) === v}
                      className={value(cur) === v ? `on q-${t}` : ''}
                      onClick={() => rate(cur, v)}
                      title={`${l} (${qi + 1})`}
                    >
                      {l}
                    </button>
                  ))}
                </span>
              )}
            </div>
            {!open && (
              <ImageViewer
                ctx={ctx}
                session={session}
                scan={cur}
                onScanPage={() => ctx.nav({ ...ctx.route, scan: cur.id })}
              />
            )}
          </div>
          <div className="qc-list" ref={rows} role="list" aria-label="Scans">
            {list.map((s, n) => (
              <div key={s.id} role="listitem" className={`qc-row${n === at ? ' on' : ''}`}>
                <button
                  className="qc-open"
                  aria-label={`Scan ${s.id}, ${s.desc}`}
                  aria-current={n === at ? 'true' : undefined}
                  onClick={() => move(n)}
                >
                  <span className="qc-thumb">
                    <Thumb api={ctx.api} sessionId={session.id} scan={s} />
                  </span>
                  <span className="row-main">
                    <span className="trunc qc-name">
                      {s.id}
                      {' · '}
                      {s.desc}
                    </span>
                    <span className="row-l2">
                      {labelOf(value(s)) || (may ? 'To rate' : '')}
                      {s.quality && ratings[s.id] && ratings[s.id] !== s.quality
                        ? ` · XNAT says ${s.quality}`
                        : ''}
                    </span>
                  </span>
                </button>
              </div>
            ))}
          </div>
        </div>
      )}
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
        </span>
      </div>
    </section>
  );
}

function AnnotatePanel({
  ctx,
  session,
  recheck,
  ref,
}: {
  ctx: Ctx;
  session: Session;
  recheck: () => void;
  ref: Ref<PanelHandle>;
}) {
  const scans = useLoad(() => ctx.api.scans(session.id), [session.id]);
  const found = useAnnotations(ctx, session, scans.data);
  const name = new Map((scans.data || []).map((s) => [s.id, s.desc]));
  const [ws, setWs] = useState(false);
  const away = useRef(false);
  useImperativeHandle(ref, () => ({ found: found.length }), [found.length]);
  // Back from XNAT Workstation: look again for what was saved there.
  useEffect(() => {
    const back = () => {
      if (!away.current) return;
      away.current = false;
      recheck();
    };
    window.addEventListener('focus', back);
    return () => window.removeEventListener('focus', back);
  }, [recheck]);
  return (
    <section className="panel task-panel" aria-label="Annotations">
      <div className="p-row">
        <h3 style={{ margin: 0 }}>
          <Icon name="layers" />
          {' Annotations'}
        </h3>
        <span className="actions">
          <button className="btn sm" onClick={recheck}>
            Check again
          </button>
          <button
            className="btn sm primary"
            onClick={() => {
              away.current = true;
              openWorkstation(ctx, session, undefined, () => setWs(true));
            }}
          >
            <Icon name="desktop" />
            Open in XNAT Workstation
          </button>
        </span>
      </div>
      {scans.loading ? (
        <Loading what="scans" />
      ) : scans.error ? (
        <Failed error={scans.error} />
      ) : found.length ? (
        <div className="list">
          {found.map((a) => (
            <div key={a.scan.id} className="li">
              <Tile tone="rose" icon="layers" />
              <span className="row-main">
                <span style={{ fontWeight: 600 }}>
                  {a.kind}
                  {' · Scan '}
                  {a.scan.id}
                </span>
                <span className="row-l2">
                  {a.source
                    ? `on scan ${a.source}${name.get(a.source) ? ' · ' + name.get(a.source) : ''}`
                    : a.scan.desc}
                </span>
              </span>
            </div>
          ))}
        </div>
      ) : (
        <p className="muted" style={{ margin: 0, fontSize: '14px' }}>
          None yet.
        </p>
      )}
      {ws && (
        <WorkstationModal
          ctx={ctx}
          session={session}
          onClose={() => {
            setWs(false);
            if (ctx.api.annotated) {
              ctx.api.annotated(session.id);
              recheck();
            }
          }}
        />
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
  // What the run sheet runs on, fixed when it opens: for a scan command, exactly these scans.
  const [launching, setLaunching] = useState<{
    only?: Record<string, string[]>;
    warn?: string;
  } | null>(null);
  const all = runs.runs?.get(session.id) || [];
  const [state] = runState(item, all);
  const shown = itemRuns(item, all);
  // Why this session's runs aren't known yet: still being read, or XNAT failed to list them.
  const project = xnatProject(session);
  const unknown = !runs.runs
    ? runs.error
      ? runs.error.message
      : 'Reading the runs…'
    : runs.failed.includes(project)
      ? `XNAT did not list the runs in ${project}.`
      : '';
  const onScans = w.command?.level === 'scan';
  const scanNames = useScanNames(ctx, session, onScans);
  const failedScans = scansToRerun(item, all);
  const again = canStartAgain(item, all, onScans);
  const openSheet = () =>
    setLaunching({
      only:
        onScans && (again || failedScans.length > 0)
          ? { [session.id]: again ? scansToStart(item, all) : failedScans }
          : undefined,
      warn: state === 'Complete' ? COMPLETE_AGAIN : again ? STARTING_AGAIN : undefined,
    });
  const failedRun = latestOf(shown).find((r) => RUN(r)[0] === 'Failed')?.id ?? null;
  // The failed run opens once the runs are read, unless the reader picked one first.
  const [picked, setPicked] = useState<Run['id'] | null>(failedRun);
  const [chosen, setChosen] = useState(failedRun !== null);
  if (!chosen && failedRun !== null) {
    setChosen(true);
    setPicked(failedRun);
  }
  const runStatus = run?.status;
  const ended = run?.phase === 'final';
  const prev = useRef(runStatus);
  useEffect(() => {
    if (runStatus && prev.current !== runStatus && ended) refresh();
    prev.current = runStatus;
  }, [runStatus, ended, refresh]);
  const launched = (r: Launched) => {
    setLaunching(null);
    wl.reload();
    ctx.worklists.reload();
    ctx.toast(launchSummary(r));
    runs.reload();
  };
  const since = fmt.rel(item.launchedAt);
  const open = shown.find((r) => r.id === picked) || null;
  const what = (r: Run) =>
    r.scan ? (
      <>
        {`Scan ${r.scan}`}
        {scanNames.get(r.scan) && <span className="muted"> · {scanNames.get(r.scan)}</span>}
      </>
    ) : (
      'Session'
    );
  return (
    <section className="panel task-panel" aria-label="Processing">
      <div className="p-row">
        <h3 style={{ margin: 0 }}>
          <Icon name="orchestrator" /> {w.command ? w.command.label : 'No command'}
        </h3>
        {w.command &&
          ctx.me.canLaunch &&
          !unknown &&
          (state === 'Not run' ||
            state === 'Complete' ||
            again ||
            (RERUN.includes(state) && (!onScans || failedScans.length > 0))) && (
            <button className="btn sm primary" onClick={openSheet}>
              {state === 'Not run'
                ? 'Run on this session'
                : again
                  ? 'Run again'
                  : onScans && failedScans.length
                    ? 'Rerun unfinished scans'
                    : RERUN.includes(state)
                      ? 'Rerun'
                      : 'Run again'}
            </button>
          )}
      </div>
      {!run && (
        <p className="muted" style={{ margin: 0, fontSize: '13.5px' }}>
          {unknown ||
            (state === 'Starting'
              ? `Launched ${since}. Waiting to start.`
              : state === 'Did not start'
                ? `Launched ${since}, but it didn't start: ${whyNotStarted(item)} `
                : 'Not run yet.')}
          {!unknown && state === 'Did not start' && (
            <OutLink
              ctx={ctx}
              href={xnatHref(ctx, `/data/experiments/${session.id}?format=html`)}
              cls="link"
            >
              See why in the legacy view
            </OutLink>
          )}
        </p>
      )}
      {shown.length > 0 && (
        <RunTable
          ctx={ctx}
          runs={byScan(shown)}
          cols={[[onScans ? 'Scan' : 'Run', what]]}
          picked={picked}
          onPick={(r) => {
            setChosen(true);
            setPicked(picked === r.id ? null : r.id);
          }}
          name={(u) => nameOf(w, u) || u}
        />
      )}
      {open && (
        <RunPanel
          key={open.id}
          ctx={ctx}
          run={open}
          title={<b>{what(open)}</b>}
          project={xnatProject(session)}
          onChanged={runs.reload}
        />
      )}
      {launching && w.command && (
        <RunSheet
          ctx={ctx}
          command={w.command}
          sessions={[session]}
          only={launching.only}
          title={`Run ${w.command.label}`}
          warn={launching.warn}
          canEdit={w.role === 'owner'}
          onSave={(patch) => wl.update(patch)}
          launchWith={(targets, inputs) => ctx.api.launchList(w.id, targets, inputs)}
          onLaunched={(_c, r) => launched(r)}
          onClose={() => setLaunching(null)}
        />
      )}
    </section>
  );
}
