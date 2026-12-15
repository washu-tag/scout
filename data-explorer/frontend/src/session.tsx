/* A session's page: its scans, files, derived data and runs, one scan's page, and the DICOM
 header of a scan. */
import { useEffect, useState } from 'react';
import type { CSSProperties, Dispatch, ReactNode, SetStateAction } from 'react';
import type { Ctx } from './ctx';
import {
  ANNOTATION_NAME,
  annotationKind,
  annotations,
  contents,
  dicomFiles,
  referencedSeries,
  viewable,
  type Annotation,
} from './dicom';
import { fmt } from './format';
import { projectRoles, xnatProject } from './inactive';
import { OutLink, WorkstationModal, openWorkstation, xnatHref } from './links';
import { pool } from './pool';
import { remember } from './lists';
import { RunMenu } from './process';
import { SessionRuns, launchSummary, pendingOf, type Pending } from './runs';
import { bySeries, isRoutine } from './scans';
import type { DicomTag, FileEntry, FileGroup, Scan, Session } from './types';
import { Failed, Icon, Loading, Mod, Modal, Pill, QTONE, Thumb, Tile, copy, useLoad } from './ui';
import type { Loaded } from './ui';
import { ImageViewer } from './viewer';
import { AddToWorklist } from './worklists';

interface HeaderLine {
  key: string;
  depth: number;
  hit: boolean;
  tag?: DicomTag;
  item?: number;
  open?: boolean;
}

const tagText = (t: DicomTag) => `${t.tag} ${t.name} ${t.value}`.toLowerCase();

// What a sequence or CSA header opens into; `item` is 0 for a CSA header's fields.
const parts = (t: DicomTag) =>
  t.items?.map((tags, i) => ({ item: i + 1, tags })) ??
  (t.fields ? [{ item: 0, tags: t.fields }] : []);

const within = (t: DicomTag, s: string): boolean => tagText(t).includes(s) || inside(t, s);
const inside = (t: DicomTag, s: string): boolean =>
  parts(t).some((p) => p.tags.some((c) => within(c, s)));

/** The header's rows as shown. A search keeps each match, the sequences on the way to it, and
    everything inside a matching sequence. */
function headerLines(
  tags: DicomTag[],
  s: string,
  isOpen: (key: string, found: boolean) => boolean,
): HeaderLine[] {
  const lines: HeaderLine[] = [];
  const walk = (list: DicomTag[], depth: number, base: string, all: boolean) => {
    for (const t of list) {
      const key = base + (t.tag || t.name);
      const hit = !!s && tagText(t).includes(s);
      const found = !!s && inside(t, s);
      if (!all && !hit && !found) continue;
      const ps = parts(t);
      const open = ps.length ? isOpen(key, found) : undefined;
      lines.push({ key, depth, hit, tag: t, open });
      if (open)
        ps.forEach((p, i) => {
          if (!all && !hit && !p.tags.some((c) => within(c, s))) return;
          const at = `${key}/${i}/`;
          if (p.item) lines.push({ key: at, depth: depth + 1, hit: false, item: p.item });
          walk(p.tags, depth + 1, at, all || hit);
        });
    }
  };
  walk(tags, 0, '', !s);
  return lines;
}

const sequenceNote = (t: DicomTag) =>
  t.fields
    ? fmt.plural(t.fields.length, 'field')
    : t.items
      ? t.items.length
        ? fmt.plural(t.items.length, 'item')
        : 'Empty'
      : t.vr === 'SQ'
        ? 'Items not listed by XNAT'
        : null;

const toggled = (keys: ReadonlySet<string>, key: string) => {
  const next = new Set(keys);
  if (!next.delete(key)) next.add(key);
  return next;
};

const NONE: ReadonlySet<string> = new Set();

// The header of one image in a series, as XNAT reads it from the archived file. Sequences start
// closed; a search opens the way to each match until its text changes.
export function DicomHeader({ ctx, session, scan }: { ctx: Ctx; session: Session; scan: Scan }) {
  const tags = useLoad(() => ctx.api.dicomHeader(session, scan), [session.id, scan.id]);
  const [q, setQ] = useState('');
  const [open, setOpen] = useState(NONE);
  const [flips, setFlips] = useState({ q: '', keys: NONE });
  const s = q.trim().toLowerCase();
  const all = tags.data || [];
  const flipped = flips.q === s ? flips.keys : NONE;
  const lines = headerLines(all, s, (key, found) =>
    s ? found !== flipped.has(key) : open.has(key),
  );
  const total = all.length;
  const matches = s ? all.filter((t) => within(t, s)).length : total;
  const toggle = (key: string) =>
    s ? setFlips({ q: s, keys: toggled(flipped, key) }) : setOpen(toggled(open, key));
  const tsv = () =>
    headerLines(all, s, () => true)
      .map(
        (l) =>
          '>'.repeat(l.depth) +
          (l.tag ? [l.tag.tag, l.tag.name, l.tag.vr, l.tag.value].join('\t') : `Item ${l.item}`),
      )
      .join('\n');
  return (
    <div className="dhv">
      <div className="dh-bar">
        <div className="field">
          <Icon name="search" />
          <input
            aria-label="Filter the DICOM header"
            placeholder="Tag, name or value"
            value={q}
            onChange={(ev) => setQ(ev.target.value)}
          />
        </div>
        <button
          className="btn"
          disabled={!matches}
          aria-label="Copy the tags shown"
          title="Copy the tags shown"
          onClick={() => copy(tsv(), ctx.toast)}
        >
          <Icon name="copy" />
          Copy
        </button>
      </div>
      <p className="muted num dh-note">
        {tags.data
          ? (s ? `${fmt.num(matches)} of ${fmt.plural(total, 'tag')}` : fmt.plural(total, 'tag')) +
            ' · '
          : ''}
        from one image of this series
      </p>
      {tags.loading && <Loading what="the DICOM header" />}
      {tags.error && <Failed error={tags.error} />}
      {tags.data && !all.length && (
        <p className="muted" style={{ margin: 0 }}>
          XNAT found no DICOM file in this scan.
        </p>
      )}
      {lines.length > 0 && (
        <div className="dh">
          <table>
            <thead>
              <tr>
                <th>Tag</th>
                <th>Name</th>
                <th className="dh-vr">VR</th>
                <th>Value</th>
              </tr>
            </thead>
            <tbody>
              {lines.map(({ key, depth, hit, tag: t, item, open }) => {
                const style = { '--d': depth } as CSSProperties;
                if (!t)
                  return (
                    <tr key={key} className="dh-item" style={style}>
                      <td colSpan={4}>Item {item}</td>
                    </tr>
                  );
                const note = sequenceNote(t);
                const cls = [open !== undefined && 'dh-seq', s && !hit && 'dh-ctx'];
                return (
                  <tr
                    key={key}
                    className={cls.filter(Boolean).join(' ') || undefined}
                    style={style}
                    onClick={open === undefined ? undefined : () => toggle(key)}
                  >
                    <td className="mono">
                      {open !== undefined && (
                        <button
                          className="dh-tog"
                          aria-expanded={open}
                          aria-label={`${open ? 'Hide' : 'Show'} the ${t.fields ? 'fields' : 'items'} in ${t.name || t.tag}`}
                        >
                          <Icon name={open ? 'down' : 'right'} />
                        </button>
                      )}
                      {t.tag}
                    </td>
                    <td>{t.name}</td>
                    <td className="mono dh-vr">{t.vr}</td>
                    <td className={note ? 'muted' : 'mono'}>{note ?? t.value}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
      {tags.data && all.length > 0 && !lines.length && (
        <p className="muted" style={{ margin: 0 }}>
          {'No tag matches “'}
          {q.trim()}
          {'”.'}
        </p>
      )}
    </div>
  );
}

export function DicomHeaderModal({
  ctx,
  session,
  scan,
  onClose,
}: {
  ctx: Ctx;
  session: Session;
  scan: Scan;
  onClose: () => void;
}) {
  return (
    <Modal
      title={`DICOM header · Scan ${scan.id}`}
      wide
      onClose={onClose}
      foot={
        <>
          <span className="muted trunc" style={{ fontSize: '13px' }}>
            {scan.desc}
          </span>
          <button className="btn primary" onClick={onClose}>
            Done
          </button>
        </>
      }
    >
      <DicomHeader ctx={ctx} session={session} scan={scan} />
    </Modal>
  );
}

/** Whether the reader may set a scan's quality in the session's project. */
export const maySetQuality = (ctx: Ctx, session: Session) => {
  const role = projectRoles(ctx.projects).get(xnatProject(session));
  return role === 'owner' || role === 'member';
};

export function QualitySelect({ ctx, session, scan }: { ctx: Ctx; session: Session; scan: Scan }) {
  const sessionId = session.id;
  const q = ctx.quality[sessionId + '/' + scan.id] || scan.quality || '';
  if (!q) return null;
  if (!maySetQuality(ctx, session))
    return (
      <Pill tone={QTONE[q] || 'slate'}>
        <span>{q[0].toUpperCase() + q.slice(1)}</span>
      </Pill>
    );
  return (
    <span onClick={(ev) => ev.stopPropagation()}>
      <label className="sr" htmlFor={`q-${sessionId}-${scan.id}`}>
        {'Quality of scan '}
        {scan.id}
      </label>
      <select
        id={`q-${sessionId}-${scan.id}`}
        className={`q t-${QTONE[q] || 'slate'}`}
        value={q}
        disabled={ctx.savingQuality.has(sessionId + '/' + scan.id)}
        onChange={(ev) => ctx.setQuality(sessionId, scan.id, ev.target.value)}
      >
        {['usable', 'questionable', 'unusable'].map((v) => (
          <option key={v} value={v}>
            {v[0].toUpperCase() + v.slice(1)}
          </option>
        ))}
      </select>
    </span>
  );
}

/** A session's annotation scans, each with the scan it was drawn on: the one whose series its
 header refers to, else none. Reads only the annotations' headers, or ``only``'s. Sources are
 unknown until those are in. */
export function useAnnotations(
  ctx: Ctx,
  session: Session,
  scans: Scan[] | null | undefined,
  only?: string,
): Annotation[] {
  const found = annotations(scans || []).filter((a) => !only || a.scan.id === only);
  const read = useLoad(async () => {
    const sources = new Map<string, string | null>();
    await pool(found, 3, async (a) => {
      const refs = await ctx.api.dicomHeader(session, a.scan).then(referencedSeries, () => null);
      const drawnOn =
        refs && (scans || []).find((s) => s.id !== a.scan.id && s.uid && refs.has(s.uid));
      sources.set(a.scan.id, drawnOn?.id ?? null);
    });
    return sources;
  }, [session.id, found.map((a) => a.scan.id).join()]);
  return found.map((a) => ({ ...a, source: read.data?.get(a.scan.id) ?? null }));
}

export type SessionTab = 'scans' | 'files' | 'derived' | 'runs';

export function SessionDetail({
  ctx,
  session,
  tab: first,
}: {
  ctx: Ctx;
  session: Session;
  tab?: SessionTab;
}) {
  // Bumped when one of the session's runs ends, which may have added to what it holds.
  const [rev, setRev] = useState(0);
  // Once the session's runs have been shown, they stay watched on every tab, so the page reads
  // the session again when one of them ends.
  const [watching, setWatching] = useState(false);
  const scans = useLoad(() => ctx.api.scans(session.id), [session.id], {
    refresh: rev,
    keep: true,
  });
  const extras = useLoad(() => ctx.api.extras(session.id), [session.id], {
    refresh: rev,
    keep: true,
  });
  const files = useLoad(() => ctx.api.files(session.id), [session.id], {
    refresh: rev,
    keep: true,
  });
  useEffect(() => remember(session.id), [session.id]);
  const x = extras.data || { assessors: [], resources: [] };
  const [tab, setTab] = useState<SessionTab>(first || 'scans');
  if (tab === 'runs' && !watching) setWatching(true);
  const [ws, setWs] = useState(false);
  const [header, setHeader] = useState<Scan | null>(null);
  const [adding, setAdding] = useState(false);
  const [pending, setPending] = useState<Pending | null>(null);
  const [picked, setPicked] = useState<string | null>(null);
  const list = scans.data || [];
  const shownScan =
    list.find((s) => s.id === picked) ||
    list.find((s) => viewable(s) && !isRoutine(s)) ||
    list.find(viewable);
  const marked = useAnnotations(ctx, session, scans.data);
  const drawn = new Map<string, string>();
  for (const a of marked)
    if (a.source) drawn.set(a.source, [drawn.get(a.source), a.kind].filter(Boolean).join(' · '));
  const inProject = ctx.route.view === 'project';
  const groups = files.data || [];
  const total = groups.reduce((a, g) => a + g.size, 0);
  const nFiles = groups.reduce((a, g) => a + g.files.length, 0);
  const sizeOf = (s: Scan) =>
    s.size ??
    (files.data
      ? groups.filter((g) => g.kind === 'scan' && g.owner === s.id).reduce((a, g) => a + g.size, 0)
      : null);
  const tabs: [SessionTab, string, number | undefined][] = [
    ['scans', 'Scans', scans.data?.length],
    ['files', 'Files', files.data ? nFiles : undefined],
    ['derived', 'Derived data', extras.data ? x.assessors.length : undefined],
    ['runs', 'Runs', undefined],
  ];
  return (
    <div className="detail-in s-detail">
      <div className="d-head">
        <div style={{ minWidth: 0 }}>
          <h2>{session.label}</h2>
          <div className="d-meta">
            <Mod m={session.modality} />
            {!inProject && (
              <button className="link" onClick={() => ctx.nav({ project: session.project })}>
                {ctx.projects.find((p) => p.id === session.project)?.name ?? session.project}
              </button>
            )}
            {inProject ? (
              <button
                className="link d-subject"
                onClick={() => ctx.nav({ project: session.project, subject: session.subjectId })}
              >
                {session.subjectLabel}
              </button>
            ) : (
              <span className="d-subject">{session.subjectLabel}</span>
            )}
            <span>{fmt.date(session.date)}</span>
            {session.type && <span>{session.type}</span>}
            {session.accession && (
              <span>
                {'Accession '}
                <span className="mono">{session.accession}</span>
              </span>
            )}
            {session.scanner && <span>{session.scanner}</span>}
            {scans.data && (
              <span className="num">
                {fmt.plural(scans.data.length, 'scan')}
                {files.data ? ` · ${fmt.bytes(total)}` : ''}
              </span>
            )}
          </div>
        </div>
        <div className="actions">
          {inProject && (
            <button className="btn" onClick={() => setAdding(true)}>
              <Icon name="plus" />
              Add to worklist
            </button>
          )}
          {ctx.me.showDownloads && (
            <button className="btn" onClick={() => ctx.openDownload([session.id])}>
              <Icon name="download" />
              Download
            </button>
          )}
          {ctx.me.canLaunch && (
            <RunMenu
              ctx={ctx}
              sessions={[session]}
              onLaunched={(command, r) => {
                setPending(pendingOf(command.label, session.id, r));
                setTab('runs');
                ctx.toast(launchSummary(r));
              }}
            />
          )}
          <button
            className="btn primary"
            onClick={() => openWorkstation(ctx, session, undefined, () => setWs(true))}
          >
            <Icon name="desktop" />
            Open in XNAT Workstation
          </button>
        </div>
      </div>
      {x.assessors.length > 0 && (
        <div className="chips">
          {x.assessors.map((a) => (
            <Pill key={a.id} tone={a.tone}>
              <Icon name="layers" />
              {a.type}
            </Pill>
          ))}
        </div>
      )}
      <div className="tabs-row">
        <div className="tabs" role="tablist" aria-label="Session sections">
          {tabs.map(([k, l, n]) => (
            <button
              key={k}
              role="tab"
              aria-selected={tab === k}
              className={tab === k ? 'on' : ''}
              onClick={() => setTab(k)}
            >
              {l}
              {n != null && <span className="n num">{fmt.num(n)}</span>}
            </button>
          ))}
        </div>
        <OutLink
          ctx={ctx}
          href={xnatHref(ctx, `/data/experiments/${session.id}?format=html`)}
          cls="link tab-link"
        >
          <Icon name="external" />
          Legacy view
        </OutLink>
      </div>
      {tab === 'scans' && (
        <div className="s-body">
          <div className="scanlist" role="list" aria-label="Scans">
            {scans.loading && <Loading what="scans" />}
            {scans.error && <Failed error={scans.error} />}
            {(scans.data || []).map((s) => {
              const size = sizeOf(s);
              const sub = [
                annotationKind(s) ? '' : s.type && s.type !== s.desc ? s.type : s.modality,
                contents(s, files.data ? dicomFiles(groups, s.id) : null),
                size ? fmt.bytes(size) : '',
              ].filter(Boolean);
              const marks = drawn.get(s.id);
              return (
                <div
                  key={s.id}
                  className={`srow${shownScan && shownScan.id === s.id ? ' on' : ''}`}
                  role="listitem"
                >
                  <button
                    className="srow-open"
                    onClick={() => setPicked(s.id)}
                    onDoubleClick={() => ctx.nav({ ...ctx.route, scan: s.id })}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter') {
                        e.preventDefault();
                        ctx.nav({ ...ctx.route, scan: s.id });
                      } else if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
                        const rows = [
                          ...(e.currentTarget
                            .closest('.scanlist')
                            ?.querySelectorAll<HTMLButtonElement>('.srow-open') || []),
                        ];
                        const next =
                          rows[rows.indexOf(e.currentTarget) + (e.key === 'ArrowDown' ? 1 : -1)];
                        if (next) {
                          e.preventDefault();
                          next.focus();
                          next.click();
                        }
                      }
                    }}
                    aria-pressed={!!shownScan && shownScan.id === s.id}
                    aria-label={`Show scan ${s.id}, ${s.desc}`}
                  >
                    <span className="thumb">
                      <Thumb api={ctx.api} sessionId={session.id} scan={s} />
                      {marks && <span className="badge tl">{marks}</span>}
                    </span>
                    <span className="row-main">
                      <span className="trunc scan-name">
                        {s.id}
                        {' · '}
                        {s.desc}
                      </span>
                      <span className="row-l2 num">{sub.join(' · ')}</span>
                    </span>
                  </button>
                  <QualitySelect ctx={ctx} session={session} scan={s} />
                  <button
                    className="btn ghost sm icon"
                    aria-label={`DICOM header of scan ${s.id}`}
                    title="DICOM header"
                    onClick={() => setHeader(s)}
                  >
                    <Icon name="list" />
                  </button>
                  {ctx.me.showDownloads && (
                    <button
                      className="btn ghost sm icon"
                      aria-label={`Download the ${s.type || s.desc} scans`}
                      title={`Download the ${s.type || s.desc} scans`}
                      onClick={() => ctx.openDownload([session.id], s.type || s.desc)}
                    >
                      <Icon name="download" />
                    </button>
                  )}
                </div>
              );
            })}
          </div>
          <div className="s-side">
            {shownScan && (
              <ImageViewer
                ctx={ctx}
                session={session}
                scan={shownScan}
                onScanPage={() => ctx.nav({ ...ctx.route, scan: shownScan.id })}
              />
            )}
          </div>
        </div>
      )}
      {tab === 'files' && <Files ctx={ctx} session={session} scans={scans.data} files={files} />}
      {(tab === 'runs' || watching) && (
        <div hidden={tab !== 'runs'}>
          <SessionRuns
            ctx={ctx}
            session={session}
            pending={pending}
            onLaunched={(p, r) => {
              setPending(p);
              ctx.toast(launchSummary(r));
            }}
            onEnded={() => {
              ctx.api.refresh(session.id);
              setRev((n) => n + 1);
            }}
          />
        </div>
      )}
      {tab === 'derived' && (
        <div className="panel">
          {x.assessors.length ? (
            <div className="list">
              {x.assessors.map((a) => (
                <div key={a.id} className="li">
                  <Tile tone={a.tone} icon="layers" />
                  <span className="row-main">
                    <span style={{ fontWeight: 600 }}>{a.type}</span>
                    <span className="row-l2">
                      {a.detail}
                      {a.by ? ` · ${a.by}` : ''}
                      {a.date ? ` · ${fmt.date(a.date)}` : ''}
                    </span>
                  </span>
                </div>
              ))}
            </div>
          ) : (
            <p className="muted" style={{ margin: 0, fontSize: '14px' }}>
              No segmentations, QC or other assessments yet.
            </p>
          )}
        </div>
      )}
      {adding && <AddToWorklist ctx={ctx} ids={[session.id]} onClose={() => setAdding(false)} />}
      {ws && <WorkstationModal ctx={ctx} session={session} onClose={() => setWs(false)} />}
      {header && (
        <DicomHeaderModal
          ctx={ctx}
          session={session}
          scan={header}
          onClose={() => setHeader(null)}
        />
      )}
    </div>
  );
}

// A download through the app with the user's own XNAT access, or a note in sample mode.
function Get({
  ctx,
  path,
  zip,
  label,
  children,
  cls = 'btn ghost sm',
}: {
  ctx: Ctx;
  path: string;
  zip?: boolean;
  label: string;
  children?: ReactNode;
  cls?: string;
}) {
  if (!ctx.me.showDownloads) return null;
  const href = ctx.api.downloadUrl(path, zip);
  return href ? (
    <a className={cls} href={href} download aria-label={label} title={label}>
      <Icon name="download" />
      {children}
    </a>
  ) : (
    <button
      className={cls}
      aria-label={label}
      title={label}
      onClick={() => ctx.toast('Downloads from XNAT in the live app.')}
    >
      <Icon name="download" />
      {children}
    </button>
  );
}

const PREVIEWABLE = /\.(txt|log|out|err|csv|tsv|json|md)$/i;

export const previewable = (name: string) => PREVIEWABLE.test(name);

/** A small file shown as plain text: markup in it, Markdown and JSON included, stays text. */
export function TextPreview({
  ctx,
  file,
  onClose,
}: {
  ctx: Ctx;
  file: FileEntry;
  onClose: () => void;
}) {
  const got = useLoad(() => ctx.api.text(file.path), [file.path]);
  const text = got.data && !got.data.tooLarge ? got.data.text : null;
  return (
    <Modal
      title={file.name}
      wide
      onClose={onClose}
      foot={
        <>
          <button
            className="btn ghost"
            disabled={!text}
            onClick={() => text && copy(text, ctx.toast)}
          >
            <Icon name="copy" />
            Copy
          </button>
          <span className="actions">
            <Get ctx={ctx} path={file.path} label={`Download ${file.name}`} cls="btn">
              Download
            </Get>
            <button className="btn primary" onClick={onClose}>
              Done
            </button>
          </span>
        </>
      }
    >
      {got.loading && <Loading what={file.name} />}
      {got.error && <Failed error={got.error} />}
      {got.data?.tooLarge && (
        <p className="muted" style={{ margin: 0 }}>
          This file is too large to preview.
        </p>
      )}
      {text === '' && (
        <p className="muted" style={{ margin: 0 }}>
          This file is empty.
        </p>
      )}
      {text && <pre className="text-pv">{text}</pre>}
    </Modal>
  );
}

function Files({
  ctx,
  session,
  scans,
  files,
}: {
  ctx: Ctx;
  session: Session;
  scans: Scan[] | null;
  files: Loaded<FileGroup[]>;
}) {
  const [open, setOpen] = useState<Set<string>>(() => new Set());
  const [all, setAll] = useState<Set<string>>(() => new Set());
  const [preview, setPreview] = useState<FileEntry | null>(null);
  const groups = files.data || [];
  const desc = new Map((scans || []).map((s) => [s.id, s.desc]));
  const total = groups.reduce((a, g) => a + g.size, 0);
  const count = groups.reduce((a, g) => a + g.files.length, 0);
  const owner = (g: FileGroup) =>
    g.kind === 'scan'
      ? `Scan ${g.owner}${desc.get(g.owner) ? ' · ' + desc.get(g.owner) : ''}`
      : g.kind === 'session'
        ? 'Session'
        : `${g.kind[0].toUpperCase()}${g.kind.slice(1)} ${g.owner}`;
  const flip = (setter: Dispatch<SetStateAction<Set<string>>>, key: string) =>
    setter((s) => {
      const n = new Set(s);
      if (n.has(key)) n.delete(key);
      else n.add(key);
      return n;
    });
  return (
    <section className="sec" aria-label="Files">
      <div className="sec-h">
        <div>
          <span className="sub">
            {files.data ? `${fmt.plural(count, 'file')} · ${fmt.bytes(total)}` : ''}
          </span>
        </div>
        <span className="actions">
          <button
            className="btn sm ghost"
            onClick={() => copy(`/data/experiments/${session.id}`, ctx.toast)}
          >
            <Icon name="copy" />
            Copy API path
          </button>
          {ctx.me.showDownloads && (
            <button className="btn sm" onClick={() => ctx.openDownload([session.id])}>
              <Icon name="download" />
              Download…
            </button>
          )}
        </span>
      </div>
      {files.loading && <Loading what="files" />}
      {files.error && <Failed error={files.error} />}
      {groups.length > 0 && (
        <div className="tbl files">
          {bySeries(groups).map((b) => (
            <div key={b.key} className="files-b">
              <div className="files-bh">
                <span className="trunc">
                  <b>{owner(b.groups[0])}</b>
                </span>
                <span className="muted num">
                  {fmt.plural(b.count, 'file')}
                  {' · '}
                  {fmt.bytes(b.size)}
                </span>
              </div>
              {b.groups.map((g) => {
                const on = open.has(g.key);
                const shown = all.has(g.key) ? g.files : g.files.slice(0, 50);
                return (
                  <div key={g.key} className="files-g">
                    <div className="files-h">
                      <button
                        className="btn ghost sm icon"
                        style={{ width: '30px' }}
                        aria-expanded={on}
                        aria-label={`${on ? 'Hide' : 'Show'} the files in ${g.label}, ${owner(g)}`}
                        onClick={() => flip(setOpen, g.key)}
                      >
                        <Icon name={on ? 'down' : 'right'} />
                      </button>
                      <Tile
                        tone={
                          /dicom/i.test(g.label) ? 'cyan' : g.kind === 'assessor' ? 'rose' : 'slate'
                        }
                        icon="folder"
                        size={32}
                      />
                      <button
                        className="row-main files-t"
                        tabIndex={-1}
                        onClick={() => flip(setOpen, g.key)}
                      >
                        <span className="trunc">
                          <b>{g.label}</b>
                        </span>
                        <span className="row-l2 num">
                          {fmt.plural(g.files.length, 'file')}
                          {' · '}
                          {fmt.bytes(g.size)}
                        </span>
                      </button>
                      <Get
                        ctx={ctx}
                        path={g.base + '/files'}
                        zip
                        label={`Download ${g.label} from ${owner(g)} as a zip`}
                      >
                        Zip
                      </Get>
                    </div>
                    {on && (
                      <div className="files-l">
                        {shown.map((x) => (
                          <div key={x.path} className="file-row">
                            <span className="trunc mono">{x.name}</span>
                            <span className="muted num">{fmt.bytes(x.size)}</span>
                            {shown.some((y) => previewable(y.name)) && (
                              <span className="file-pv">
                                {previewable(x.name) && (
                                  <button
                                    className="btn ghost sm"
                                    aria-label={`Preview ${x.name}`}
                                    title={`Preview ${x.name}`}
                                    onClick={() => setPreview(x)}
                                  >
                                    <Icon name="eye" />
                                  </button>
                                )}
                              </span>
                            )}
                            <Get ctx={ctx} path={x.path} label={`Download ${x.name}`} />
                          </div>
                        ))}
                        {g.files.length > shown.length && (
                          <button
                            className="link"
                            style={{ margin: '6px 0 4px 52px', fontSize: '13px' }}
                            onClick={() => flip(setAll, g.key)}
                          >
                            {'Show all '}
                            {fmt.num(g.files.length)}
                            {' files'}
                          </button>
                        )}
                      </div>
                    )}
                  </div>
                );
              })}
            </div>
          ))}
        </div>
      )}
      {files.data && !groups.length && (
        <p className="muted" style={{ margin: 0 }}>
          No files in this session.
        </p>
      )}
      {preview && <TextPreview ctx={ctx} file={preview} onClose={() => setPreview(null)} />}
    </section>
  );
}

/* ---------- scan viewer ---------- */
export function ScanView({ ctx, session }: { ctx: Ctx; session: Session }) {
  const scans = useLoad(() => ctx.api.scans(session.id), [session.id]);
  const scan = (scans.data || []).find((s) => s.id === ctx.route.scan);
  const drawn = useAnnotations(ctx, session, scans.data, ctx.route.scan);
  const res = useLoad(
    () => (scan ? ctx.api.scanResources(session.id, scan.id) : Promise.resolve([])),
    [session.id, scan && scan.id],
  );
  const [ws, setWs] = useState(false);
  if (scans.loading) return <Loading what="scan" />;
  if (!scan)
    return (
      <div className="detail-in">
        <Failed
          error={scans.error || new Error(`Scan ${ctx.route.scan} is not in this session.`)}
        />
      </div>
    );
  const kind = annotationKind(scan);
  const source = drawn.find((a) => a.scan.id === scan.id)?.source;
  const drawnOn = source ? scans.data!.find((s) => s.id === source) : undefined;
  // XNAT's importer keeps a SEG, and Workstation an RTSTRUCT or SR, in a resource named secondary.
  const dicom =
    (res.data || []).find((r) => r.label === 'DICOM') ||
    (res.data || []).find(
      (r) => /^dicom$/i.test(r.format) && (!!kind || !/^secondary$/i.test(r.label)),
    );
  const filesPath = `/data/experiments/${session.id}/scans/${scan.id}/resources/${(dicom && dicom.label) || 'DICOM'}/files`;
  return (
    <div className="sv">
      <div className="sv-head">
        <button
          className="btn ghost icon"
          aria-label={`All scans in ${session.label}`}
          title={`All scans in ${session.label}`}
          onClick={() => ctx.nav({ ...ctx.route, scan: undefined })}
        >
          <Icon name="left" />
        </button>
        <div className="sv-title">
          <h2 className="trunc">
            {scan.id}
            {' · '}
            {scan.desc}
          </h2>
          <div className="d-meta">
            <Mod m={scan.modality || session.modality} />
            {contents(scan, dicom?.count) && (
              <span className="num">{contents(scan, dicom?.count)}</span>
            )}
            <span>{fmt.date(session.date)}</span>
            <QualitySelect ctx={ctx} session={session} scan={scan} />
          </div>
        </div>
        <div className="actions">
          {ctx.me.showDownloads && (
            <button
              className="btn"
              aria-label="Download"
              title="Download"
              onClick={() => ctx.openDownload([session.id], scan.type || scan.desc)}
            >
              <Icon name="download" />
              <span className="sv-lbl">Download</span>
            </button>
          )}
          <button
            className="btn primary"
            onClick={() => openWorkstation(ctx, session, scan, () => setWs(true))}
          >
            <Icon name="desktop" />
            Open in XNAT Workstation
          </button>
        </div>
      </div>
      <div className="sv-body">
        <div className="film" role="list" aria-label="Scans in this session">
          {scans.data!.map((s) => (
            <button
              key={s.id}
              role="listitem"
              className={s.id === scan.id ? 'on' : ''}
              aria-label={`Scan ${s.id}, ${s.desc}`}
              aria-current={s.id === scan.id}
              onClick={() => ctx.nav({ ...ctx.route, scan: s.id })}
            >
              <Thumb api={ctx.api} sessionId={session.id} scan={s} />
              <span>{s.id}</span>
            </button>
          ))}
        </div>
        <div className="stage-col">
          {kind ? (
            <div className="panel empty">
              <Tile tone="rose" icon="layers" />
              <span>
                {drawnOn
                  ? `${ANNOTATION_NAME[kind]} of scan ${drawnOn.id} · ${drawnOn.desc}`
                  : ANNOTATION_NAME[kind]}
              </span>
              <span className="actions">
                {drawnOn && (
                  <button
                    className="btn"
                    onClick={() => ctx.nav({ ...ctx.route, scan: drawnOn.id })}
                  >
                    {`Show scan ${drawnOn.id}`}
                  </button>
                )}
                <button
                  className="btn primary"
                  onClick={() => openWorkstation(ctx, session, scan, () => setWs(true))}
                >
                  <Icon name="desktop" />
                  Open in XNAT Workstation
                </button>
              </span>
            </div>
          ) : (
            <ImageViewer ctx={ctx} session={session} scan={scan} />
          )}
        </div>
        <aside className="sv-side" aria-label="Scan details">
          <div className="sv-panels">
            <section className="panel sv-dicom">
              <h3>DICOM header</h3>
              <DicomHeader ctx={ctx} session={session} scan={scan} />
            </section>
            <div className="panel">
              <h3>Details</h3>
              <dl className="kv">
                <dt>Series</dt>
                <dd>{scan.desc}</dd>
                {scan.type && scan.type !== scan.desc && (
                  <>
                    <dt>Type</dt>
                    <dd>{scan.type}</dd>
                  </>
                )}
                {scan.uid && (
                  <>
                    <dt>Series UID</dt>
                    <dd>
                      <span className="mono" style={{ fontSize: '12px' }}>
                        {scan.uid}
                      </span>{' '}
                      <button
                        className="btn ghost sm icon"
                        style={{ width: '26px', minHeight: '26px' }}
                        aria-label="Copy series UID"
                        onClick={() => copy(scan.uid, ctx.toast)}
                      >
                        <Icon name="copy" />
                      </button>
                    </dd>
                  </>
                )}
                {scan.note && (
                  <>
                    <dt>Note</dt>
                    <dd>{scan.note}</dd>
                  </>
                )}
              </dl>
            </div>
            <div className="panel">
              <h3>Files</h3>
              {res.loading ? (
                <span className="muted">Loading files…</span>
              ) : res.error ? (
                <Failed error={res.error} />
              ) : (
                <div className="list">
                  {res.data!.map((r) => (
                    <div key={r.label} className="li">
                      <Tile tone={/dicom/i.test(r.label) ? 'cyan' : 'slate'} icon="folder" />
                      <span className="row-main">
                        <span style={{ fontWeight: 600 }}>{r.label}</span>
                        <span className="row-l2">
                          {r.format ? r.format + ' · ' : ''}
                          {r.count != null ? fmt.plural(r.count, 'file') : ''}
                          {r.size != null ? ' · ' + fmt.bytes(r.size) : ''}
                        </span>
                      </span>
                      <Get
                        ctx={ctx}
                        path={`/data/experiments/${session.id}/scans/${encodeURIComponent(scan.id)}/resources/${encodeURIComponent(r.label)}/files`}
                        zip
                        label={`Download ${r.label} as a zip`}
                      >
                        Zip
                      </Get>
                    </div>
                  ))}
                  {!res.data!.length && (
                    <p className="muted" style={{ margin: 0 }}>
                      No files.
                    </p>
                  )}
                </div>
              )}
              <div className="apipath" style={{ marginTop: '14px' }}>
                <span className="trunc">{filesPath}</span>
                <button
                  className="btn ghost sm icon"
                  style={{ marginLeft: 'auto', width: '28px' }}
                  aria-label="Copy API path"
                  onClick={() => copy(filesPath, ctx.toast)}
                >
                  <Icon name="copy" />
                </button>
              </div>
            </div>
          </div>
        </aside>
      </div>
      {ws && (
        <WorkstationModal ctx={ctx} session={session} scan={scan} onClose={() => setWs(false)} />
      )}
    </div>
  );
}
