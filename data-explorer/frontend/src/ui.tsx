/* Shared pieces, drawn like the launchpad: tone tiles, pills, the rail, drawers and dialogs. */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import type {
  DependencyList,
  KeyboardEvent as ReactKeyboardEvent,
  MouseEvent as ReactMouseEvent,
  ReactNode,
  RefObject,
} from 'react';
import { MOD_TONE, ROLE, fmt } from './format';
import { isInactive } from './inactive';
import type { Go } from './route';
import { isRoutine } from './scans';
import { drawSlice } from './slices';
import type { Api, Me, ModalityCounts, Project, ProjectRole, Scan, Session, Tone } from './types';

const P: Record<string, string> = {
  chat: 'M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z',
  analytics: 'M3 3v18h18M8 16v-5M13 16V8M18 16v-8',
  notebooks: 'M8 9l-4 3 4 3M16 9l4 3-4 3M14 5l-4 14',
  apps: 'M4 4h6v6H4zM14 4h6v6h-6zM4 14h6v6H4zM14 14h6v6h-6z',
  admin:
    'M12 15a3 3 0 1 0 0-6 3 3 0 0 0 0 6zM4 12h2M18 12h2M12 4v2M12 18v2M6.3 6.3l1.4 1.4M16.3 16.3l1.4 1.4M6.3 17.7l1.4-1.4M16.3 7.7l1.4-1.4',
  users:
    'M9 4a4 4 0 1 0 0 8 4 4 0 0 0 0-8zM2 21a7 7 0 0 1 14 0M16 4a4 4 0 0 1 0 8M22 21a7 7 0 0 0-5-6.7',
  xnat: 'M3 12a9 9 0 1 0 18 0 9 9 0 0 0-18 0zM12 3v18M3 12h18',
  imaging:
    'M3 5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2zM8 8a4 6 0 0 0 8 0M7 13c1 4 9 4 10 0M12 7v10',
  orchestrator: 'M3 3h6v6H3zM15 15h6v6h-6zM6 9v3a3 3 0 0 0 3 3h6',
  monitor: 'M3 12h4l3 8 4-16 3 8h4',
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
  sun: 'M12 8a4 4 0 1 0 0 8 4 4 0 0 0 0-8zM12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4',
  moon: 'M21 13A9 9 0 1 1 11 3a7 7 0 0 0 10 10z',
  out: 'M15 4h4v16h-4M10 8l-4 4 4 4M6 12h11',
  alert: 'M12 3l10 18H2zM12 10v5M12 18v.5',
  plus: 'M12 5v14M5 12h14',
  grid: 'M4 4h7v7H4zM13 4h7v7h-7zM4 13h7v7H4zM13 13h7v7h-7z',
  shield: 'M12 3l8 3v6c0 5-3.5 8-8 9-4.5-1-8-4-8-9V6z',
  clock: 'M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18zM12 7v5l3 3',
  list: 'M9 6h11M9 12h11M9 18h11M4.5 6h.01M4.5 12h.01M4.5 18h.01',
  more: 'M6 12a1 1 0 1 0-2 0 1 1 0 1 0 2 0zM13 12a1 1 0 1 0-2 0 1 1 0 1 0 2 0zM20 12a1 1 0 1 0-2 0 1 1 0 1 0 2 0z',
  desktop: 'M3 4h18v12H3zM8 20h8M12 16v4',
};
export function Icon({ name, size }: { name: string; size?: number }) {
  return (
    <svg
      className="i"
      width={size || 16}
      height={size || 16}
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
    <Icon name={icon} size={size ? Math.round(size * 0.48) : 20} />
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
// A scan image: XNAT's own thumbnail when live, a synthetic slice in sample mode.
export function Thumb({
  api,
  sessionId,
  scan,
  size,
  t,
}: {
  api: Api;
  sessionId: string;
  scan: Scan;
  size?: number;
  t?: number | null;
}) {
  const ref = useRef<HTMLCanvasElement>(null);
  const [failed, setFailed] = useState(false);
  const src = api.thumb(sessionId, scan);
  useEffect(() => {
    if (!src && ref.current)
      drawSlice(ref.current, scan, t == null ? 0.5 : t, { size: size || 160 });
  }, [src, scan, t, size]);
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
  if (src)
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
  return <canvas ref={ref} aria-hidden="true" />;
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
      {scan && <Thumb api={api} sessionId={sessionId} scan={scan} size={120} />}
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
            <Icon name="x" size={18} />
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
            <Icon name="x" size={18} />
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

// The launchpad's rail, drawn only when this page is not already inside the launchpad.
const RAIL_TOP: [string, string, Tone][] = [
  ['Chat', 'chat', 'emerald'],
  ['Analytics', 'analytics', 'amber'],
  ['Notebooks', 'notebooks', 'indigo'],
];
const MENUS: Record<string, [string, string, string, Tone, boolean?][]> = {
  Apps: [
    ['Data Explorer', 'Find, review and work through imaging studies', 'imaging', 'cyan', true],
    ['Legacy XNAT', 'Review imaging studies in XNAT', 'xnat', 'slate'],
  ],
  'Admin Tools': [
    ['Users', 'Approve and manage users', 'users', 'indigo'],
    ['Orchestrator', 'Ingest workflows', 'orchestrator', 'cyan'],
    ['Monitor', 'Dashboards and logs', 'monitor', 'orange'],
  ],
};
export function Rail({
  me,
  onTheme,
  dark,
  toast,
  goHome,
}: {
  me: Me;
  onTheme: () => void;
  dark: boolean;
  toast: (text: string) => void;
  goHome: () => void;
}) {
  const [menu, setMenu] = useState<string | null>(null);
  const [top, setTop] = useState<number | null>(0);
  useEffect(() => {
    if (!menu) return;
    const f = (ev: MouseEvent) => {
      if (!(ev.target as Element).closest('.menu, .rail')) setMenu(null);
    };
    document.addEventListener('mousedown', f);
    return () => document.removeEventListener('mousedown', f);
  }, [menu]);
  const open = (name: string) => (ev: ReactMouseEvent) => {
    const r = ev.currentTarget.getBoundingClientRect();
    setTop(name === 'account' ? null : Math.min(r.top, window.innerHeight - 280));
    setMenu(menu === name ? null : name);
  };
  return (
    <nav className="rail" aria-label="XNAT">
      <button className="rail-brand" onClick={goHome} aria-label="XNAT home">
        <svg width="36" height="36" viewBox="0 0 120 120" aria-hidden="true">
          <rect
            x="1.5"
            y="1.5"
            width="117"
            height="117"
            rx="25"
            fill="var(--logo-bg)"
            stroke="var(--logo-ring)"
            strokeWidth="3"
          />
          <g transform="translate(14 12) scale(0.78)">
            <path
              fill="var(--leaf1)"
              d="M10 106C19 104 24 95 24 82V73C24 64 32 58 45 57V89C45 101 35 106 10 106Z"
            />
            <path
              fill="var(--leaf2)"
              d="M35 106C45 104 50 93 50 77V55C50 44 59 37 74 35V85C74 99 62 106 35 106Z"
            />
            <path
              fill="var(--leaf3)"
              d="M62 106C73 104 78 91 78 71V35C78 22 88 13 105 11V80C105 97 92 106 62 106Z"
            />
          </g>
        </svg>
        <span>{(me && me.site) || 'scout'}</span>
      </button>
      <div className="rail-sep" />
      {RAIL_TOP.map(([n, i, t]) => (
        <button
          key={n}
          className="rail-item"
          onClick={() => toast(`${n} opens here in the launchpad.`)}
        >
          <span className={`rail-ico toned t-${t}`}>
            <Icon name={i} size={20} />
          </span>
          <span className="rail-lbl">{n}</span>
        </button>
      ))}
      <div className="rail-sep" />
      {Object.keys(MENUS).map((n) => (
        <button
          key={n}
          className={`rail-item${n === 'Apps' || menu === n ? ' on' : ''}`}
          aria-expanded={menu === n}
          onClick={open(n)}
        >
          <span className="rail-ico">
            <Icon name={n === 'Apps' ? 'apps' : 'admin'} size={20} />
          </span>
          <span className="rail-lbl">{n}</span>
        </button>
      ))}
      <div style={{ flex: 1 }} />
      <button
        className={`rail-item${menu === 'account' ? ' on' : ''}`}
        onClick={open('account')}
        aria-label="Account"
      >
        <Avatar name={(me && me.name) || 'You'} />
        <span className="rail-lbl">{((me && me.name) || 'You').split(' ')[0]}</span>
      </button>
      {menu && menu !== 'account' && (
        <div className="menu" role="menu" style={{ top: top + 'px' }}>
          <div className="menu-h">{menu}</div>
          {MENUS[menu]
            .filter(([n]) => n !== 'Legacy XNAT' || me.legacyXnat)
            .map(([n, d, i, t, cur]) => (
              <button
                key={n}
                role="menuitem"
                className={`menu-item${cur ? ' on' : ''}`}
                onClick={() => {
                  setMenu(null);
                  if (!cur) toast(`${n} opens here in the launchpad.`);
                }}
              >
                <span className={`tile t-${t}`}>
                  <Icon name={i} />
                </span>
                <span className="row-main">
                  <span style={{ fontWeight: 500 }}>{n}</span>
                  <small>{d}</small>
                </span>
              </button>
            ))}
        </div>
      )}
      {menu === 'account' && (
        <div className="menu" role="menu" style={{ bottom: '12px' }}>
          <div
            style={{
              padding: '4px 10px 8px',
              borderBottom: '1px solid var(--line)',
              marginBottom: '4px',
            }}
          >
            <div style={{ fontWeight: 600 }}>{me && me.name}</div>
            <div className="muted" style={{ fontSize: '12px' }}>
              {me && me.username}
            </div>
          </div>
          <button
            role="menuitem"
            className="menu-item"
            onClick={() => {
              onTheme();
              setMenu(null);
            }}
          >
            <Icon name={dark ? 'sun' : 'moon'} />
            {dark ? 'Light mode' : 'Dark mode'}
          </button>
          <button
            role="menuitem"
            className="menu-item"
            onClick={() => {
              setMenu(null);
              toast('Sign out ends your XNAT session.');
            }}
          >
            <Icon name="out" />
            Sign out
          </button>
        </div>
      )}
    </nav>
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
        <ActionMenu
          items={items}
          head={head}
          width={width}
          rect={rect}
          anchor={btn}
          onClose={close}
        />
      )}
    </>
  );
}

function ActionMenu({
  items,
  head,
  width = 220,
  rect,
  anchor,
  onClose,
}: {
  items: MenuAction[];
  head?: ReactNode;
  width?: number;
  rect: DOMRect;
  anchor: RefObject<HTMLButtonElement | null>;
  onClose: () => void;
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
  return createPortal(
    <div
      className="menu act-menu"
      role="menu"
      style={{
        left: Math.max(8, Math.min(rect.right - width, window.innerWidth - width - 8)) + 'px',
        top: rect.bottom + 6 + 'px',
        width: width + 'px',
        maxHeight: Math.max(160, window.innerHeight - rect.bottom - 16) + 'px',
        overflowY: 'auto',
      }}
    >
      {head && <div className="menu-note">{head}</div>}
      {items.map((it, i) => (
        <button
          key={`${i}:${it.label}`}
          type="button"
          role="menuitem"
          className="menu-item"
          autoFocus={i === 0}
          onClick={() => {
            onClose();
            it.onSelect();
          }}
        >
          {it.icon && <Icon name={it.icon} />}
          {it.label}
          {it.badge && <span style={{ marginLeft: 'auto' }}>{it.badge}</span>}
        </button>
      ))}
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
  const [state, setState] = useState<{ key: string; data: T | null; error: Error | null } | null>(
    null,
  );
  useEffect(() => {
    let live = true;
    fnRef.current().then(
      (data) => live && setState({ key, data, error: null }),
      (error: Error) =>
        live &&
        setState((s) =>
          refresh && s && s.key === key && s.data !== null ? s : { key, data: null, error },
        ),
    );
    return () => {
      live = false;
    };
  }, [key, refresh]);
  if (state?.key === key) return { data: state.data, error: state.error, loading: false };
  if (keep && state && state.data !== null) return { data: state.data, error: null, loading: true };
  return { data: null, error: null, loading: true };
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
export function projectTotal(
  p: Pick<Project, 'id' | 'parts'>,
  counts: Record<string, ModalityCounts> | null | undefined,
): number | null {
  if (!counts) return null;
  if (p.parts) return p.parts.reduce((a, x) => a + (counts[x.id]?.total || 0), 0);
  return counts[p.id]?.total ?? null;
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

export const Failed = ({ error }: { error: unknown }) => (
  <div className="note t-rose" role="alert">
    <Icon name="alert" />
    {(error instanceof Error && error.message) || 'Something went wrong.'}
  </div>
);
