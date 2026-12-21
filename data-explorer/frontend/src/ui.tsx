/* Shared pieces, drawn like the launchpad: tone tiles, pills, drawers and dialogs. */
import { Component, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import type {
  DependencyList,
  KeyboardEvent as ReactKeyboardEvent,
  ReactNode,
  RefObject,
} from 'react';
import { MOD_TONE, ROLE, fmt, typesInWords } from './format';
import { countsOf, isInactive } from './inactive';
import type { Go } from './route';
import { isRoutine } from './scans';
import type {
  Api,
  Dir,
  ModalityCounts,
  Person,
  Project,
  ProjectRole,
  Scan,
  Session,
  Tone,
} from './types';

const P: Record<string, string> = {
  users:
    'M9 4a4 4 0 1 0 0 8 4 4 0 0 0 0-8zM2 21a7 7 0 0 1 14 0M16 4a4 4 0 0 1 0 8M22 21a7 7 0 0 0-5-6.7',
  imaging:
    'M3 5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2zM8 8a4 6 0 0 0 8 0M7 13c1 4 9 4 10 0M12 7v10',
  orchestrator: 'M3 3h6v6H3zM15 15h6v6h-6zM6 9v3a3 3 0 0 0 3 3h6',
  search: 'M11 4a7 7 0 1 0 0 14 7 7 0 0 0 0-14zM21 21l-5-5',
  filter: 'M4 5h16l-6 7.5V19l-4-2v-4.5z',
  down: 'M6 9l6 6 6-6',
  right: 'M9 6l6 6-6 6',
  left: 'M15 6l-6 6 6 6',
  x: 'M6 6l12 12M18 6L6 18',
  check: 'M5 12l5 5 9-10',
  arrow: 'M5 12h14M13 6l6 6-6 6',
  download: 'M12 4v11M7 10l5 5 5-5M5 20h14',
  trash: 'M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13M10 11v6M14 11v6',
  eye: 'M2 12s4-7 10-7 10 7 10 7-4 7-10 7S2 12 2 12zM12 9a3 3 0 1 0 0 6 3 3 0 0 0 0-6z',
  layers: 'M12 3l9 5-9 5-9-5zM3 13l9 5 9-5',
  report: 'M7 3h7l5 5v13H7zM14 3v5h5M10 13h6M10 17h6',
  external: 'M14 4h6v6M20 4l-9 9M18 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h5',
  copy: 'M9 9h11v11H9zM5 15H4V4h11v1',
  lock: 'M6 11h12v10H6zM8 11V7a4 4 0 0 1 8 0v4',
  inbox: 'M3 13l3-8h12l3 8v6H3zM3 13h5l1 3h6l1-3h5',
  folder: 'M3 6a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z',
  user: 'M12 4a4 4 0 1 0 0 8 4 4 0 0 0 0-8zM4 21a8 8 0 0 1 16 0',
  session: 'M4 4h16v16H4zM4 9h16M9 9v11',
  scan: 'M4 7V4h3M17 4h3v3M20 17v3h-3M7 20H4v-3M8 12a4 4 0 1 0 8 0 4 4 0 0 0-8 0z',
  alert: 'M12 3l10 18H2zM12 10v5M12 18v.5',
  info: 'M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18zM12 11v5M12 8v.5',
  plus: 'M12 5v14M5 12h14',
  minus: 'M5 12h14',
  grid: 'M4 4h7v7H4zM13 4h7v7h-7zM4 13h7v7H4zM13 13h7v7h-7z',
  shield: 'M12 3l8 3v6c0 5-3.5 8-8 9-4.5-1-8-4-8-9V6z',
  clock: 'M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18zM12 7v5l3 3',
  list: 'M9 6h11M9 12h11M9 18h11M4.5 6h.01M4.5 12h.01M4.5 18h.01',
  more: 'M6 12a1 1 0 1 0-2 0 1 1 0 1 0 2 0zM13 12a1 1 0 1 0-2 0 1 1 0 1 0 2 0zM20 12a1 1 0 1 0-2 0 1 1 0 1 0 2 0z',
  desktop: 'M3 4h18v12H3zM8 20h8M12 16v4',
};
/** Sized by the font size around it. */
export function Icon({ name }: { name: string }) {
  return (
    <svg
      className="i"
      width={16}
      height={16}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.8"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <path d={P[name] || P.folder} />
    </svg>
  );
}
export const Tile = ({ tone, icon, size }: { tone?: Tone; icon: string; size?: number }) => (
  <span
    className={`tile t-${tone || 'indigo'}`}
    style={size ? { width: size, height: size } : undefined}
  >
    <Icon name={icon} />
  </span>
);
/** A project's tile: one colour for every project the user can open, a gray lock for the rest. */
export const projectTile = (p: { id: string; role: ProjectRole }): { tone: Tone; icon: string } => {
  const locked = !isInactive(p) && p.role === 'none';
  return {
    tone: locked ? 'slate' : 'indigo',
    icon: isInactive(p) ? 'layers' : locked ? 'lock' : 'folder',
  };
};
export const Pill = ({
  tone,
  dot,
  children,
  title,
}: {
  tone?: Tone;
  dot?: boolean;
  children?: ReactNode;
  title?: string;
}) => (
  <span className={`pill ${dot ? 'dot ' : ''}t-${tone || 'slate'}`} title={title}>
    {children}
  </span>
);
export const Mod = ({ m }: { m?: string }) => (
  <span className={`mod t-${(m && MOD_TONE[m]) || 'slate'}`}>{m || '—'}</span>
);
export const RolePill = ({ role }: { role: ProjectRole | string }) => {
  const r = ROLE[role as ProjectRole] || ROLE.viewer;
  return (
    <Pill tone={r.tone} dot title={r.can}>
      {r.label}
    </Pill>
  );
};
export const QTONE: Record<string, Tone> = {
  usable: 'emerald',
  questionable: 'amber',
  unusable: 'rose',
};
const STATUS: Record<string, [string, Tone]> = {
  READY: ['Ready', 'emerald'],
  CONFLICT: ['Conflict', 'amber'],
  ERROR: ['Error', 'rose'],
  RECEIVING: ['Receiving', 'indigo'],
  BUILDING: ['Building', 'indigo'],
  ARCHIVING: ['Archiving', 'indigo'],
  QUEUED_ARCHIVING: ['Queued', 'indigo'],
};
export const StatusPill = ({ status }: { status: string }) => {
  const [l, t]: [string, Tone] = STATUS[status] || [status || '—', 'slate'];
  return (
    <Pill tone={t} dot>
      {l}
    </Pill>
  );
};
export const Avatar = ({ name, accent }: { name?: string; accent?: boolean }) => {
  const parts = String(name || '?')
    .trim()
    .split(/\s+/);
  return (
    <span className={`avatar${accent ? ' ind' : ''}`} aria-hidden="true">
      {(parts[0][0] + (parts.length > 1 ? parts[parts.length - 1][0] : '')).toUpperCase()}
    </span>
  );
};
/** A scan's thumbnail, or "No preview" where there is none. */
export function Thumb({ api, sessionId, scan }: { api: Api; sessionId: string; scan: Scan }) {
  const [failed, setFailed] = useState(false);
  const src = api.thumb(sessionId, scan);
  if (src && !failed)
    return (
      <img
        src={src}
        alt=""
        loading="lazy"
        onError={() => setFailed(true)}
        style={{ width: '100%', height: '100%', objectFit: 'contain', display: 'block' }}
      />
    );
  return (
    <span
      style={{
        display: 'flex',
        height: '100%',
        alignItems: 'center',
        justifyContent: 'center',
        color: 'var(--viewer-ink)',
        font: '12px var(--mono)',
      }}
    >
      No preview
    </span>
  );
}

/** A session's first image scan, read from XNAT only once the picture scrolls into view. */
export function SessionThumb({ api, sessionId }: { api: Api; sessionId: string }) {
  const ref = useRef<HTMLSpanElement>(null);
  const [seen, setSeen] = useState(false);
  useEffect(() => {
    const el = ref.current;
    if (!el || seen || typeof IntersectionObserver === 'undefined') return undefined;
    const io = new IntersectionObserver(
      ([e]) => {
        if (e.isIntersecting) {
          setSeen(true);
          io.disconnect();
        }
      },
      { rootMargin: '120px' },
    );
    io.observe(el);
    return () => io.disconnect();
  }, [seen]);
  const scans = useLoad(
    () => (seen ? api.scans(sessionId) : Promise.resolve(null)),
    [seen, sessionId],
  );
  const scan = scans.data && (scans.data.find((x) => !isRoutine(x)) || scans.data[0]);
  return (
    <span ref={ref} className="thumb s-thumb" aria-hidden="true">
      {scan && <Thumb api={api} sessionId={sessionId} scan={scan} />}
    </span>
  );
}

export function Toast({ text }: { text: string }) {
  if (!text) return null;
  return (
    <div className="toast" role="status">
      <Icon name="check" />
      {text}
    </div>
  );
}

export function useEscape(onClose: () => void) {
  useEffect(() => {
    const f = (ev: KeyboardEvent) => {
      if (ev.key === 'Escape') {
        ev.stopPropagation();
        onClose();
      }
    };
    window.addEventListener('keydown', f, true);
    return () => window.removeEventListener('keydown', f, true);
  }, [onClose]);
}

export function Drawer({
  onClose,
  head,
  children,
  foot,
  label,
}: {
  onClose: () => void;
  head?: ReactNode;
  children?: ReactNode;
  foot?: ReactNode;
  label?: string;
}) {
  useEscape(onClose);
  return (
    <div>
      <div className="scrim" onClick={onClose} />
      <aside className="drawer" role="dialog" aria-modal="true" aria-label={label}>
        <div className="drawer-h">
          {head}
          <button className="btn ghost icon" onClick={onClose} aria-label="Close">
            <Icon name="x" />
          </button>
        </div>
        <div className="drawer-b">{children}</div>
        {foot && <div className="drawer-f">{foot}</div>}
      </aside>
    </div>
  );
}

export function Modal({
  title,
  onClose,
  children,
  foot,
  wide,
}: {
  title: string;
  onClose: () => void;
  children?: ReactNode;
  foot?: ReactNode;
  wide?: boolean;
}) {
  useEscape(onClose);
  return (
    <div className="modal-wrap" onMouseDown={(ev) => ev.target === ev.currentTarget && onClose()}>
      <div
        className="modal"
        role="dialog"
        aria-modal="true"
        aria-label={title}
        style={wide ? { width: 'min(100%, 760px)' } : undefined}
      >
        <div className="modal-h">
          <h2>{title}</h2>
          <button className="btn ghost icon" onClick={onClose} aria-label="Close">
            <Icon name="x" />
          </button>
        </div>
        <div className="modal-b">{children}</div>
        {foot && <div className="modal-f">{foot}</div>}
      </div>
    </div>
  );
}

// Projects from the list in hand; subjects and sessions (by label or accession) from XNAT.
export interface PaletteItem {
  key: string;
  icon: string;
  tone: Tone;
  title: string;
  sub: string;
  go: Go;
}

export function Palette({
  api,
  projects,
  counts,
  onPick,
  onClose,
  actions,
  ask,
}: {
  api: Api;
  projects: Project[];
  counts?: Record<string, ModalityCounts> | null;
  onPick: (item: PaletteItem) => void;
  onClose: () => void;
  actions: PaletteItem[];
  ask?: (q: string) => PaletteItem;
}) {
  const [q, setQ] = useState('');
  const [at, setAt] = useState(0);
  useEscape(onClose);
  const s = q.trim().toLowerCase();
  const typed = useDebounced(q.trim(), 250);
  const found = useLoad(
    () => (typed.length >= 2 ? api.quick(typed) : Promise.resolve(null)),
    [typed],
    { keep: true },
  );
  const searching = s.length >= 2 && (typed.toLowerCase() !== s || found.loading);
  const groups = useMemo(() => {
    const name = (id: string) => projects.find((p) => p.id === id)?.name ?? id;
    const sized = (p: Project) => {
      const n = projectTotal(p, counts);
      return n == null ? '' : ` · ${fmt.plural(n, 'session')}`;
    };
    const shown = projects
      .filter((p) => p.role !== 'none' || !s)
      .filter(
        (p) =>
          !s ||
          p.id.toLowerCase().includes(s) ||
          p.name.toLowerCase().includes(s) ||
          (p.description || '').toLowerCase().includes(s),
      )
      .slice(0, s ? 6 : 4)
      .map(
        (p): PaletteItem => ({
          key: 'p' + p.id,
          ...projectTile(p),
          title: p.name,
          sub: `${isInactive(p) ? fmt.plural(p.parts?.length, 'project') : p.id}${sized(p)}`,
          go: { project: p.id },
        }),
      );
    const hit = s.length >= 2 && found.data ? found.data : null;
    const subjects = (hit?.subjects || []).slice(0, 6).map(
      (x): PaletteItem => ({
        key: 's' + x.project + x.id,
        icon: 'user',
        tone: 'slate',
        title: x.label,
        sub: name(x.project),
        go: { project: x.project, subject: x.id },
      }),
    );
    const sessions = (hit?.sessions || []).slice(0, 8).map(
      (x): PaletteItem => ({
        key: 'e' + x.id,
        icon: 'session',
        tone: MOD_TONE[x.modality] || 'slate',
        title: x.label,
        sub: `${name(x.project)} · ${fmt.date(x.date)}${x.accession ? ' · Accession ' + x.accession : ''}`,
        go: { project: x.project, subject: x.subjectId, session: x.id },
      }),
    );
    const acts = actions.filter((a) => !s || a.title.toLowerCase().includes(s));
    const asking = ask && s.length >= 2 ? [ask(q.trim())] : [];
    return (
      [
        ['Projects', shown],
        ['Subjects', subjects],
        ['Sessions', sessions],
        ['Find sessions', asking],
        ['Go to', acts],
      ] as [string, PaletteItem[]][]
    ).filter(([, l]) => l.length);
  }, [q, s, projects, counts, found.data, actions, ask]);
  const flat = groups.flatMap(([, l]) => l);
  const key = (ev: ReactKeyboardEvent) => {
    if (ev.key === 'ArrowDown') {
      ev.preventDefault();
      setAt((a) => Math.min(flat.length - 1, a + 1));
    }
    if (ev.key === 'ArrowUp') {
      ev.preventDefault();
      setAt((a) => Math.max(0, a - 1));
    }
    if (ev.key === 'Enter' && flat[at]) {
      ev.preventDefault();
      onPick(flat[at]);
    }
  };
  let n = -1;
  return (
    <div className="modal-wrap" onMouseDown={(ev) => ev.target === ev.currentTarget && onClose()}>
      <div className="modal" role="dialog" aria-modal="true" aria-label="Search Data Explorer">
        <label className="sr" htmlFor="pal-q">
          Search projects, subjects, sessions or accession numbers
        </label>
        <input
          id="pal-q"
          className="pal-in"
          autoFocus
          placeholder="Go to a project, subject, session or accession number…"
          value={q}
          onChange={(ev) => {
            setQ(ev.target.value);
            setAt(0);
          }}
          onKeyDown={key}
          role="combobox"
          aria-expanded="true"
          aria-controls="pal-list"
          autoComplete="off"
        />
        <div className="pal-list" id="pal-list" role="listbox" aria-busy={searching}>
          {groups.map(([g, list]) => (
            <div key={g}>
              <div className="pal-g">{g}</div>
              {list.map((it) => {
                n++;
                const i = n;
                return (
                  <button
                    key={it.key}
                    role="option"
                    aria-selected={i === at}
                    className={`pal-item${i === at ? ' on' : ''}`}
                    onMouseEnter={() => setAt(i)}
                    onClick={() => onPick(it)}
                  >
                    <Tile tone={it.tone} icon={it.icon} />
                    <span className="row-main">
                      <span className="trunc" style={{ fontWeight: 600 }}>
                        {it.title}
                      </span>
                      <span className="trunc muted" style={{ fontSize: '12.5px' }}>
                        {it.sub}
                      </span>
                    </span>
                  </button>
                );
              })}
            </div>
          ))}
          {searching && (
            <div className="pal-g pal-wait">
              <span className="spin sm" aria-hidden="true" />
              Searching subjects and sessions in XNAT…
            </div>
          )}
          {s.length >= 2 && <NotSearched types={found.data?.partial} />}
          {found.error && s.length >= 2 && (
            <div style={{ padding: '8px 12px' }}>
              <Failed error={found.error} />
            </div>
          )}
          {!flat.length && !searching && (
            <div className="empty" style={{ padding: '32px' }}>
              {s.length < 2
                ? 'Type two or more characters to search subjects and sessions.'
                : `Nothing matches “${q.trim()}”.`}
            </div>
          )}
        </div>
        <div className="pal-foot">
          <span>
            <kbd>↑</kbd> <kbd>↓</kbd>
            {' to move'}
          </span>
          <span>
            <kbd>Enter</kbd>
            {' to open'}
          </span>
          <span>
            <kbd>Esc</kbd>
            {' to close'}
          </span>
        </div>
      </div>
    </div>
  );
}

// A crumb that switches to a sibling: projects, subjects, sessions or scans.
export interface SwitchItem {
  key: string;
  title: string;
  sub?: string;
  go: Go;
}

export function Switcher({
  items,
  search,
  current,
  onPick,
  onClose,
  rect,
}: {
  items?: SwitchItem[];
  /** Asks XNAT for the items matching what is typed, in place of filtering ``items``. */
  search?: (q: string) => Promise<SwitchItem[]>;
  current?: string;
  onPick: (item: SwitchItem) => void;
  onClose: () => void;
  rect: DOMRect;
}) {
  const [q, setQ] = useState('');
  useEscape(onClose);
  useEffect(() => {
    const f = (ev: MouseEvent) => {
      if (!(ev.target as Element).closest('.menu')) onClose();
    };
    document.addEventListener('mousedown', f);
    return () => document.removeEventListener('mousedown', f);
  }, [onClose]);
  const typed = useDebounced(q.trim(), 300);
  const found = useLoad(() => (search ? search(typed) : Promise.resolve(null)), [typed, !!search], {
    keep: true,
  });
  const list = search ? found.data || [] : items || [];
  const s = q.trim().toLowerCase();
  const shown = (
    search
      ? list
      : list.filter(
          (it) =>
            !s || it.title.toLowerCase().includes(s) || (it.sub || '').toLowerCase().includes(s),
        )
  ).slice(0, 200);
  return (
    <div
      className="menu"
      role="menu"
      style={{
        left: Math.min(rect.left, window.innerWidth - 336) + 'px',
        top: rect.bottom + 6 + 'px',
        maxHeight: '60vh',
        display: 'flex',
        flexDirection: 'column',
      }}
    >
      {(search || list.length > 8) && (
        <div className="field" style={{ margin: '2px 2px 6px' }}>
          <Icon name="search" />
          <input
            autoFocus
            aria-label={search ? 'Search' : 'Filter'}
            placeholder={search ? 'Search by label…' : `Filter ${list.length}…`}
            value={q}
            onChange={(ev) => setQ(ev.target.value)}
          />
        </div>
      )}
      <div style={{ overflowY: 'auto' }}>
        {search && found.loading && !found.data && <div className="menu-note">Searching…</div>}
        {found.error && <div className="menu-note">{found.error.message}</div>}
        {search && found.data && !shown.length && <div className="menu-note">No match.</div>}
        {shown.map((it) => (
          <button
            key={it.key}
            role="menuitem"
            className={`menu-item${it.key === current ? ' on' : ''}`}
            onClick={() => onPick(it)}
          >
            <span className="row-main">
              <span className="trunc" style={{ fontWeight: it.key === current ? 600 : 500 }}>
                {it.title}
              </span>
              {it.sub && <small className="trunc">{it.sub}</small>}
            </span>
            {it.key === current && <Icon name="check" />}
          </button>
        ))}
      </div>
    </div>
  );
}

export interface MenuAction {
  label: string;
  icon?: string;
  badge?: ReactNode;
  onSelect: () => void;
}

/** A button that opens a short list of actions under it. */
export function MenuButton({
  label,
  cls,
  items,
  head,
  width,
  children,
}: {
  label: string;
  cls?: string;
  items: MenuAction[];
  head?: ReactNode;
  width?: number;
  children?: ReactNode;
}) {
  const btn = useRef<HTMLButtonElement>(null);
  const [rect, setRect] = useState<DOMRect | null>(null);
  const close = useCallback(() => setRect(null), []);
  return (
    <>
      <button
        ref={btn}
        type="button"
        className={cls || 'btn ghost icon'}
        aria-label={label}
        title={label}
        aria-haspopup="menu"
        aria-expanded={!!rect}
        onClick={() => setRect(rect ? null : btn.current!.getBoundingClientRect())}
      >
        {children || <Icon name="more" />}
      </button>
      {rect && (
        <ActionMenu width={width} rect={rect} anchor={btn} onClose={close}>
          {head && <div className="menu-note">{head}</div>}
          {items.map((it, i) => (
            <button
              key={`${i}:${it.label}`}
              type="button"
              role="menuitem"
              className="menu-item"
              autoFocus={i === 0}
              onClick={() => {
                close();
                it.onSelect();
              }}
            >
              {it.icon && <Icon name={it.icon} />}
              {it.label}
              {it.badge && <span style={{ marginLeft: 'auto' }}>{it.badge}</span>}
            </button>
          ))}
        </ActionMenu>
      )}
    </>
  );
}

/** A menu under the button at ``rect``, closed by Escape or a click outside it. With ``flip`` it
    opens upwards from a button near the bottom of the window. */
export function ActionMenu({
  width = 220,
  rect,
  anchor,
  onClose,
  flip,
  className,
  children,
}: {
  width?: number;
  rect: DOMRect;
  anchor: RefObject<HTMLButtonElement | null>;
  onClose: () => void;
  flip?: boolean;
  className?: string;
  children: ReactNode;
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
  const up = flip && window.innerHeight - rect.bottom < 280 && rect.top > window.innerHeight / 2;
  return createPortal(
    <div
      className={['menu act-menu', className].filter(Boolean).join(' ')}
      role="menu"
      style={{
        left: Math.max(8, Math.min(rect.right - width, window.innerWidth - width - 8)) + 'px',
        ...(up
          ? { bottom: window.innerHeight - rect.top + 6 + 'px', maxHeight: rect.top - 16 + 'px' }
          : {
              top: rect.bottom + 6 + 'px',
              maxHeight: Math.max(160, window.innerHeight - rect.bottom - 16) + 'px',
            }),
        width: width + 'px',
        overflowY: 'auto',
      }}
    >
      {children}
    </div>,
    document.body,
  );
}

export async function copy(text: string, toast: (text: string) => void) {
  try {
    await navigator.clipboard.writeText(text);
    toast('Copied');
  } catch {
    toast('Select the text to copy it.');
  }
}

export interface Loaded<T> {
  data: T | null;
  error: Error | null;
  loading: boolean;
  /** Whether a load, first or again, is still out. */
  busy: boolean;
}

/** What ``fn`` resolves to, loaded again whenever ``deps`` (plain values) change. A new ``refresh``
    loads the same thing again while what was loaded stays shown, and stays if that load fails.
    With ``keep``, what was loaded for the old ``deps`` stays shown, marked loading, until the new
    load is in. */
export function useLoad<T>(
  fn: () => Promise<T>,
  deps: DependencyList,
  { refresh = 0, keep = false }: { refresh?: number | string; keep?: boolean } = {},
): Loaded<T> {
  const key = JSON.stringify(deps);
  const fnRef = useRef(fn);
  useEffect(() => {
    fnRef.current = fn;
  });
  const [state, setState] = useState<{
    key: string;
    refresh: number | string;
    data: T | null;
    error: Error | null;
  } | null>(null);
  useEffect(() => {
    let live = true;
    fnRef.current().then(
      (data) => live && setState({ key, refresh, data, error: null }),
      (error: Error) =>
        live &&
        setState((s) =>
          refresh && s && s.key === key && s.data !== null
            ? { ...s, refresh }
            : { key, refresh, data: null, error },
        ),
    );
    return () => {
      live = false;
    };
  }, [key, refresh]);
  const busy = !state || state.key !== key || state.refresh !== refresh;
  if (state?.key === key) return { data: state.data, error: state.error, loading: false, busy };
  if (keep && state && state.data !== null)
    return { data: state.data, error: null, loading: true, busy };
  return { data: null, error: null, loading: true, busy };
}

/** The people Data Explorer knows by a name or username starting with ``q``, once typing pauses. */
export function usePeople(api: Api, q: string) {
  const [found, setFound] = useState<Person[]>([]);
  useEffect(() => {
    if (!q.trim()) return undefined;
    const t = setTimeout(() => api.findPeople(q).then(setFound, () => setFound([])), 200);
    return () => clearTimeout(t);
  }, [q, api]);
  return q.trim() ? found : [];
}

/** People to pick from, or ``empty`` when there are none. With ``needsXnat``, someone XNAT doesn't
    know yet can't be picked. */
export function PeopleFound({
  people,
  onPick,
  empty,
  needsXnat,
}: {
  people: Person[];
  onPick: (p: Person) => void;
  empty: ReactNode;
  needsXnat?: boolean;
}) {
  return (
    <div className="suggest" role="listbox" aria-label="People">
      {people.map((p) => (
        <button
          key={p.username}
          className="li"
          role="option"
          aria-selected={false}
          disabled={needsXnat && p.xnat === false}
          onClick={() => onPick(p)}
        >
          <Avatar name={p.name || p.username} />
          <span className="row-main">
            <span style={{ fontWeight: 600 }}>{p.name || p.username}</span>
            <span className="row-l2">
              {p.username}
              {needsXnat && p.xnat === false ? ' · no XNAT account yet' : ''}
            </span>
          </span>
        </button>
      ))}
      {!people.length && (
        <p className="muted" style={{ margin: 0, fontSize: '13px' }}>
          {empty}
        </p>
      )}
    </div>
  );
}

/** Calls ``fn`` every ``ms`` while ``ms`` is set, skipping a turn while ``busy`` says the last
 call's read is still out, so a slow read lands before the next starts. */
export function usePoll(
  fn: () => void,
  ms: number | null,
  busy: boolean | { current: boolean } | (() => boolean) = false,
) {
  const latest = useRef({ fn, busy });
  useEffect(() => {
    latest.current = { fn, busy };
  });
  useEffect(() => {
    if (ms == null) return undefined;
    const t = setInterval(() => {
      const { fn, busy } = latest.current;
      if (!(typeof busy === 'function' ? busy() : typeof busy === 'boolean' ? busy : busy.current))
        fn();
    }, ms);
    return () => clearInterval(t);
  }, [ms]);
}

/** For a field that searches people: password managers ignore autocomplete="off", so each is
 * told by its own attribute (1Password, LastPass, Bitwarden, Dashlane) not to fill it. */
export const NOT_A_LOGIN = {
  autoComplete: 'off',
  'data-1p-ignore': '',
  'data-lpignore': 'true',
  'data-bwignore': '',
  'data-form-type': 'other',
} as const;

// How often to look again while waiting on XNAT: often at first, then now and then.
export const WAIT_FAST_MS = 3000;
export const WAIT_SLOW_MS = 30_000;
export const WAIT_FAST_FOR_MS = 120_000;
/** How often to poll while ``waiting``: every 3 seconds for its first 2 minutes, then every 30;
 null while not waiting. */
export function useWaitMs(waiting: boolean) {
  const [state, setState] = useState({ waiting, slow: false });
  if (state.waiting !== waiting) setState({ waiting, slow: false });
  useEffect(() => {
    if (!waiting) return undefined;
    const t = setTimeout(() => setState({ waiting: true, slow: true }), WAIT_FAST_FOR_MS);
    return () => clearTimeout(t);
  }, [waiting]);
  if (!waiting) return null;
  return state.waiting && state.slow ? WAIT_SLOW_MS : WAIT_FAST_MS;
}

/** ``value``, once it has stopped changing for ``ms``. */
export function useDebounced<T>(value: T, ms = 400): T {
  const [settled, setSettled] = useState(value);
  useEffect(() => {
    const t = setTimeout(() => setSettled(value), ms);
    return () => clearTimeout(t);
  }, [value, ms]);
  return settled;
}

/** True once the load named ``key`` has taken longer than ``ms``; null names no load. */
export function useSlow(key: string | null, ms = 1000) {
  const [late, setLate] = useState<string | null>(null);
  useEffect(() => {
    if (key === null) return undefined;
    const t = setTimeout(() => setLate(key), ms);
    return () => clearTimeout(t);
  }, [key, ms]);
  return key !== null && late === key;
}

/** The sessions behind ``ids`` that the user can still read, and the ones they can't. */
export function useSessions(api: Api, ids: readonly string[]) {
  const got = useLoad(
    () => (ids.length ? api.lookup([...ids]) : Promise.resolve([] as Session[])),
    [ids.join(',')],
  );
  const map = useMemo(() => new Map((got.data || []).map((s) => [s.id, s])), [got.data]);
  const missing = useMemo(
    () => (got.data ? ids.filter((id) => !map.has(id)) : []),
    [got.data, ids, map],
  );
  return { map, missing, loading: got.loading, error: got.error };
}

/** A project's session count from XNAT's counts, Inactive projects adding up its parts. */
export const projectTotal = (
  p: Pick<Project, 'id' | 'parts'>,
  counts: Record<string, ModalityCounts> | null | undefined,
): number | null => countsOf(p, counts)?.total ?? null;

/** A page number that goes back to the first page whenever ``key`` changes. */
export function usePage(key: string): [number, (page: number) => void] {
  const [paged, setPaged] = useState({ key, page: 1 });
  return [paged.key === key ? paged.page : 1, (page) => setPaged({ key, page })];
}

/** A column heading that sorts by its column: ``first`` on the first click, then the other way. */
export function SortTh<C extends string>({
  col,
  sort,
  setSort,
  first = 'asc',
  cls,
  children,
}: {
  col: C;
  sort: [C, Dir];
  setSort: (sort: [C, Dir]) => void;
  first?: Dir;
  cls?: string;
  children: ReactNode;
}) {
  const on = sort[0] === col;
  return (
    <th className={cls} aria-sort={on ? (sort[1] === 'asc' ? 'ascending' : 'descending') : 'none'}>
      <button onClick={() => setSort([col, on ? (sort[1] === 'asc' ? 'desc' : 'asc') : first])}>
        {children}
        {on && <span style={{ fontSize: '10px' }}>{sort[1] === 'asc' ? '▲' : '▼'}</span>}
      </button>
    </th>
  );
}

/** Numbered pages: where the rows shown sit in the total, and the way to the others. */
export function Pager({
  page,
  size,
  total,
  onPage,
  label = 'session',
}: {
  page: number;
  size: number;
  total: number;
  onPage: (page: number) => void;
  label?: string;
}) {
  const ref = useRef<HTMLElement>(null);
  const go = (n: number) => {
    onPage(n);
    const box = ref.current?.closest('.page, .pane');
    if (box) box.scrollTop = 0;
  };
  const pages = Math.max(1, Math.ceil(total / size));
  const nums = [...new Set([1, page - 1, page, page + 1, pages])]
    .filter((n) => n >= 1 && n <= pages)
    .sort((a, b) => a - b);
  const first = total ? (page - 1) * size + 1 : 0;
  return (
    <nav className="pager" aria-label="Pages" ref={ref}>
      <span className="muted num pager-n">
        {total > size ? `${fmt.num(first)}–${fmt.num(Math.min(total, page * size))} of ` : ''}
        {fmt.plural(total, label)}
      </span>
      {pages > 1 && (
        <span className="pager-b">
          <button
            className="btn sm ghost icon"
            aria-label="Previous page"
            disabled={page <= 1}
            onClick={() => go(page - 1)}
          >
            <Icon name="left" />
          </button>
          {nums.map((n, i) => (
            <span key={n} className="pager-x">
              {i > 0 && n - nums[i - 1] > 1 && <span className="muted">…</span>}
              <button
                className={`btn sm ghost num${n === page ? ' on' : ''}`}
                aria-label={`Page ${n}`}
                aria-current={n === page ? 'page' : undefined}
                onClick={() => go(n)}
              >
                {fmt.num(n)}
              </button>
            </span>
          ))}
          <button
            className="btn sm ghost icon"
            aria-label="Next page"
            disabled={page >= pages}
            onClick={() => go(page + 1)}
          >
            <Icon name="right" />
          </button>
        </span>
      )}
    </nav>
  );
}

/** Grey bars in the shape of what is loading. */
export const Skeleton = ({ rows = 5, label }: { rows?: number; label?: string }) => (
  <div className="skel-rows" role="status" aria-label={label || 'Loading'}>
    {Array.from({ length: rows }, (_, i) => (
      <span key={i} className="skel" style={{ width: `${92 - ((i * 17) % 30)}%` }} />
    ))}
  </div>
);

export const Loading = ({ what }: { what: string }) => (
  <div className="empty">
    <span className="muted">
      {'Loading '}
      {what}…
    </span>
  </div>
);

export type NoticeKind = 'error' | 'warning' | 'info' | 'success';
const NOTICE: Record<NoticeKind, [Tone, string]> = {
  error: ['rose', 'alert'],
  warning: ['amber', 'alert'],
  info: ['indigo', 'info'],
  success: ['emerald', 'check'],
};

export function Notice({
  kind = 'info',
  title,
  icon,
  compact,
  action,
  className,
  children,
}: {
  kind?: NoticeKind;
  title?: ReactNode;
  icon?: string;
  compact?: boolean;
  action?: ReactNode;
  className?: string;
  children?: ReactNode;
}) {
  const [tone, glyph] = NOTICE[kind];
  return (
    <div
      className={['notice', compact && 'compact', className].filter(Boolean).join(' ')}
      role={kind === 'error' ? 'alert' : 'note'}
    >
      <Tile tone={tone} icon={icon || glyph} size={compact ? 24 : 32} />
      <div className="notice-text">
        {title && <b>{title}</b>}
        {children != null && children !== false && <span>{children}</span>}
      </div>
      {action}
    </div>
  );
}

export const Failed = ({ error, compact }: { error: unknown; compact?: boolean }) => (
  <Notice kind="error" compact={compact}>
    {(error instanceof Error && error.message) || 'Something went wrong.'}
  </Notice>
);

export const NotSearched = ({ types }: { types?: string[] }) =>
  types?.length ? (
    <Notice kind="warning" compact>
      {`Not searched: ${typesInWords(types)}`}
    </Notice>
  ) : null;

/** What stopped the page, and a way to start it again. */
export const Broken = ({ error }: { error: unknown }) => (
  <div className="page">
    <div className="wrap">
      <Failed error={error} />
      <button className="btn" style={{ alignSelf: 'flex-start' }} onClick={() => location.reload()}>
        Reload
      </button>
    </div>
  </div>
);

/** Shows what broke the page inside it, with Reload, instead of leaving it blank. */
export class ErrorBoundary extends Component<
  { children: ReactNode },
  { broken: boolean; error: unknown }
> {
  state = { broken: false, error: null as unknown };
  static getDerivedStateFromError(error: unknown) {
    return { broken: true, error };
  }
  render() {
    return this.state.broken ? <Broken error={this.state.error} /> : this.props.children;
  }
}

/** Says plainly that something the page was asked for can't be shown to this user. */
export function Gone({ what, id, error }: { what: string; id: string; error?: Error | null }) {
  if (error) return <Failed error={error} />;
  return (
    <Notice kind="info" icon="lock">
      <span>
        {`This ${what} (`}
        <span className="mono">{id}</span>
        {') is no longer visible to you.'}
      </span>
    </Notice>
  );
}
