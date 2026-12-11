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
import { Meters, Timeline, Years, modColor } from './charts';
import type { Ctx } from './ctx';
import { fmt, parseDate, reflow, sortedBy, stripLabel } from './format';
import { isInactive, projectRoles, shownProject, xnatProject, xnatSubject } from './inactive';
import { remember } from './lists';
import { RunCommand, SessionRuns, launchSummary, type Pending } from './runs';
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
  Pager,
  Pill,
  QTONE,
  RolePill,
  SessionThumb,
  Skeleton,
  Thumb,
  Tile,
  copy,
  projectTile,
  projectTotal,
  useDebounced,
  useEscape,
  useLoad,
  useSlow,
} from './ui';
import type { Loaded } from './ui';
import { Incoming, People, Reading, SessionsTable } from './views';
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
  const project = ctx.projects.find((p) => p.id === route.project);
  const prearc = useLoad(() => ctx.api.prearchive(), []);
  // A link to a project now inside Inactive projects opens there.
  const moved =
    !project && route.project ? shownProject(route.project, ctx.projects) : route.project;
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
  const total = projectTotal(project, ctx.counts);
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
                label: ctx.counts?.[p.id]
                  ? `${p.id} · ${fmt.plural(ctx.counts[p.id].total, 'session')}`
                  : p.id,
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
          {total != null && <span className="num">{fmt.plural(total, 'session')}</span>}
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
  const total = projectTotal(project, ctx.counts);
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
            {total != null && (
              <span>
                <b className="num">{fmt.num(total)}</b>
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
const SUBJECTS_PAGE = 100;
const SESSIONS_PAGE = 50;
const ageInDays = (d: string | null | undefined) => {
  const t = parseDate(d);
  return t ? (Date.now() - t.getTime()) / 864e5 : null;
};
const isNew = (d: string | null | undefined) => (ageInDays(d) ?? Infinity) < NEW_DAYS;

const impressionOf = (r: Report | null | undefined) =>
  r ? reflow(stripLabel(r.impression, 'impression')).join(' ') : '';

/** The session the route names: from the subject's sessions when they hold it, else from XNAT. */
function useRouteSession(ctx: Ctx, project: string, subject?: string, session?: string) {
  const { api } = ctx;
  return useLoad(async (): Promise<Session | null> => {
    if (!session) return null;
    const near = subject
      ? (await api.subjectSessions(project, subject).catch(() => [] as Session[])).find(
          (s) => s.id === session,
        )
      : undefined;
    return near || api.session(session);
  }, [project, subject, session]);
}

function Explorer({ ctx, project }: { ctx: Ctx; project: Project }) {
  const { route, nav, api } = ctx;
  const [text, setText] = useState('');
  const q = useDebounced(text.trim(), 400);
  const [sort, setSort] = useState<'inserted' | 'label'>('inserted');
  const listKey = `${project.id}|${q}|${sort}`;
  const [paged, setPaged] = useState({ key: listKey, page: 1 });
  const page = paged.key === listKey ? paged.page : 1;
  const subjects = useLoad(
    () =>
      api.projectSubjects(project.id, {
        q,
        sort,
        dir: sort === 'label' ? 'asc' : 'desc',
        page,
        size: SUBJECTS_PAGE,
      }),
    [project.id, q, sort, page],
    { keep: true },
  );
  const list = subjects.data?.rows || [];
  const own = useLoad(
    () => (route.subject ? api.subjectSessions(project.id, route.subject) : Promise.resolve(null)),
    [project.id, route.subject],
  );
  const sessions = useMemo(
    () => (own.data ? sortedBy(own.data, (s) => s.date || '', -1) : null),
    [own.data],
  );
  const shown = useRouteSession(ctx, project.id, route.subject, route.session);
  const session = shown.data;
  const subject: Subject | null = route.subject
    ? list.find((x) => x.id === route.subject) ||
      (sessions ? { id: route.subject, label: sessions[0]?.subjectLabel || route.subject } : null)
    : null;
  const manyMods = new Set((sessions || []).map((s) => s.modality)).size > 1;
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
      if (ev.key === 'ArrowRight' && level === 'subject' && subject && sessions?.[0]) {
        ev.preventDefault();
        go({ subject: subject.id, session: sessions[0].id });
        focusRow(`row-${sessions[0].id}`);
      }
      if (ev.key === 'ArrowLeft' && level === 'session') {
        ev.preventDefault();
        go({ subject: route.subject });
        focusRow(`row-${route.subject}`);
      }
    };
  const years = useMemo(() => {
    const out: [number | string, Session[]][] = [];
    for (const e of sessions || []) {
      const y = fmt.year(e.date);
      if (!out.length || out[out.length - 1][0] !== y) out.push([y, []]);
      out[out.length - 1][1].push(e);
    }
    return out;
  }, [sessions]);
  const ids = (sessions || []).map((s) => s.id);
  const allSel = ids.length > 0 && ids.every((id) => ctx.sel.has(id));
  return (
    <div
      className="explorer"
      data-show={show}
      data-level={route.session && !route.scan ? 'session' : route.subject ? undefined : 'project'}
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
                  {fmt.num(subjects.data.total)}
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
              onChange={(ev) => setSort(ev.target.value as 'inserted' | 'label')}
            >
              <option value="inserted">Recently added</option>
              <option value="label">Label</option>
            </select>
          </div>
          <div className="field">
            <Icon name="search" />
            <input
              id="subj-q"
              aria-label="Filter subjects"
              placeholder="Subject label"
              value={text}
              onChange={(ev) => setText(ev.target.value)}
            />
          </div>
        </div>
        {subjects.loading && !subjects.data && <Skeleton rows={9} label="Loading subjects" />}
        {subjects.error && (
          <div style={{ padding: '12px' }}>
            <Failed error={subjects.error} />
          </div>
        )}
        <div
          role="listbox"
          aria-label="Subjects"
          aria-busy={subjects.loading}
          className={subjects.loading && subjects.data ? 'busy' : undefined}
          onKeyDown={keys(list, route.subject, 'subject')}
        >
          {list.map((x) => (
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
                  <span className="trunc num">
                    {[
                      x.sessions != null ? fmt.plural(x.sessions, 'session') : '',
                      x.sex ? `${x.sex}${x.age ? ' ' + x.age : ''}` : '',
                      x.inserted ? `added ${fmt.ym(x.inserted)}` : '',
                    ]
                      .filter(Boolean)
                      .join(' · ')}
                  </span>
                </span>
              </span>
              {isNew(x.inserted) && (
                <span className="row-flags">
                  <Pill tone="emerald" title={`Added in the last ${NEW_DAYS} days`}>
                    New
                  </Pill>
                </span>
              )}
            </button>
          ))}
          {subjects.data && !list.length && (
            <p className="muted" style={{ padding: '16px 12px', fontSize: '13px' }}>
              {q ? `No subject label contains “${q}”.` : 'No subjects yet.'}
            </p>
          )}
        </div>
        {subjects.data && subjects.data.total > SUBJECTS_PAGE && (
          <div className="pane-f">
            <Pager
              page={subjects.data.page}
              size={subjects.data.size || SUBJECTS_PAGE}
              total={subjects.data.total}
              label="subject"
              onPage={(p) => setPaged({ key: listKey, page: p })}
            />
          </div>
        )}
      </section>
      {route.subject && (
        <section className="pane p-sessions" aria-label="Sessions">
          <div className="pane-h">
            <div className="pane-t">
              <span className="pane-who">
                <button className="btn ghost sm pane-back" onClick={back}>
                  <Icon name="left" />
                  Subjects
                </button>
                <span className="trunc">{subject?.label || route.subject}</span>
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
          {own.loading && <Skeleton rows={4} label="Loading sessions" />}
          {own.error && (
            <div style={{ padding: '12px' }}>
              <Failed error={own.error} />
            </div>
          )}
          {sessions && !sessions.length && (
            <p className="muted" style={{ padding: '16px 12px', fontSize: '13px' }}>
              No sessions you can open.
            </p>
          )}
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
                    onClick={() => go({ subject: route.subject, session: e.id })}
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
        {route.session ? (
          session ? (
            route.scan ? (
              <ScanView key={session.id + route.scan} ctx={ctx} session={session} />
            ) : (
              <SessionDetail key={session.id} ctx={ctx} session={session} />
            )
          ) : shown.loading ? (
            <div className="detail-in">
              <Skeleton rows={6} label="Loading the session" />
            </div>
          ) : (
            <div className="detail-in">
              <Gone what="session" id={route.session} error={shown.error} />
            </div>
          )
        ) : route.subject ? (
          subject && sessions ? (
            <SubjectDetail
              key={subject.id}
              ctx={ctx}
              subject={subject}
              sessions={sessions}
              project={project}
            />
          ) : own.error ? null : (
            <div className="detail-in">
              <Skeleton rows={6} label="Loading the subject" />
            </div>
          )
        ) : (
          <ProjectOverview ctx={ctx} project={project} subjects={subjects.data?.total ?? null} />
        )}
      </section>
    </div>
  );
}

/** Says plainly that something the page was asked for can't be shown to this user. */
export function Gone({ what, id, error }: { what: string; id: string; error?: Error | null }) {
  if (error) return <Failed error={error} />;
  return (
    <div className="note t-slate">
      <Icon name="lock" />
      <span>
        {`This ${what} (`}
        <span className="mono">{id}</span>
        {
          ") is no longer visible to you. It may have been deleted, or moved to a project you can't open."
        }
      </span>
    </div>
  );
}

function ProjectOverview({
  ctx,
  project,
  subjects,
}: {
  ctx: Ctx;
  project: Project;
  subjects: number | null;
}) {
  const first = useLoad(
    () =>
      ctx.api.projectSessions(project.id, {
        sort: 'date',
        dir: 'desc',
        page: 1,
        size: SESSIONS_PAGE,
      }),
    [project.id],
  );
  const slow = useSlow(first.data || first.error ? null : `overview:${project.id}`);
  const data = first.data;
  const years = data?.facets?.year || [];
  const known = years.filter((y) => /^\d{4}$/.test(y.value)).map((y) => +y.value);
  const mods = [...(data?.facets?.modality || [])].sort((a, b) => b.count - a.count);
  const shownMods = mods.slice(0, 6);
  const rest = mods.slice(6).reduce((a, m) => a + m.count, 0);
  const recent = (data?.rows || []).slice(0, 5);
  const open = (s: Session) =>
    ctx.nav({ project: project.id, subject: s.subjectId, session: s.id });
  if (first.error)
    return (
      <div className="detail-in">
        <Failed error={first.error} />
      </div>
    );
  if (!data)
    return (
      <div className="detail-in">
        {slow ? <Reading ctx={ctx} project={project} /> : <Skeleton rows={7} label="Loading" />}
      </div>
    );
  return (
    <div className="detail-in ov-page">
      <div className="ov-stats">
        <div className="panel stat">
          <span>Sessions</span>
          <b>{fmt.num(data.total)}</b>
          {known.length > 0 && (
            <small className="num">
              {Math.min(...known)}
              {Math.max(...known) > Math.min(...known) ? ` to ${Math.max(...known)}` : ''}
            </small>
          )}
        </div>
        <div className="panel stat">
          <span>Subjects</span>
          <b>{subjects == null ? '…' : fmt.num(subjects)}</b>
          {subjects ? (
            <small className="num">{`${(data.total / subjects).toFixed(1)} sessions each on average`}</small>
          ) : null}
        </div>
        {recent[0] && (
          <div className="panel stat">
            <span>Latest exam</span>
            <b>{fmt.date(recent[0].date)}</b>
            <small>{`${recent[0].subjectLabel} · ${recent[0].modality || 'no modality'}`}</small>
          </div>
        )}
      </div>
      {data.total > 0 && (
        <div className="cols2">
          <section className="panel" aria-label="Sessions per year">
            <h3>Sessions per year</h3>
            <Years facets={years} height={150} label="Sessions per exam year" />
          </section>
          <section className="panel" aria-label="By modality">
            <h3>By modality</h3>
            <Meters
              label="Sessions by modality"
              total={data.total}
              items={[
                ...shownMods.map((m) => ({
                  key: m.value,
                  label: <Mod m={m.value} />,
                  value: m.count,
                  color: modColor(m.value),
                })),
                ...(rest
                  ? [{ key: '~rest', label: 'Other', value: rest, color: modColor('') }]
                  : []),
              ]}
            />
          </section>
        </div>
      )}
      {recent.length > 0 && (
        <section className="panel ov-recent" aria-label="Latest exams">
          <h3>
            <span>Latest exams</span>
            <button
              className="link"
              onClick={() => ctx.nav({ project: project.id, tab: 'sessions' })}
            >
              {`All ${fmt.plural(data.total, 'session')}`}
              <Icon name="right" size={14} />
            </button>
          </h3>
          {recent.map((s) => (
            <button key={s.id} className="row ov-row" onClick={() => open(s)}>
              <SessionThumb api={ctx.api} sessionId={s.id} />
              <span className="row-main">
                <span className="row-l1">
                  <span className="trunc">{s.subjectLabel}</span>
                  <Mod m={s.modality} />
                </span>
                <span className="row-l2">
                  <span className="trunc">{s.type || s.label}</span>
                </span>
                <span className="row-l2 num">{fmt.date(s.date)}</span>
              </span>
              <span className="row-when">{`added ${fmt.rel(s.inserted)}`}</span>
            </button>
          ))}
        </section>
      )}
      {!data.total && (
        <div className="panel empty">
          <Tile tone="slate" icon="folder" />
          <span>No sessions in this project yet.</span>
        </div>
      )}
    </div>
  );
}

function SubjectDetail({
  ctx,
  subject,
  sessions: newest,
  project,
}: {
  ctx: Ctx;
  subject: Subject;
  sessions: Session[];
  project: Project;
}) {
  const sessions = useMemo(() => sortedBy(newest, (s) => s.date || '', 1), [newest]);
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
          {sessions.length > 1 && <Timeline sessions={sessions} onOpen={open} />}
          <ol className="tline" aria-label="Sessions over time">
            {sessions.map((s, i) => {
              const note = s.type || s.label;
              return (
                <li key={s.id} className={s === latest ? 'last' : ''}>
                  {i > 0 && (
                    <span className="tline-gap">{fmt.gap(sessions[i - 1].date, s.date)}</span>
                  )}
                  <button className="tline-stop" onClick={() => open(s)}>
                    <span
                      className="tline-dot"
                      style={{ background: modColor(s.modality) }}
                      aria-hidden="true"
                    />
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
export function QualitySelect({ ctx, session, scan }: { ctx: Ctx; session: Session; scan: Scan }) {
  const sessionId = session.id;
  const q = ctx.quality[sessionId + '/' + scan.id] || scan.quality || '';
  const role = projectRoles(ctx.projects).get(xnatProject(session));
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
  const [running, setRunning] = useState(false);
  const [pending, setPending] = useState<Pending | null>(null);
  const inProject = ctx.route.view === 'project';
  const groups = files.data || [];
  const total = groups.reduce((a, g) => a + g.size, 0);
  const nFiles = groups.reduce((a, g) => a + g.files.length, 0);
  const sizeOf = (s: Scan) =>
    s.size ??
    (files.data
      ? groups.filter((g) => g.kind === 'scan' && g.owner === s.id).reduce((a, g) => a + g.size, 0)
      : null);
  const siblings = useLoad(
    () =>
      inProject && reportsHere
        ? ctx.api.subjectSessions(session.project, session.subjectId)
        : Promise.resolve(null),
    [inProject, reportsHere, session.project, session.subjectId],
  );
  const prior = (siblings.data || [])
    .filter((s) => s.id !== session.id && s.date && s.date < session.date)
    .sort((a, b) => b.date.localeCompare(a.date))[0];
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
            <button className="btn" onClick={() => setRunning(true)}>
              <Icon name="orchestrator" />
              Run a command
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
      {tab === 'runs' && (
        <SessionRuns
          ctx={ctx}
          session={session}
          pending={pending}
          onLaunched={(p, r) => {
            setPending(p);
            ctx.toast(launchSummary(r));
          }}
        />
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
      {running && (
        <RunCommand
          ctx={ctx}
          sessions={[session]}
          onLaunched={(command, r) => {
            setRunning(false);
            setPending({
              wrapperId: command.wrapperId,
              label: command.label,
              at: r.at || Date.now(),
            });
            setTab('runs');
            ctx.toast(launchSummary(r));
          }}
          onClose={() => setRunning(false)}
        />
      )}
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
