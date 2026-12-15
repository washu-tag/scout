/* The download dialog: which scan types and formats of the selected sessions to download, and
 whether as one zip XNAT builds or in the download tab. */
import { useEffect, useMemo, useState } from 'react';
import type { Ctx } from './ctx';
import {
  ZIP_LIMIT,
  canPickFolder,
  downloadArchive,
  isLive,
  leftText,
  openDownloadTab,
  useDownloadFeed,
} from './downloads';
import { fmt } from './format';
import { errorText } from './http';
import { pool } from './pool';
import { isMr, isRoutine } from './scans';
import type { DownloadPlan, FileGroup, Scan, Session } from './types';
import { Failed, Icon, Modal, NotSearched, Notice, Tile, useLoad, useSessions } from './ui';

// Up to about 2 GB, one zip that XNAT builds from a download catalog; larger, the download tab.
// Every selected session is checked (its scan list and file listing, six at a time) up to
// CHECK_ALL; above that, CHECK_ALL picked at random stand in for the rest's sizes, XNAT searches
// every session's scan types, and XNAT reports the exact total for what is chosen.
const CHECK_ALL = 300;
const FORMAT_NAMES: Record<string, string> = {
  DICOM: 'DICOM',
  NIFTI: 'NIfTI',
  SNAPSHOTS: 'Snapshots',
  BIDS: 'BIDS',
  SECONDARY: 'Secondary',
};
const shuffled = <T,>(list: T[]) => {
  const a = [...list];
  for (let i = a.length - 1; i > 0; i--) {
    const j = Math.floor(Math.random() * (i + 1));
    [a[i], a[j]] = [a[j], a[i]];
  }
  return a;
};
interface Checked {
  s: Session;
  scans: Scan[];
  files: FileGroup[];
}
interface TypeTally {
  sessions: number;
  scans: number;
  bytes: Record<string, number>;
  // Every scan of this type is a localizer, a dose or protocol page, or holds no images.
  routine: boolean;
  // Whether the counts are of every session, not of those checked.
  exact: boolean;
}

export function useSessionFiles(ctx: Ctx, sessions: Session[] | null) {
  const [found, setFound] = useState<{ of: Session[] | null; rows: Checked[]; done: boolean }>({
    of: null,
    rows: [],
    done: false,
  });
  const { api } = ctx;
  useEffect(() => {
    if (!sessions) return undefined;
    const stop = new AbortController();
    const got: Checked[] = [];
    const order = sessions.length <= CHECK_ALL ? sessions : shuffled(sessions).slice(0, CHECK_ALL);
    const flush = (done: boolean) => setFound({ of: sessions, rows: [...got], done });
    const t = setInterval(() => flush(false), 400);
    pool(
      order,
      6,
      async (s) => {
        try {
          const [scans, files] = await Promise.all([
            api.scans(s.id),
            api.files(s.id).catch(() => []),
          ]);
          got.push({ s, scans, files });
        } catch {
          // Left out.
        }
      },
      { signal: stop.signal },
    ).then(() => {
      clearInterval(t);
      if (!stop.signal.aborted) flush(true);
    });
    return () => {
      stop.abort();
      clearInterval(t);
    };
  }, [api, sessions]);
  const { rows, done } = found.of === sessions ? found : { rows: [] as Checked[], done: false };
  const many = !!sessions && sessions.length > CHECK_ALL;
  const every = useLoad(
    () =>
      many && api.scanTypes ? api.scanTypes(sessions!.map((s) => s.id)) : Promise.resolve(null),
    [many, sessions?.map((s) => s.id).join()],
  );
  const data = useMemo(() => {
    if (!rows.length) return null;
    const types = new Map<string, TypeTally>();
    const held = new Map<string, Set<string>>();
    const formats = new Map<string, number>();
    for (const { s, scans, files } of rows) {
      const typeOf = new Map(scans.map((x) => [x.id, x.type || x.desc]));
      for (const x of scans) {
        const k = x.type || x.desc;
        if (!k) continue;
        const t = types.get(k) || { sessions: 0, scans: 0, bytes: {}, routine: true, exact: !many };
        held.set(k, (held.get(k) || new Set()).add(s.id));
        t.sessions = held.get(k)!.size;
        t.scans++;
        t.routine &&= isRoutine(x);
        types.set(k, t);
      }
      for (const g of files) {
        if (g.kind !== 'scan') continue;
        const t = types.get(typeOf.get(g.owner) || '');
        if (!t) continue;
        t.bytes[g.label] = (t.bytes[g.label] || 0) + g.size;
        formats.set(g.label, (formats.get(g.label) || 0) + g.size);
      }
    }
    // Above CHECK_ALL, XNAT's count of every session's types, with the sample's sizes; a type
    // the sample missed counts as not routine.
    for (const e of every.data?.types || []) {
      const t = types.get(e.type);
      types.set(e.type, {
        sessions: e.sessions,
        scans: e.scans,
        bytes: t?.bytes || {},
        routine: t?.routine ?? false,
        exact: true,
      });
    }
    return {
      sampled: rows.length,
      all: (sessions?.length ?? 0) <= CHECK_ALL,
      types: [...types].sort((a, b) => b[1].sessions - a[1].sessions || a[0].localeCompare(b[0])),
      formats: [...formats].sort((a, b) => b[1] - a[1]),
      partial: every.data?.partial || [],
    };
  }, [rows, sessions?.length, many, every.data]);
  return {
    data,
    loading: !done || (many && !!api.scanTypes && every.loading),
    typesError: every.error,
    checked: rows.length,
    of: Math.min(sessions?.length ?? 0, CHECK_ALL),
    error:
      done && !rows.length && sessions?.length
        ? new Error('XNAT did not list any of these sessions.')
        : null,
  };
}
const OUTSIDE = 'Opens in a new tab.';
type Phase =
  | { step: 'choose' }
  | { step: 'preparing' }
  | { step: 'tab'; url: string; id: string }
  | { step: 'started'; size: number; sample: boolean }
  | { step: 'error'; message: string };

export function DownloadModal({
  ctx,
  ids,
  scanType,
  onClose,
}: {
  ctx: Ctx;
  ids: string[];
  scanType?: string;
  onClose: () => void;
}) {
  const resolved = useSessions(ctx.api, ids);
  const sessions = useMemo(
    () => ids.map((id) => resolved.map.get(id)).filter((s): s is Session => !!s),
    [ids, resolved.map],
  );
  const plans = useSessionFiles(ctx, resolved.loading ? null : sessions);
  const feed = useDownloadFeed();
  const [types, setTypes] = useState<Set<string> | null>(null);
  const [fmts, setFmts] = useState<Set<string> | null>(null);
  const [layout, setLayout] = useState('session');
  const [simplified, setSimplified] = useState(true);
  const [q, setQ] = useState('');
  const [phase, setPhase] = useState<Phase>({ step: 'choose' });
  const [measured, setMeasured] = useState<{ key: string; size: number } | null>(null);
  // Until the user changes them, the choices follow what has been found so far.
  const allTypes = plans.data ? plans.data.types.map(([k]) => k) : [];
  const routine = new Set(
    plans.data ? plans.data.types.filter(([, t]) => t.routine).map(([k]) => k) : [],
  );
  const allFmts = plans.data ? plans.data.formats.map(([k]) => k) : [];
  const defaultTypes = new Set(
    scanType && allTypes.includes(scanType) ? [scanType] : allTypes.filter((k) => !routine.has(k)),
  );
  const defaultFmts = new Set(allFmts.includes('DICOM') ? ['DICOM'] : allFmts.slice(0, 1));
  const localizers = sessions.some(isMr) && routine.size > 0;
  const chosen = types || defaultTypes;
  const chosenFmts = fmts || defaultFmts;
  const scale =
    plans.data && !plans.data.all && plans.data.sampled ? sessions.length / plans.data.sampled : 1;
  const bytesOf = (t: TypeTally) =>
    Object.entries(t.bytes).reduce((a, [f, n]) => a + (chosenFmts.has(f) ? n : 0), 0);
  const picked = plans.data ? plans.data.types.filter(([k]) => chosen.has(k)) : [];
  const listed = picked.reduce((a, [, t]) => a + bytesOf(t), 0) * scale;
  const planKey = JSON.stringify([[...chosen].sort(), [...chosenFmts].sort(), layout, simplified]);
  // Sampled selections get XNAT's exact size once the choices have been still for a moment.
  const { api } = ctx;
  useEffect(() => {
    const [scanTypes, formats, layoutNow, simplifiedNow] = JSON.parse(planKey) as [
      string[],
      string[],
      string,
      boolean,
    ];
    if (scale === 1 || plans.loading || !scanTypes.length || !formats.length || !api.archiveSize)
      return undefined;
    const archiveSize = api.archiveSize;
    let live = true;
    const t = setTimeout(
      () =>
        archiveSize({
          sessions: sessions.map((s) => s.id),
          scanTypes,
          formats,
          layout: layoutNow,
          simplified: simplifiedNow,
        }).then(
          (r) => {
            if (live && r && r.size) setMeasured({ key: planKey, size: r.size });
          },
          () => {},
        ),
      800,
    );
    return () => {
      live = false;
      clearTimeout(t);
    };
  }, [planKey, plans.loading, scale, api, sessions]);
  const exact = measured && measured.key === planKey ? measured.size : null;
  const estimate = exact || listed;
  const exactNow = exact != null || (scale === 1 && !plans.loading);
  const scanCount = Math.round(
    picked.reduce((a, [, t]) => a + (t.exact ? t.scans : t.scans * scale), 0),
  );
  const projects = new Set(sessions.map((s) => s.project)).size;
  const shown = plans.data
    ? plans.data.types.filter(
        ([k]) => !q.trim() || k.toLowerCase().includes(q.trim().toLowerCase()),
      )
    : [];
  const toggle = (set: Set<string>, setter: (s: Set<string>) => void, k: string) => {
    const n = new Set(set);
    if (n.has(k)) n.delete(k);
    else n.add(k);
    setter(n);
  };
  const name =
    sessions.length === 1
      ? `${sessions[0].label}.zip`
      : `data-explorer-${sessions.length}-sessions-${new Date().toISOString().slice(0, 10)}.zip`;
  const ready = chosen.size > 0 && chosenFmts.size > 0;
  const large = estimate > ZIP_LIMIT;
  const folder = canPickFolder();
  const live = ctx.api.routed;
  const plan = (): DownloadPlan => ({
    sessions: sessions.map((s) => s.id),
    scanTypes: [...chosen],
    formats: [...chosenFmts],
    layout,
    simplified,
  });
  // Opens the download tab within the click, at its final address: inside the launchpad the
  // browser gives no handle to a new window, so it can't be pointed somewhere later. The plan is
  // saved meanwhile, and the tab waits for it.
  const openTab = (mode: 'folder' | 'parts') => {
    const id = ctx.api.downloadId();
    const saving = ctx.api.createDownload({ ...plan(), mode, id });
    if (!ctx.api.routed) {
      saving.then(
        () => {
          onClose();
          ctx.toggleSel(
            sessions.map((s) => s.id),
            false,
          );
          openDownloadTab(ctx, id);
        },
        (e) => setPhase({ step: 'error', message: errorText(e) }),
      );
      return;
    }
    openDownloadTab(ctx, id);
    setPhase({ step: 'tab', url: ctx.href({ view: 'download', download: id }), id });
    saving.catch((e) => setPhase({ step: 'error', message: errorText(e) }));
  };
  const start = async () => {
    setPhase({ step: 'preparing' });
    try {
      const { size, href } = await downloadArchive(ctx, plan(), name);
      if (ctx.api.recordsZips())
        ctx.api.createDownload({ ...plan(), mode: 'zip', size: size || null }).catch(() => {});
      setPhase({ step: 'started', size: size || estimate, sample: !href });
    } catch (e) {
      setPhase({ step: 'error', message: errorText(e) });
    }
  };
  const title =
    sessions.length === 1
      ? `Download ${sessions[0].label}`
      : `Download ${fmt.plural(sessions.length, 'session')}`;

  if (phase.step !== 'choose') {
    const body =
      phase.step === 'preparing' ? (
        <div className="dl-state">
          <span className="spin" aria-hidden="true" />
          <h3>
            {'Gathering '}
            {fmt.plural(scanCount, 'scan')}
          </h3>
        </div>
      ) : phase.step === 'tab' ? (
        (() => {
          // The download tab reports here as it goes, so this dialog follows it.
          const m = feed.messages.get(phase.id);
          const done = m?.status === 'done';
          const cancelled = m?.status === 'cancelled';
          const on = done || cancelled || isLive(feed, phase.id);
          const pct =
            m && m.bytesTotal
              ? Math.min(100, Math.floor((100 * (m.bytesDone || 0)) / m.bytesTotal))
              : 0;
          const left =
            m && m.speed && m.speed > 0
              ? ((m.bytesTotal ?? 0) - (m.bytesDone ?? 0)) / m.speed
              : null;
          const line =
            !on || !m
              ? ''
              : m.status === 'listing'
                ? `Listing files: ${fmt.num(m.filesDone || 0)} of ${fmt.plural(m.filesTotal || 0, 'session')}`
                : m.status === 'ready'
                  ? m.parts
                    ? 'Download the zip parts from the download tab.'
                    : 'Choose a folder in the download tab to start.'
                  : m.status === 'running'
                    ? `${fmt.bytes(m.bytesDone || 0)} of ${fmt.bytes(m.bytesTotal || 0)}${m.speed ? ` · ${fmt.bytes(m.speed)}/s` : ''}${left != null ? ` · ${leftText(left)}` : ''}`
                    : m.status === 'paused'
                      ? 'Paused in the download tab.'
                      : m.status === 'done'
                        ? `${fmt.plural(m.filesDone || 0, m.parts ? 'zip part' : 'file')} saved.`
                        : '';
          return (
            <div className="dl-state">
              <Tile
                tone={done ? 'emerald' : cancelled ? 'slate' : 'indigo'}
                icon={done ? 'check' : 'download'}
              />
              <h3>
                {done
                  ? 'Download finished'
                  : cancelled
                    ? 'Download cancelled'
                    : 'Your download opened in a new tab'}
              </h3>
              {on && (m?.status === 'running' || m?.status === 'paused') && (
                <span
                  className="progress dm-bar dl-mirror"
                  role="progressbar"
                  aria-valuenow={pct}
                  aria-valuemin={0}
                  aria-valuemax={100}
                  aria-label="Download progress"
                >
                  <i style={{ width: pct + '%' }} />
                </span>
              )}
              {line && <p className="muted num">{line}</p>}
              {!done && !cancelled && !on && (
                <p className="muted dl-note">
                  {"If you don't see it, "}
                  <a href={phase.url} target="_blank" rel="noopener">
                    open the download tab
                  </a>
                  .
                </p>
              )}
            </div>
          );
        })()
      ) : phase.step === 'started' ? (
        <div className="dl-state">
          <Tile tone="emerald" icon="check" />
          <h3>{phase.sample ? 'Your zip would download now' : 'Your download has started'}</h3>
          <p className="mono dl-name">{name}</p>
          <p className="muted">
            {phase.size ? `${fmt.bytes(phase.size)} · ` : ''}
            {fmt.plural(sessions.length, 'session')}
            {phase.sample ? '. Sample data has no files.' : ''}
          </p>
        </div>
      ) : (
        <div className="dl-state">
          <Tile tone="rose" icon="alert" />
          <h3>The download could not start</h3>
          <p className="muted">{phase.message}</p>
        </div>
      );
    const foot = (
      <>
        <span />
        <span className="actions">
          {phase.step === 'error' && (
            <button className="btn" onClick={() => setPhase({ step: 'choose' })}>
              Back
            </button>
          )}
          {phase.step === 'tab' && (
            <button
              className="btn"
              onClick={() => {
                onClose();
                ctx.nav({ view: 'downloads' });
              }}
            >
              See downloads
            </button>
          )}
          <button className="btn primary" disabled={phase.step === 'preparing'} onClick={onClose}>
            {phase.step === 'tab' ? 'Close' : 'Done'}
          </button>
        </span>
      </>
    );
    return (
      <Modal title={title} wide onClose={onClose} foot={foot}>
        {body}
      </Modal>
    );
  }

  const off = !ready || plans.loading || !sessions.length;
  const foot = (
    <>
      <span className="muted dl-foot">
        {!ready ? (
          'Choose at least one scan type and format.'
        ) : large ? (
          <>
            {exactNow ? '' : 'About '}
            {fmt.bytes(estimate)}
            {'. '}
            {folder
              ? `Resumes if it stops.${live ? ' ' + OUTSIDE : ''}`
              : `Splits into zips of about 2 GB.`}
          </>
        ) : (
          <>
            {'One zip · '}
            {estimate ? `${exactNow ? '' : 'about '}${fmt.bytes(estimate)}` : 'size from XNAT'}
          </>
        )}
      </span>
      <span className="actions">
        <button className="btn" onClick={onClose}>
          Cancel
        </button>
        {large ? (
          <>
            <button className="btn" disabled={off} onClick={start}>
              One zip
            </button>
            <button
              className="btn primary"
              disabled={off}
              title={folder && live ? OUTSIDE : undefined}
              onClick={() => openTab(folder ? 'folder' : 'parts')}
            >
              <Icon name={folder ? 'folder' : 'download'} />
              {folder ? 'Download to a folder' : 'Download in parts'}
            </button>
          </>
        ) : (
          <>
            {folder && (
              <button
                className="btn"
                disabled={off}
                title={live ? OUTSIDE : undefined}
                onClick={() => openTab('folder')}
              >
                <Icon name="folder" />
                To a folder
              </button>
            )}
            <button className="btn primary" disabled={off} onClick={start}>
              <Icon name="download" />
              Download zip
            </button>
          </>
        )}
      </span>
    </>
  );
  return (
    <Modal title={title} wide onClose={onClose} foot={foot}>
      <div className="dl-summary">
        <div>
          <b className="num">{fmt.num(sessions.length)}</b>
          <span>
            {sessions.length === 1 ? 'session' : 'sessions'}
            {projects > 1 ? ` in ${projects} projects` : ''}
          </span>
        </div>
        <div>
          <b className="num">{plans.data ? fmt.num(scanCount) : '…'}</b>
          <span>scans chosen</span>
        </div>
        <div>
          <b className="num">{plans.data ? (estimate ? fmt.bytes(estimate) : '—') : '…'}</b>
          <span>{exactNow ? 'in total' : plans.loading ? 'so far' : 'estimated'}</span>
        </div>
      </div>
      {resolved.missing.length > 0 && (
        <Notice kind="warning">
          <span>
            {fmt.plural(resolved.missing.length, 'session')}
            {resolved.missing.length === 1 ? ' is' : ' are'}
            {' no longer visible to you and will be left out.'}
          </span>
        </Notice>
      )}
      {resolved.error && <Failed error={resolved.error} />}
      {resolved.loading ? (
        <p className="muted dl-check-progress num">
          <span className="spin sm" aria-hidden="true" />
          {'Looking up '}
          {fmt.plural(ids.length, 'session')}…
        </p>
      ) : !sessions.length && !resolved.error ? (
        <Notice kind="info" icon="lock">
          None of these sessions is visible to you any longer.
        </Notice>
      ) : null}
      {plans.loading && sessions.length > 0 && (
        <p className="muted dl-check-progress num">
          <span className="spin sm" aria-hidden="true" />
          {'Checking '}
          {fmt.num(plans.checked)}
          {' of '}
          {fmt.plural(plans.of, 'session')}
          {plans.of < sessions.length ? ' picked at random' : ''}…
        </p>
      )}
      {plans.error && <Failed error={plans.error} />}
      {plans.data && (
        <>
          <div>
            <span className="label">Format</span>
            {plans.data.formats.length ? (
              <div className="dl-formats" role="group" aria-label="Formats">
                {plans.data.formats.map(([k, n]) => (
                  <button
                    key={k}
                    className={`dl-fmt${chosenFmts.has(k) ? ' on' : ''}`}
                    aria-pressed={chosenFmts.has(k)}
                    onClick={() => toggle(chosenFmts, setFmts, k)}
                  >
                    <Icon name={chosenFmts.has(k) ? 'check' : 'plus'} />
                    <b>{FORMAT_NAMES[k] || k}</b>
                    <span className="muted num">{fmt.bytes(n * scale)}</span>
                  </button>
                ))}
              </div>
            ) : (
              <p className="muted" style={{ margin: 0 }}>
                These sessions have no scan files.
              </p>
            )}
          </div>
          <div>
            <div className="dl-head">
              <span className="label" style={{ margin: 0 }}>
                Scan types
              </span>
              <span className="dl-quick">
                <button className="link" onClick={() => setTypes(new Set(allTypes))}>
                  All
                </button>
                {localizers && (
                  <button
                    className="link"
                    onClick={() => setTypes(new Set(allTypes.filter((k) => !routine.has(k))))}
                  >
                    Without localizers
                  </button>
                )}
                <button className="link" onClick={() => setTypes(new Set())}>
                  None
                </button>
              </span>
            </div>
            {plans.data.types.length > 8 && (
              <div className="field" style={{ margin: '8px 0' }}>
                <Icon name="search" />
                <input
                  aria-label="Filter scan types"
                  placeholder="Filter scan types"
                  value={q}
                  onChange={(ev) => setQ(ev.target.value)}
                />
              </div>
            )}
            <div className="dl-types" role="group" aria-label="Scan types">
              {shown.map(([k, t]) => {
                const on = chosen.has(k);
                const of = t.exact ? sessions.length : (plans.data?.sampled ?? 0);
                const cover = t.sessions / Math.max(1, of);
                return (
                  <label key={k} className={`dl-type${on ? ' on' : ''}`}>
                    <input
                      type="checkbox"
                      className="check"
                      checked={on}
                      onChange={() => toggle(chosen, setTypes, k)}
                    />
                    <span className="dl-type-name trunc" title={k}>
                      {k}
                    </span>
                    {sessions.length > 1 && (
                      <>
                        <span
                          className="dl-cover"
                          title={`In ${t.sessions} of ${of} sessions${t.exact ? '' : ' checked'}`}
                        >
                          <i style={{ width: Math.round(cover * 100) + '%' }} />
                        </span>
                        <span className="muted num dl-cover-n">{Math.round(cover * 100)}%</span>
                      </>
                    )}
                    <span className="muted num">
                      {fmt.plural(t.exact ? t.scans : Math.round(t.scans * scale), 'scan')}
                    </span>
                    <span className="num dl-size">
                      {bytesOf(t) ? fmt.bytes(bytesOf(t) * scale) : '—'}
                    </span>
                  </label>
                );
              })}
              {!shown.length && (
                <p className="muted" style={{ margin: '8px 12px' }}>
                  No scan types match.
                </p>
              )}
            </div>
            <NotSearched types={plans.data.partial} />
            {plans.typesError && <Failed error={plans.typesError} />}
            {scale > 1 && (
              <p className="muted dl-note">
                {plans.data.types.some(([, t]) => t.exact) ? 'Sizes from ' : 'Scan types from '}
                {fmt.num(plans.data.sampled)}
                {' of '}
                {fmt.num(sessions.length)}
                {' sessions, picked at random.'}
                {exact ? '' : ' Working out the exact total…'}
              </p>
            )}
          </div>
          <div>
            <span className="label">Folders in the zip</span>
            <div className="dl-layout" role="radiogroup" aria-label="Folders">
              {[
                ['session', 'By session', 'session/scans/…'],
                ['project', 'By project and subject', 'project/subject/session/scans/…'],
              ].map(([k, l, d]) => (
                <label key={k} className={`radio-card${layout === k ? ' on' : ''}`}>
                  <input
                    type="radio"
                    name="dl-layout"
                    checked={layout === k}
                    onChange={() => setLayout(k)}
                  />
                  <span>
                    <b>{l}</b>
                    <span className="mono" style={{ fontSize: '12px' }}>
                      {d}
                    </span>
                  </span>
                </label>
              ))}
            </div>
            <label className="dl-check">
              <input
                type="checkbox"
                className="check"
                checked={simplified}
                onChange={() => setSimplified(!simplified)}
              />
              {'Name scan folders by number and type, such as '}
              <span className="mono">3-{(picked[0] && picked[0][0]) || 'T1'}</span>
            </label>
          </div>
        </>
      )}
    </Modal>
  );
}
