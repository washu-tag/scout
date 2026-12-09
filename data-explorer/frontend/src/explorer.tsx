/* A project: its header and tabs, and the explorer that keeps subjects, sessions and the
 selected item on one screen. */
import { useEffect, useMemo, useRef, useState } from 'react';
import type {
  CSSProperties,
  Dispatch,
  KeyboardEvent,
  MouseEvent,
  ReactNode,
  SetStateAction,
} from 'react';
import type { Ctx } from './ctx';
import { fmt, parseDate, reflow, stripLabel } from './format';
import { isInactive, projectRoles, shownProject, xnatProject, xnatSubject } from './inactive';
import { remember } from './lists';
import type { Go, ProjectTab } from './route';
import { defaultWindow, drawSlice, drawTile, montageTiles, windowsFor } from './slices';
import type {
  DicomTag,
  FileEntry,
  FileGroup,
  Project,
  Report,
  Scan,
  Session,
  Subject,
} from './types';
import {
  Failed,
  Icon,
  Loading,
  MenuButton,
  Mod,
  Modal,
  Pill,
  QTONE,
  RolePill,
  Thumb,
  Tile,
  copy,
  projectTile,
  useEscape,
  useLoad,
} from './ui';
import type { Loaded } from './ui';
import { Incoming, People, SessionsTable } from './views';
import { AddToWorklist } from './worklists';

const LAUNCHPAD_ACK_MS = 500;

function newTab(href: string) {
  const a = document.createElement('a');
  a.href = href;
  a.target = '_blank';
  a.rel = 'noopener';
  document.body.appendChild(a);
  a.click();
  a.remove();
}

// Opens another Scout page inside the launchpad when framed. The launchpad answers `scout:opened`
// for a page one of its tiles owns and stays silent otherwise; then the page opens in a new tab.
export function openOut(ctx: Ctx, href: string) {
  if (ctx.api.mode === 'sample') {
    ctx.toast('Opens the legacy view inside the launchpad.');
    return;
  }
  const launchpad = ctx.me.launchpadUrl ? new URL(ctx.me.launchpadUrl).origin : '';
  if (window.parent === window || !launchpad) {
    newTab(href);
    return;
  }
  const done = (opened: boolean) => {
    window.clearTimeout(timer);
    window.removeEventListener('message', onMessage);
    if (!opened) newTab(href);
  };
  const onMessage = (event: MessageEvent) => {
    if (
      event.origin === launchpad &&
      event.data?.type === 'scout:opened' &&
      event.data.href === href
    )
      done(true);
  };
  const timer = window.setTimeout(() => done(false), LAUNCHPAD_ACK_MS);
  window.addEventListener('message', onMessage);
  window.parent.postMessage({ type: 'scout:open', href }, launchpad);
}

export function OutLink({
  ctx,
  href,
  children,
  cls,
}: {
  ctx: Ctx;
  href: string;
  children?: ReactNode;
  cls?: string;
}) {
  const click = (ev: MouseEvent) => {
    if (ctx.api.mode === 'sample' || (window.parent !== window && ctx.me.launchpadUrl)) {
      ev.preventDefault();
      openOut(ctx, href);
    }
  };
  return (
    <a className={cls || 'btn'} href={href} target="_blank" rel="noopener" onClick={click}>
      {children}
    </a>
  );
}
export const xnatHref = (ctx: Ctx, path: string) => (ctx.api.xnatUrl() || '') + path;
export const viewerHref = (ctx: Ctx, s: Session) =>
  xnatHref(
    ctx,
    `/VIEWER/?subjectId=${encodeURIComponent(xnatSubject(s))}&projectId=${encodeURIComponent(xnatProject(s))}&experimentId=${encodeURIComponent(s.id)}&experimentLabel=${encodeURIComponent(s.label)}`,
  );

// How long XNAT's viewer can take to load before the page offers the legacy view.
export const VIEWER_SLOW_MS = 20000;

// XNAT's viewer over the page, so a reader keeps their place. XNAT must allow this page in its
// frame-ancestors; "Open in legacy view" stays as the way out.
export function ViewerModal({
  ctx,
  session,
  onClose,
}: {
  ctx: Ctx;
  session: Session;
  onClose: () => void;
}) {
  useEscape(onClose);
  const href = viewerHref(ctx, session);
  const ready = useLoad(
    () =>
      ctx.api.mode === 'live'
        ? ctx.api.prepareViewer(session)
        : Promise.resolve({ viewable: true }),
    [session.id],
  );
  const [saved, setSaved] = useState(false);
  const [loaded, setLoaded] = useState(false);
  const [slow, setSlow] = useState(false);
  const framed = ctx.api.mode === 'live' && !!ready.data?.viewable;
  useEffect(() => {
    if (!framed || loaded) return;
    const t = setTimeout(() => setSlow(true), VIEWER_SLOW_MS);
    return () => clearTimeout(t);
  }, [framed, loaded]);
  const save = () => {
    ctx.api.annotated?.(session.id);
    setSaved(true);
    ctx.toast('Saved an ROI collection (sample data).');
  };
  return (
    <div
      className="modal-wrap viewer-wrap"
      onMouseDown={(ev) => ev.target === ev.currentTarget && onClose()}
    >
      <div
        className="modal viewer-modal"
        role="dialog"
        aria-modal="true"
        aria-label={`Viewer for ${session.label}`}
      >
        <div className="modal-h">
          <h2 className="trunc">
            {session.label}{' '}
            <span className="muted" style={{ fontWeight: 400 }}>
              · Viewer
            </span>
          </h2>
          <span className="actions">
            <OutLink ctx={ctx} href={href} cls="btn sm">
              <Icon name="external" />
              Open in legacy view
            </OutLink>
            <button
              className="btn ghost icon"
              onClick={onClose}
              aria-label="Close the viewer"
              title="Close (Esc)"
            >
              <Icon name="x" size={18} />
            </button>
          </span>
        </div>
        {ctx.api.mode === 'sample' ? (
          <div className="viewer-frame sample">
            <Icon name="eye" size={28} />
            <p>
              XNAT's viewer opens here on this session's images. Annotations saved in it are stored
              in XNAT as ROI collections.
            </p>
            <button className="btn" disabled={saved} onClick={save}>
              {saved ? 'ROI collection saved' : 'Save an ROI collection'}
            </button>
          </div>
        ) : ready.loading ? (
          <div className="viewer-frame sample">
            <span className="spin" aria-hidden="true" />
            <p>Getting this session ready for XNAT's viewer…</p>
          </div>
        ) : ready.error ? (
          <div className="viewer-frame sample">
            <Failed error={ready.error} />
          </div>
        ) : !ready.data?.viewable ? (
          <div className="viewer-frame sample">
            <Icon name="eye" size={28} />
            <p>None of this session's scans can be shown in XNAT's viewer.</p>
          </div>
        ) : (
          <div className="viewer-stage">
            <iframe
              className="viewer-frame"
              src={href}
              title={`XNAT viewer for ${session.label}`}
              allow="fullscreen; clipboard-write"
              onLoad={() => setLoaded(true)}
            />
            {!loaded && (
              <div className="viewer-frame sample viewer-cover" role="status">
                <span className="spin" aria-hidden="true" />
                <p>Opening XNAT's viewer…</p>
                {slow && (
                  <p className="muted">
                    XNAT is taking a while. Open in legacy view if it doesn't appear.
                  </p>
                )}
              </div>
            )}
          </div>
        )}
      </div>
    </div>
  );
}

const WORKSTATION_RELEASES = 'https://github.com/danielmarcus/xnat-workstation/releases/latest';

// Opens XNAT Workstation at a session, in versions that handle xnat-workstation:// links.
export const workstationHref = (ctx: Ctx, s: Session, scan?: Scan) =>
  'xnat-workstation://open?' +
  new URLSearchParams({
    server: ctx.api.xnatUrl(),
    project: xnatProject(s),
    session: s.id,
    ...(scan ? { scan: scan.id } : {}),
  });

// How long the desktop app has to take focus before the page explains what to open by hand.
export const WORKSTATION_FOCUS_MS = 1500;

// Within the click, so the browser lets the page hand the link to the desktop app. In the
// top window: inside the launchpad, its frame-src blocks this frame from opening the link.
export function openWorkstation(ctx: Ctx, s: Session, scan: Scan | undefined, show: () => void) {
  if (ctx.api.mode !== 'live') {
    show();
    return;
  }
  let opened = false;
  const onBlur = () => {
    opened = true;
  };
  window.addEventListener('blur', onBlur, { once: true });
  const a = document.createElement('a');
  a.href = workstationHref(ctx, s, scan);
  a.target = '_top';
  document.body.appendChild(a);
  a.click();
  a.remove();
  window.setTimeout(() => {
    window.removeEventListener('blur', onBlur);
    if (!opened) show();
  }, WORKSTATION_FOCUS_MS);
}

// What to open by hand when the link opened nothing: the XNAT to sign in to and the session.
export function WorkstationModal({
  ctx,
  session,
  scan,
  onClose,
}: {
  ctx: Ctx;
  session: Session;
  scan?: Scan;
  onClose: () => void;
}) {
  const server = ctx.api.xnatUrl();
  const where = `${session.project} › ${session.subjectLabel} › ${session.label}`;
  return (
    <Modal
      title="Open in XNAT Workstation"
      onClose={onClose}
      foot={
        <>
          <a
            className="btn ghost"
            href={WORKSTATION_RELEASES}
            target="_blank"
            rel="noopener noreferrer"
          >
            <Icon name="download" />
            Get XNAT Workstation
          </a>
          <span className="actions">
            {ctx.api.mode === 'live' && (
              <a className="btn" href={workstationHref(ctx, session, scan)} target="_top">
                Open again
              </a>
            )}
            <button className="btn primary" onClick={onClose}>
              Done
            </button>
          </span>
        </>
      }
    >
      <p className="muted" style={{ margin: 0 }}>
        Your browser asks to open XNAT Workstation, the desktop viewer, at this{' '}
        {scan ? 'scan' : 'session'}. If nothing opens, your copy can't open links yet: open it
        yourself, then
      </p>
      <ol className="ws-steps">
        <li>
          <span>Sign in to</span>
          <span className="apipath">
            <span className="trunc">{server}</span>
            <button
              className="btn ghost sm icon"
              style={{ marginLeft: 'auto', width: '28px' }}
              aria-label="Copy the XNAT address"
              onClick={() => copy(server, ctx.toast)}
            >
              <Icon name="copy" />
            </button>
          </span>
        </li>
        <li>
          <span>{scan ? 'Go to this session, then scan ' + scan.id : 'Go to this session'}</span>
          <span className="apipath">
            <span className="trunc">{where}</span>
            <button
              className="btn ghost sm icon"
              style={{ marginLeft: 'auto', width: '28px' }}
              aria-label="Copy the session label"
              onClick={() => copy(session.label, ctx.toast)}
            >
              <Icon name="copy" />
            </button>
          </span>
        </li>
      </ol>
    </Modal>
  );
}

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

const countTags = (tags: DicomTag[], s: string): number =>
  tags.reduce(
    (n, t) =>
      n + (tagText(t).includes(s) ? 1 : 0) + parts(t).reduce((m, p) => m + countTags(p.tags, s), 0),
    0,
  );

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
  const total = countTags(all, '');
  const matches = s ? countTags(all, s) : total;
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
        from one image of this series in XNAT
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
                          <Icon name={open ? 'down' : 'right'} size={14} />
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

export function ProjectPage({ ctx }: { ctx: Ctx }) {
  const { route, nav } = ctx;
  const index = ctx.index!;
  const project = index.projects.find((p) => p.id === route.project);
  const prearc = useLoad(() => ctx.api.prearchive(), []);
  // A link to a project now inside Inactive projects opens there.
  const moved =
    !project && route.project ? shownProject(route.project, index.projects) : route.project;
  useEffect(() => {
    if (moved !== route.project) nav({ ...route, project: moved }, true);
  }, [moved, route, nav]);
  if (moved !== route.project) return null;
  if (!project)
    return (
      <div className="wrap">
        <div className="empty">
          <Tile tone="slate" icon="folder" />
          <p>
            {"You can't open the project "}
            {route.project}, or it doesn't exist.
          </p>
          <button className="btn" onClick={() => nav({})}>
            Back to projects
          </button>
        </div>
      </div>
    );
  if (project.role === 'none') return <NoAccess ctx={ctx} project={project} />;
  const incoming = (prearc.data || []).filter((x) => x.project === project.id).length;
  const tab = route.tab || 'browse';
  return (
    <div style={{ display: 'flex', flexDirection: 'column', flex: 1, minHeight: 0 }}>
      <ProjectBar ctx={ctx} project={project} tab={tab} incoming={incoming} />
      {tab === 'browse' && <Explorer ctx={ctx} project={project} />}
      {tab === 'sessions' && (
        <div className="page">
          <SessionsTable ctx={ctx} project={project} />
        </div>
      )}
      {tab === 'people' && (
        <div className="page">
          <People ctx={ctx} project={project} />
        </div>
      )}
      {tab === 'incoming' && (
        <div className="page">
          <Incoming ctx={ctx} project={project} />
        </div>
      )}
    </div>
  );
}

// The same bar at every level, so the project's name, people and description stay in view.
function ProjectBar({
  ctx,
  project,
  tab,
  incoming,
}: {
  ctx: Ctx;
  project: Project;
  tab: ProjectTab | 'browse';
  incoming: number;
}) {
  const combined = isInactive(project);
  // People and Incoming belong to one XNAT project, so Inactive projects has neither.
  const tabs: [ProjectTab | 'browse', string][] = [
    ['browse', 'Browse'],
    ['sessions', 'Sessions'],
    ...(combined
      ? []
      : ([
          ['people', 'People'],
          ['incoming', 'Incoming'],
        ] as [ProjectTab, string][])),
  ];
  const legacy = xnatHref(ctx, `/data/projects/${project.id}?format=html`);
  const parts = project.parts || [];
  return (
    <header className="p-head">
      <Tile {...projectTile(project)} size={36} />
      <div className="p-id">
        <div className="p-title">
          <h1>{project.name}</h1>
          {!combined && project.name !== project.id && (
            <span className="mono muted">{project.id}</span>
          )}
          {!combined && <RolePill role={project.role} />}
          {combined && (
            <MenuButton
              label={`Combines ${fmt.plural(parts.length, 'project')}`}
              cls="pill t-cyan btn-pill"
              width={300}
              head="Projects marked inactive in XNAT, shown as one. Open one in the legacy view:"
              items={parts.map((p) => ({
                label: `${p.id} · ${fmt.plural(p.sessions, 'session')}`,
                onSelect: () => openOut(ctx, xnatHref(ctx, `/data/projects/${p.id}?format=html`)),
              }))}
            >
              <Icon name="layers" size={13} />
              {`Combines ${fmt.plural(parts.length, 'project')}`}
              <Icon name="down" size={12} />
            </MenuButton>
          )}
        </div>
        <div className="p-meta">
          {project.pi && (
            <span>
              {'PI '}
              {project.pi}
            </span>
          )}
          <span className="num">{fmt.plural(project.subjects, 'subject')}</span>
          <span className="num">{fmt.plural(project.sessions, 'session')}</span>
          {project.lastAdded && (
            <span>
              {'Last added '}
              {fmt.rel(project.lastAdded)}
            </span>
          )}
          {project.access && (
            <span className="p-access">
              <Icon name="lock" size={13} />
              {project.access[0].toUpperCase() + project.access.slice(1)}
            </span>
          )}
        </div>
        {project.description && (
          <p className="p-about" title={project.description}>
            {project.description}
          </p>
        )}
      </div>
      <div className="seg" role="tablist" aria-label="Project views">
        {tabs.map(([k, l]) => (
          <button
            key={k}
            role="tab"
            aria-selected={tab === k}
            className={tab === k ? 'on' : ''}
            onClick={() => ctx.nav({ project: project.id, tab: k === 'browse' ? undefined : k })}
          >
            {l}
            {k === 'incoming' && incoming > 0 && <span className="count">{incoming}</span>}
          </button>
        ))}
      </div>
      {!combined && (
        <MenuButton
          label="More for this project"
          items={[
            {
              label: 'Open in legacy view',
              icon: 'external',
              onSelect: () => openOut(ctx, legacy),
            },
            {
              label: 'Copy API path',
              icon: 'copy',
              onSelect: () => copy(`/data/projects/${project.id}`, ctx.toast),
            },
          ]}
        />
      )}
    </header>
  );
}

function NoAccess({ ctx, project }: { ctx: Ctx; project: Project }) {
  const mine = useLoad(() => ctx.api.requests(project.id), [project.id]);
  const [sent, setSent] = useState(false);
  const [note, setNote] = useState('');
  const [busy, setBusy] = useState(false);
  const asked = sent || (mine.data || []).some((r) => r.login === ctx.me.username);
  const ask = async () => {
    setBusy(true);
    try {
      await ctx.api.requestAccess(project.id, 'collaborator', note.trim());
      setSent(true);
      ctx.toast('Access requested. The project owners see it under People.');
    } catch (e) {
      ctx.toast((e as Error).message);
    }
    setBusy(false);
  };
  return (
    <div className="page">
      <div className="wrap" style={{ maxWidth: '44rem' }}>
        <div
          className="panel"
          style={{
            display: 'flex',
            flexDirection: 'column',
            gap: '16px',
            alignItems: 'flex-start',
          }}
        >
          <Tile tone="amber" icon="lock" />
          <div>
            <h1 className="h1" style={{ fontSize: '24px' }}>
              {project.name}
            </h1>
            <p className="lede">{project.description}</p>
          </div>
          <div className="stats">
            {project.subjects != null && (
              <span>
                <b className="num">{fmt.num(project.subjects)}</b>
                {' subjects'}
              </span>
            )}
            {project.sessions != null && (
              <span>
                <b className="num">{fmt.num(project.sessions)}</b>
                {' sessions'}
              </span>
            )}
            {project.pi && (
              <span>
                {'PI '}
                <b>{project.pi}</b>
              </span>
            )}
          </div>
          <div className="note t-slate">
            <Icon name="shield" />
            You can see this project exists because it is protected. Its subjects and images stay
            hidden until an owner adds you.
          </div>
          {!asked && !mine.loading && (
            <div className="field" style={{ width: '100%' }}>
              <label className="sr" htmlFor="ask-note">
                Note for the owners
              </label>
              <input
                id="ask-note"
                maxLength={1000}
                placeholder="Why you need access (optional)"
                value={note}
                onChange={(ev) => setNote(ev.target.value)}
              />
            </div>
          )}
          <div className="actions">
            {asked ? (
              <Pill tone="emerald" dot>
                Request sent to the owners
              </Pill>
            ) : (
              <button className="btn primary" disabled={busy || mine.loading} onClick={ask}>
                Request access as a collaborator
              </button>
            )}
            <button className="btn" onClick={() => ctx.nav({})}>
              Back to projects
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}

/* ---------- explorer ---------- */
const NEW_DAYS = 30;
const ageInDays = (d: string | null | undefined) => {
  const t = parseDate(d);
  return t ? (Date.now() - t.getTime()) / 864e5 : null;
};
const isNew = (s: Session | undefined) => (ageInDays(s?.inserted) ?? Infinity) < NEW_DAYS;

const impressionOf = (r: Report | null | undefined) =>
  r ? reflow(stripLabel(r.impression, 'impression')).join(' ') : '';

type SubjectFilter = 'all' | 'new' | 'single';
const FILTERS: [SubjectFilter, string, string][] = [
  ['all', 'All', ''],
  ['new', 'New', `A session added in the last ${NEW_DAYS} days`],
  ['single', 'One session', 'Only one session so far'],
];

function Explorer({ ctx, project }: { ctx: Ctx; project: Project }) {
  const { route, nav, byId } = ctx;
  const subjects = useLoad(() => ctx.api.subjects(project.id), [project.id, ctx.index?.sessions]);
  const [q, setQ] = useState('');
  const [sort, setSort] = useState('recent');
  const [only, setOnly] = useState<SubjectFilter>('all');
  const manyMods = (project.modalities?.length ?? 0) > 1;
  const fresh = useMemo(
    () =>
      new Set(
        (subjects.data || [])
          .filter((x) => x.sessions.some((id) => isNew(byId.get(id))))
          .map((x) => x.id),
      ),
    [subjects.data, byId],
  );
  const counts: Record<SubjectFilter, number> = {
    all: subjects.data?.length ?? 0,
    new: fresh.size,
    single: (subjects.data || []).filter((x) => x.sessions.length === 1).length,
  };
  const list = useMemo(() => {
    if (!subjects.data) return [];
    const s = q.trim().toLowerCase();
    const last = (x: Subject) => byId.get(x.sessions[0])?.date || '';
    return subjects.data
      .filter((x) => only !== 'new' || fresh.has(x.id))
      .filter((x) => only !== 'single' || x.sessions.length === 1)
      .filter(
        (x) =>
          !s ||
          x.label.toLowerCase().includes(s) ||
          x.sessions.some((id) => {
            const e = byId.get(id);
            return (
              e &&
              ((e.accession || '').toLowerCase().includes(s) || e.label.toLowerCase().includes(s))
            );
          }),
      )
      .sort((a, b) =>
        sort === 'label'
          ? a.label.localeCompare(b.label, undefined, { numeric: true })
          : last(b).localeCompare(last(a)),
      );
  }, [subjects.data, q, sort, byId, only, fresh]);
  const subject = subjects.data && subjects.data.find((x) => x.id === route.subject);
  const session = route.session && byId.get(route.session);
  const show = route.session ? 'detail' : route.subject ? 'sessions' : 'subjects';
  const go = (r: Go) => nav({ project: project.id, ...r });
  const back = () =>
    go(
      route.session && window.matchMedia('(min-width: 900px)').matches
        ? { subject: route.subject }
        : {},
    );
  const focusRow = (id: string) =>
    requestAnimationFrame(() => {
      const el = document.getElementById(id);
      if (el) el.focus();
    });
  const keys =
    (items: { id: string }[], cur: string | undefined, level: 'subject' | 'session') =>
    (ev: KeyboardEvent) => {
      const i = items.findIndex((x) => x.id === cur);
      if (ev.key === 'ArrowDown' || ev.key === 'ArrowUp') {
        ev.preventDefault();
        const n =
          items[Math.max(0, Math.min(items.length - 1, i + (ev.key === 'ArrowDown' ? 1 : -1)))];
        if (n) {
          go(level === 'subject' ? { subject: n.id } : { subject: route.subject, session: n.id });
          focusRow(`row-${n.id}`);
        }
      }
      if (ev.key === 'ArrowRight' && level === 'subject' && subject && subject.sessions[0]) {
        ev.preventDefault();
        go({ subject: subject.id, session: subject.sessions[0] });
        focusRow(`row-${subject.sessions[0]}`);
      }
      if (ev.key === 'ArrowLeft' && level === 'session') {
        ev.preventDefault();
        go({ subject: route.subject });
        focusRow(`row-${route.subject}`);
      }
    };
  const years = useMemo(() => {
    if (!subject) return [];
    const out: [number | string, Session[]][] = [];
    for (const id of subject.sessions) {
      const e = byId.get(id);
      if (!e) continue;
      const y = fmt.year(e.date);
      if (!out.length || out[out.length - 1][0] !== y) out.push([y, []]);
      out[out.length - 1][1].push(e);
    }
    return out;
  }, [subject, byId]);
  const ids = subject ? subject.sessions.filter((id) => byId.has(id)) : [];
  const allSel = ids.length > 0 && ids.every((id) => ctx.sel.has(id));
  return (
    <div
      className="explorer"
      data-show={show}
      data-level={route.session && !route.scan ? 'session' : subject ? undefined : 'project'}
      data-focus={route.scan && session ? 'scan' : undefined}
    >
      <section className="pane p-subjects" aria-label="Subjects">
        <div className="pane-h">
          <div className="pane-t">
            <span>
              {'Subjects '}
              {subjects.data && (
                <span className="num">
                  {'· '}
                  {fmt.num(list.length)}
                </span>
              )}
            </span>
            <label className="sr" htmlFor="subj-sort">
              Sort subjects
            </label>
            <select
              id="subj-sort"
              className="q t-slate"
              value={sort}
              onChange={(ev) => setSort(ev.target.value)}
            >
              <option value="recent">Latest exam</option>
              <option value="label">Label</option>
            </select>
          </div>
          <div className="field">
            <Icon name="search" />
            <input
              id="subj-q"
              aria-label="Filter subjects"
              placeholder="Label, session or accession"
              value={q}
              onChange={(ev) => setQ(ev.target.value)}
            />
          </div>
          <div className="chips" role="group" aria-label="Show subjects">
            {FILTERS.map(([k, l, tip]) => (
              <button
                key={k}
                className={`chip${only === k ? ' on' : ''}`}
                aria-pressed={only === k}
                title={tip || undefined}
                onClick={() => setOnly(k)}
              >
                {l}
                {k !== 'all' && subjects.data && (
                  <span className="n num">{fmt.num(counts[k])}</span>
                )}
              </button>
            ))}
          </div>
        </div>
        {subjects.loading && <Loading what="subjects" />}
        {subjects.error && (
          <div style={{ padding: '12px' }}>
            <Failed error={subjects.error} />
          </div>
        )}
        <div role="listbox" aria-label="Subjects" onKeyDown={keys(list, route.subject, 'subject')}>
          {list.slice(0, 600).map((x) => {
            const first = byId.get(x.sessions[0]);
            const mods = manyMods
              ? [
                  ...new Set(
                    x.sessions.map((id) => byId.get(id)?.modality).filter((m): m is string => !!m),
                  ),
                ]
              : [];
            return (
              <button
                key={x.id}
                id={`row-${x.id}`}
                role="option"
                aria-selected={x.id === route.subject}
                className={`row${x.id === route.subject ? ' on' : ''}`}
                onClick={() => go({ subject: x.id })}
              >
                <span className="row-main">
                  <span className="row-l1">
                    <span className="trunc">{x.label}</span>
                  </span>
                  <span className="row-l2">
                    <span className="num">{fmt.plural(x.sessions.length, 'session')}</span>
                    {x.sex && (
                      <span>
                        {'· '}
                        {x.sex}
                        {x.age ? ' ' + x.age : ''}
                      </span>
                    )}
                    {first && (
                      <span className="trunc">
                        {'· '}
                        {fmt.ym(first.date)}
                      </span>
                    )}
                    {x.projects && (
                      <span className="trunc">
                        {'· '}
                        {x.projects.join(', ')}
                      </span>
                    )}
                  </span>
                </span>
                <span className="row-flags">
                  {fresh.has(x.id) && (
                    <Pill tone="emerald" title={`A session added in the last ${NEW_DAYS} days`}>
                      New
                    </Pill>
                  )}
                  {mods.map((m) => (
                    <Mod key={m} m={m} />
                  ))}
                </span>
              </button>
            );
          })}
          {list.length > 600 && (
            <p className="muted" style={{ padding: '12px', fontSize: '13px' }}>
              {'Showing 600 of '}
              {fmt.num(list.length)}. Filter to narrow.
            </p>
          )}
          {subjects.data && !list.length && (
            <p className="muted" style={{ padding: '16px 12px', fontSize: '13px' }}>
              {q
                ? `No subject matches “${q}”.`
                : only !== 'all'
                  ? 'No subject matches this filter.'
                  : 'No subjects yet.'}
            </p>
          )}
        </div>
      </section>
      {subject && (
        <section className="pane p-sessions" aria-label="Sessions">
          <div className="pane-h">
            <div className="pane-t">
              <span className="pane-who">
                <button className="btn ghost sm pane-back" onClick={back}>
                  <Icon name="left" />
                  Subjects
                </button>
                <span className="trunc">{subject.label}</span>
              </span>
              {ids.length > 0 && (
                <label className="sel-all">
                  Select all
                  <input
                    type="checkbox"
                    className="check"
                    checked={allSel}
                    onChange={() => ctx.toggleSel(ids, !allSel)}
                  />
                </label>
              )}
            </div>
          </div>
          <div
            role="listbox"
            aria-label="Sessions"
            onKeyDown={keys(
              years.flatMap((y) => y[1]),
              route.session,
              'session',
            )}
          >
            {years.map(([y, list]) => (
              <div key={y}>
                <div className="yr">{y}</div>
                {list.map((e) => (
                  <button
                    key={e.id}
                    id={`row-${e.id}`}
                    role="option"
                    aria-selected={e.id === route.session}
                    className={`row${e.id === route.session ? ' on' : ''}`}
                    onClick={() => go({ subject: subject.id, session: e.id })}
                  >
                    {manyMods && <Mod m={e.modality} />}
                    <span className="row-main">
                      <span className="row-l1">
                        <span className="trunc">{e.label}</span>
                      </span>
                      <span className="row-l2">
                        <span className="trunc">
                          {fmt.date(e.date)}
                          {e.type ? ` · ${e.type}` : ''}
                        </span>
                      </span>
                      {e.accession && <span className="row-l2 mono">{e.accession}</span>}
                    </span>
                    <input
                      type="checkbox"
                      className="check"
                      aria-label={`Select ${e.label}`}
                      checked={ctx.sel.has(e.id)}
                      onClick={(ev) => ev.stopPropagation()}
                      onChange={() => ctx.toggleSel([e.id])}
                    />
                  </button>
                ))}
              </div>
            ))}
          </div>
        </section>
      )}
      <section className="detail" aria-label="Details">
        {session ? (
          route.scan ? (
            <ScanView key={session.id + route.scan} ctx={ctx} session={session} />
          ) : (
            <SessionDetail key={session.id} ctx={ctx} session={session} />
          )
        ) : subject ? (
          <SubjectDetail key={subject.id} ctx={ctx} subject={subject} project={project} />
        ) : (
          <ProjectOverview ctx={ctx} project={project} subjects={subjects.data} />
        )}
      </section>
    </div>
  );
}

// Most-common first, with the rest folded into one count.
function tally(values: string[], top: number) {
  const n = new Map<string, number>();
  for (const v of values) if (v) n.set(v, (n.get(v) || 0) + 1);
  const all = [...n.entries()].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]));
  return { shown: all.slice(0, top), rest: all.slice(top).reduce((a, [, k]) => a + k, 0) };
}

function ProjectOverview({
  ctx,
  project,
  subjects,
}: {
  ctx: Ctx;
  project: Project;
  subjects: Subject[] | null;
}) {
  const sessions = useMemo(
    () => (ctx.index?.sessions || []).filter((s) => s.project === project.id),
    [ctx.index, project.id],
  );
  const dates = useMemo(
    () =>
      sessions
        .map((s) => s.date)
        .filter(Boolean)
        .sort(),
    [sessions],
  );
  const recent = useMemo(
    () =>
      [...sessions].sort((a, b) => (b.inserted || '').localeCompare(a.inserted || '')).slice(0, 5),
    [sessions],
  );
  const mods = tally(
    sessions.map((s) => s.modality),
    6,
  );
  const types = tally(
    sessions.map((s) => s.type),
    8,
  );
  const nNew = sessions.filter(isNew).length;
  const nSubjects = project.subjects ?? subjects?.length ?? null;
  const nSessions = project.sessions ?? sessions.length;
  const buckets = [1, 2, 3, 4, 5].map((k) => ({
    k,
    n: (subjects || []).filter((x) => (k === 5 ? x.sessions.length >= 5 : x.sessions.length === k))
      .length,
  }));
  const bars = buckets[4].n ? buckets : buckets.slice(0, 4);
  const max = Math.max(1, ...bars.map((b) => b.n));
  const typeMax = Math.max(1, ...types.shown.map(([, n]) => n));
  const open = (s: Session) =>
    ctx.nav({ project: project.id, subject: s.subjectId, session: s.id });
  return (
    <div className="detail-in">
      <p className="muted ov-lead">Choose a subject to see their sessions over time.</p>
      <div className="ov-stats">
        <div className="panel stat">
          <span>Subjects</span>
          <b className="num">{fmt.num(nSubjects)}</b>
          {nSubjects ? (
            <small className="num">{`${(nSessions / nSubjects).toFixed(1)} sessions each on average`}</small>
          ) : null}
        </div>
        <div className="panel stat">
          <span>Sessions</span>
          <b className="num">{fmt.num(nSessions)}</b>
          {dates.length > 0 && (
            <small className="num">
              {fmt.ym(dates[0])}
              {' to '}
              {fmt.ym(dates[dates.length - 1])}
            </small>
          )}
        </div>
        {mods.shown.length > 0 && (
          <div className="panel stat">
            <span>Modalities</span>
            <span className="ov-mods">
              {mods.shown.map(([m, n]) => (
                <span key={m} className="ov-mod">
                  <Mod m={m} />
                  <span className="num">{fmt.num(n)}</span>
                </span>
              ))}
              {mods.rest > 0 && <span className="num">{`${fmt.num(mods.rest)} other`}</span>}
            </span>
          </div>
        )}
      </div>
      <div className="cols2">
        {types.shown.length > 0 && (
          <div className="panel">
            <h3>Exam types</h3>
            <div className="bars">
              {types.shown.map(([t, n]) => (
                <div key={t} className="bar-row long">
                  <span className="muted trunc" title={t}>
                    {t}
                  </span>
                  <span className="bar-track" aria-hidden="true">
                    <span className="bar-fill" style={{ width: `${(n / typeMax) * 100}%` }} />
                  </span>
                  <span className="num">{fmt.num(n)}</span>
                </div>
              ))}
              {types.rest > 0 && (
                <p className="muted ov-more">{`${fmt.plural(types.rest, 'session')} of other types`}</p>
              )}
            </div>
          </div>
        )}
        <div className="panel">
          <h3>Subjects by number of sessions</h3>
          {subjects ? (
            <div className="bars">
              {bars.map((b) => (
                <div key={b.k} className="bar-row">
                  <span className="muted">
                    {b.k === 5 ? '5 or more' : fmt.plural(b.k, 'session')}
                  </span>
                  <span className="bar-track" aria-hidden="true">
                    <span className="bar-fill" style={{ width: `${(b.n / max) * 100}%` }} />
                  </span>
                  <span className="num">{fmt.plural(b.n, 'subject')}</span>
                </div>
              ))}
            </div>
          ) : (
            <Loading what="subjects" />
          )}
        </div>
      </div>
      {recent.length > 0 && (
        <section className="panel ov-recent" aria-label="Recently added">
          <h3>
            <span>
              {'Recently added'}
              <span className="muted ov-count">{` · ${fmt.num(nNew)} in the last ${NEW_DAYS} days`}</span>
            </span>
            <button
              className="link"
              onClick={() => ctx.nav({ project: project.id, tab: 'sessions' })}
            >
              All sessions
              <Icon name="right" size={14} />
            </button>
          </h3>
          {recent.map((s) => (
            <button key={s.id} className="row" onClick={() => open(s)}>
              <Mod m={s.modality} />
              <span className="row-main">
                <span className="row-l1">
                  <span className="trunc">{s.subjectLabel}</span>
                  <span className="row-date num">{fmt.date(s.date)}</span>
                </span>
                <span className="row-l2">
                  <span className="trunc">{s.type || s.label}</span>
                </span>
              </span>
              <span className="row-when">{fmt.rel(s.inserted)}</span>
            </button>
          ))}
        </section>
      )}
    </div>
  );
}

function SubjectDetail({
  ctx,
  subject,
  project,
}: {
  ctx: Ctx;
  subject: Subject;
  project: Project;
}) {
  const sessions = subject.sessions
    .map((id) => ctx.byId.get(id))
    .filter((s): s is Session => !!s)
    .sort((a, b) => (a.date || '').localeCompare(b.date || ''));
  const latest = sessions[sessions.length - 1];
  const [adding, setAdding] = useState(false);
  const ids = sessions.map((s) => s.id);
  const span = sessions.length > 1 ? fmt.gap(sessions[0].date, latest.date) : '';
  const open = (s: Session) => ctx.nav({ project: project.id, subject: subject.id, session: s.id });
  return (
    <div className="detail-in">
      <div className="d-head">
        <div>
          <h2>{subject.label}</h2>
          <div className="d-meta">
            {subject.sex && (
              <span>
                {subject.sex === 'F' ? 'Female' : subject.sex === 'M' ? 'Male' : subject.sex}
              </span>
            )}
            {subject.age && (
              <span>
                {'Age '}
                {subject.age}
              </span>
            )}
            <span>
              {fmt.plural(sessions.length, 'session')}
              {span && span !== 'same day' ? ` over ${span}` : ''}
            </span>
            <span className="mono">{subject.id}</span>
          </div>
        </div>
        <div className="actions">
          <button className="btn" disabled={!ids.length} onClick={() => setAdding(true)}>
            <Icon name="plus" />
            Add to worklist
          </button>
          {ctx.me.showDownloads && (
            <button className="btn" disabled={!ids.length} onClick={() => ctx.openDownload(ids)}>
              <Icon name="download" />
              Download
            </button>
          )}
          {!isInactive(project) && (
            <MenuButton
              label="More for this subject"
              items={[
                {
                  label: 'Open in legacy view',
                  icon: 'external',
                  onSelect: () =>
                    openOut(
                      ctx,
                      xnatHref(
                        ctx,
                        `/data/projects/${project.id}/subjects/${subject.id}?format=html`,
                      ),
                    ),
                },
                {
                  label: 'Copy API path',
                  icon: 'copy',
                  onSelect: () =>
                    copy(`/data/projects/${project.id}/subjects/${subject.id}`, ctx.toast),
                },
              ]}
            />
          )}
        </div>
      </div>
      {sessions.length > 0 && (
        <section className="panel">
          <h3>Sessions over time</h3>
          <ol className="tline" aria-label="Sessions over time">
            {sessions.map((s, i) => {
              const note = s.type || s.label;
              return (
                <li key={s.id} className={s === latest ? 'last' : ''}>
                  {i > 0 && (
                    <span className="tline-gap">{fmt.gap(sessions[i - 1].date, s.date)}</span>
                  )}
                  <button className="tline-stop" onClick={() => open(s)}>
                    <span className="tline-dot" aria-hidden="true" />
                    <span className="tline-date num">{fmt.date(s.date)}</span>
                    {s.modality && <Mod m={s.modality} />}
                    <span className="tline-note" title={note}>
                      {note}
                    </span>
                  </button>
                </li>
              );
            })}
          </ol>
        </section>
      )}
      {latest && <LatestSession ctx={ctx} session={latest} />}
      {adding && <AddToWorklist ctx={ctx} ids={ids} onClose={() => setAdding(false)} />}
    </div>
  );
}

function LatestSession({ ctx, session }: { ctx: Ctx; session: Session }) {
  const scans = useLoad(() => ctx.api.scans(session.id), [session.id]);
  const open = (scan?: string) =>
    ctx.nav({ project: session.project, subject: session.subjectId, session: session.id, scan });
  return (
    <section className="panel latest">
      <h3>
        <span>
          {'Latest session · '}
          {fmt.date(session.date)}
        </span>
        <span className="actions">
          <button className="btn sm" onClick={() => open()}>
            Open session
            <Icon name="right" />
          </button>
        </span>
      </h3>
      {scans.loading && <Loading what="scans" />}
      {scans.error && <Failed error={scans.error} />}
      <div className="mini-scans">
        {(scans.data || []).slice(0, 8).map((s) => (
          <button
            key={s.id}
            className="mini-scan"
            onClick={() => open(s.id)}
            aria-label={`Open scan ${s.id}, ${s.desc}`}
          >
            <span className="thumb">
              <Thumb api={ctx.api} sessionId={session.id} scan={s} />
            </span>
            <span className="trunc scan-name">
              {s.id}
              {' · '}
              {s.desc}
            </span>
            {s.frames != null && (
              <span className="row-l2 num">{fmt.plural(s.frames, 'image')}</span>
            )}
          </button>
        ))}
      </div>
    </section>
  );
}

/* ---------- session ---------- */
export function QualitySelect({
  ctx,
  sessionId,
  scan,
}: {
  ctx: Ctx;
  sessionId: string;
  scan: Scan;
}) {
  const q = ctx.quality[sessionId + '/' + scan.id] || scan.quality || '';
  const session = ctx.byId.get(sessionId);
  const role =
    session && ctx.index ? projectRoles(ctx.index.projects).get(xnatProject(session)) : undefined;
  if (!q) return null;
  if (ctx.api.mode === 'live' && role !== 'owner' && role !== 'member')
    return (
      <Pill tone={QTONE[q] || 'slate'}>
        <span title="Quality in XNAT. Project members and owners can change it.">
          {q[0].toUpperCase() + q.slice(1)}
        </span>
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

export type SessionTab = 'scans' | 'files' | 'derived';

export function SessionDetail({
  ctx,
  session,
  tab: first,
}: {
  ctx: Ctx;
  session: Session;
  tab?: SessionTab;
}) {
  const scans = useLoad(() => ctx.api.scans(session.id), [session.id]);
  const extras = useLoad(() => ctx.api.extras(session.id), [session.id]);
  const reportsHere =
    !!session.accession && (ctx.api.mode === 'sample' || ctx.me.reports !== false);
  const [reportFor, setReportFor] = useState<string | null>(null);
  const shown = reportFor === session.id;
  const report = useLoad(
    () => (shown ? ctx.api.report(session.id) : Promise.resolve(null)),
    [session.id, shown],
  );
  const files = useLoad(() => ctx.api.files(session.id), [session.id]);
  useEffect(() => remember(session.id), [session.id]);
  const x = extras.data || { assessors: [], resources: [] };
  const [tab, setTab] = useState<SessionTab>(first || 'scans');
  const [ws, setWs] = useState(false);
  const [header, setHeader] = useState<Scan | null>(null);
  const [adding, setAdding] = useState(false);
  const inProject = ctx.route.view === 'project';
  const groups = files.data || [];
  const total = groups.reduce((a, g) => a + g.size, 0);
  const nFiles = groups.reduce((a, g) => a + g.files.length, 0);
  const sizeOf = (s: Scan) =>
    s.size ??
    (files.data
      ? groups.filter((g) => g.kind === 'scan' && g.owner === s.id).reduce((a, g) => a + g.size, 0)
      : null);
  const prior = inProject
    ? (ctx.index?.sessions || [])
        .filter(
          (s) =>
            s.subjectId === session.subjectId &&
            s.id !== session.id &&
            s.date &&
            s.date < session.date,
        )
        .sort((a, b) => b.date.localeCompare(a.date))[0]
    : undefined;
  const tabs: [SessionTab, string, number | undefined][] = [
    ['scans', 'Scans', scans.data?.length],
    ['files', 'Files', files.data ? nFiles : undefined],
    ['derived', 'Derived data', extras.data ? x.assessors.length : undefined],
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
                {ctx.index?.projects.find((p) => p.id === session.project)?.name ?? session.project}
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
          <span className="split-btn">
            <button
              className="btn primary"
              onClick={() => openWorkstation(ctx, session, undefined, () => setWs(true))}
            >
              <Icon name="desktop" />
              Open in XNAT Workstation
            </button>
            <MenuButton
              label="Other viewers"
              cls="btn primary icon"
              items={[
                { label: 'Web viewer', icon: 'eye', onSelect: () => ctx.openViewer(session) },
              ]}
            >
              <Icon name="down" />
            </MenuButton>
          </span>
        </div>
      </div>
      {x.assessors.length > 0 && (
        <div className="chips">
          {x.assessors.map((a) => (
            <Pill key={a.id} tone={a.tone}>
              <Icon name="layers" size={13} />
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
          <Icon name="external" size={14} />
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
                s.type && s.type !== s.desc ? s.type : s.modality,
                s.frames != null ? fmt.plural(s.frames, 'image') : '',
                size ? fmt.bytes(size) : '',
              ].filter(Boolean);
              return (
                <div key={s.id} className="srow" role="listitem">
                  <button
                    className="srow-open"
                    onClick={() => ctx.nav({ ...ctx.route, scan: s.id })}
                    aria-label={`Open scan ${s.id}, ${s.desc}`}
                  >
                    <span className="thumb">
                      <Thumb api={ctx.api} sessionId={session.id} scan={s} />
                      {s.seg && <span className="badge tl">SEG</span>}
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
                  <QualitySelect ctx={ctx} sessionId={session.id} scan={s} />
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
          {reportsHere && (
            <aside className="panel s-report" id="report" aria-label="Report">
              <h3>
                <span className="h3-i">
                  <Icon name="report" />
                  Report
                </span>
                {shown && (
                  <button className="btn ghost sm" onClick={() => setReportFor(null)}>
                    Hide
                  </button>
                )}
              </h3>
              {!shown ? (
                <>
                  <p className="muted">Report text isn't de-identified and can name the patient.</p>
                  <button className="btn sm" onClick={() => setReportFor(session.id)}>
                    Show report
                  </button>
                </>
              ) : report.loading ? (
                <span className="muted">
                  {'Looking up accession '}
                  {session.accession}…
                </span>
              ) : report.error ? (
                <Failed error={report.error} />
              ) : !report.data ? (
                <span className="muted">Scout has no report for this accession.</span>
              ) : (
                <div className="report">
                  {impressionOf(report.data) && (
                    <div className="imp">
                      <h4>Impression</h4>
                      <p>
                        {report.data.followUp ? (
                          <mark>{impressionOf(report.data)}</mark>
                        ) : (
                          impressionOf(report.data)
                        )}
                      </p>
                    </div>
                  )}
                  {impressionOf(report.data) && (
                    <h4>{report.data.findings ? 'Findings' : 'Report text'}</h4>
                  )}
                  {reflow(report.data.findings || report.data.text).map((l, i) => {
                    const m = l.match(/^([^:]{1,40}):\s+(.*)$/);
                    return m ? (
                      <p key={i}>
                        <b>{m[1]}:</b> {m[2]}
                      </p>
                    ) : (
                      <p key={i}>{l}</p>
                    );
                  })}
                </div>
              )}
              {prior && (
                <div className="s-report-f">
                  <button
                    className="btn ghost sm"
                    onClick={() =>
                      ctx.nav({
                        project: session.project,
                        subject: prior.subjectId,
                        session: prior.id,
                      })
                    }
                  >
                    <Icon name="left" />
                    {'Prior: '}
                    {fmt.date(prior.date)}
                  </button>
                </div>
              )}
            </aside>
          )}
        </div>
      )}
      {tab === 'files' && <Files ctx={ctx} session={session} scans={scans.data} files={files} />}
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
          {groups.map((g) => {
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
                      <b>{g.label}</b> <span className="muted">{owner(g)}</span>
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
  const dicom =
    (res.data || []).find((r) => r.label === 'DICOM') ||
    (res.data || []).find((r) => /^dicom$/i.test(r.format) && !/^secondary$/i.test(r.label));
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
          <Icon name="left" size={18} />
        </button>
        <div className="sv-title">
          <h2 className="trunc">
            {scan.id}
            {' · '}
            {scan.desc}
          </h2>
          <div className="d-meta">
            <Mod m={scan.modality || session.modality} />
            {scan.frames && <span className="num">{fmt.plural(scan.frames, 'image')}</span>}
            <span>{fmt.date(session.date)}</span>
            <QualitySelect ctx={ctx} sessionId={session.id} scan={scan} />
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
          <button className="btn" onClick={() => ctx.openViewer(session)}>
            <Icon name="eye" />
            Web viewer
          </button>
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
              <Thumb api={ctx.api} sessionId={session.id} scan={s} size={96} />
              <span>{s.id}</span>
            </button>
          ))}
        </div>
        <Stage ctx={ctx} session={session} scan={scan} />
        <aside className="sv-side" aria-label="Scan details">
          <div className="sv-panels">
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
            <div className="panel sv-dicom">
              <h3>DICOM header</h3>
              <DicomHeader ctx={ctx} session={session} scan={scan} />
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

function Stage({ ctx, session, scan }: { ctx: Ctx; session: Session; scan: Scan }) {
  const canvas = useRef<HTMLCanvasElement>(null);
  const live = ctx.api.mode === 'live';
  const [tiles, setTiles] = useState(16);
  const n = live ? tiles : Math.max(1, scan.frames || 1);
  const [i, setI] = useState(Math.floor(n / 2));
  const [win, setWin] = useState(defaultWindow(scan));
  const [seg, setSeg] = useState(!!scan.seg);
  const [img, setImg] = useState<HTMLImageElement | null>(null);
  const [state, setState] = useState(live ? 'loading' : 'ready');
  useEffect(() => {
    if (!live) return;
    const im = new Image();
    im.onload = () => {
      const t = montageTiles(im, 4);
      setTiles(t);
      setI(Math.floor(t / 2));
      setImg(im);
      setState('ready');
    };
    im.onerror = () => setState('none');
    im.src = ctx.api.montage(session.id, scan) || '';
  }, [live, ctx.api, session.id, scan]);
  useEffect(() => {
    if (!canvas.current) return;
    if (live && img) drawTile(canvas.current, img, i, 4);
    if (!live) drawSlice(canvas.current, scan, n > 1 ? i / (n - 1) : 0.5, { size: 384, win, seg });
  }, [live, n, i, win, seg, img, scan]);
  const step = (d: number) => setI((v) => Math.max(0, Math.min(n - 1, v + d)));
  const drag = useRef<{ y: number; i: number } | null>(null);
  const wheel = (ev: WheelEvent) => {
    ev.preventDefault();
    step(ev.deltaY > 0 ? 1 : -1);
  };
  useEffect(() => {
    const el = canvas.current && canvas.current.parentElement;
    if (!el) return;
    el.addEventListener('wheel', wheel, { passive: false });
    return () => el.removeEventListener('wheel', wheel);
  });
  const w = windowsFor(scan).find((x) => x.id === win);
  const ct = !/^(?:mr|loc|dose|stub)/.test(scan.kind || '') && !live;
  return (
    <div className={`stage-col${live ? '' : ' chips-on'}`}>
      <div
        className="stage"
        tabIndex={0}
        aria-label={`Image ${i + 1} of ${n}. Scroll, drag or use arrow keys to move through the series.`}
        onKeyDown={(ev) => {
          if (ev.key === 'ArrowDown' || ev.key === 'ArrowRight') {
            ev.preventDefault();
            step(1);
          }
          if (ev.key === 'ArrowUp' || ev.key === 'ArrowLeft') {
            ev.preventDefault();
            step(-1);
          }
        }}
        onPointerDown={(ev) => {
          drag.current = { y: ev.clientY, i };
          ev.currentTarget.setPointerCapture(ev.pointerId);
        }}
        onPointerMove={(ev) => {
          if (drag.current)
            setI(
              Math.max(
                0,
                Math.min(
                  n - 1,
                  drag.current.i + Math.round((ev.clientY - drag.current.y) / (live ? 24 : 4)),
                ),
              ),
            );
        }}
        onPointerUp={() => {
          drag.current = null;
        }}
      >
        <canvas ref={canvas} />
        {state === 'loading' && <span className="ov tl">XNAT is preparing a preview…</span>}
        {state === 'none' && <span className="ov tl">No preview for this scan.</span>}
        {state === 'ready' && (
          <>
            <span className="ov tl">
              {session.label}
              <br />
              {scan.id}
              {' · '}
              {scan.desc}
            </span>
            <span className="ov tr num">
              {live ? (n > 1 ? `Preview ${i + 1} of ${n}` : 'Preview') : `Image ${i + 1} of ${n}`}
            </span>
            <span className="ov bl">
              {live
                ? n < 16
                  ? 'Every image in the series'
                  : 'Sampled across the series'
                : ct && w
                  ? `W ${w.w}  L ${w.l}`
                  : w
                    ? w.label
                    : ''}
            </span>
            <span className="ov br">
              {scan.modality || session.modality}
              {seg ? ' · SEG' : ''}
            </span>
          </>
        )}
      </div>
      {n > 1 && (
        <div className="scrub">
          <label className="sr" htmlFor="slice">
            Image
          </label>
          <input
            id="slice"
            type="range"
            min="0"
            max={n - 1}
            value={i}
            onChange={(ev) => setI(+ev.target.value)}
          />
          <span
            className="num muted"
            style={{ fontSize: '13px', minWidth: '72px', textAlign: 'right' }}
          >
            {i + 1}
            {' / '}
            {n}
          </span>
        </div>
      )}
      {!live && (
        <div className="chips">
          {windowsFor(scan).map((x) => (
            <button
              key={x.id}
              className={`chip${win === x.id ? ' on' : ''}`}
              aria-pressed={win === x.id}
              onClick={() => setWin(x.id)}
            >
              {x.label}
            </button>
          ))}
          {scan.seg && (
            <button
              className={`chip${seg ? ' on' : ''}`}
              aria-pressed={seg}
              onClick={() => setSeg(!seg)}
            >
              <Icon name="layers" size={14} />
              Segmentation
            </button>
          )}
        </div>
      )}
    </div>
  );
}
