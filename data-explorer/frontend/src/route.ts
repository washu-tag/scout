import { toFilter } from './filters';
import type { Filter } from './types';

export type View =
  | 'home'
  | 'project'
  | 'incoming'
  | 'find'
  | 'worklist'
  | 'downloads'
  | 'download'
  | 'runs';
export type ProjectTab = 'sessions' | 'people' | 'incoming' | 'processing';

export interface Route {
  view: View;
  project?: string;
  tab?: ProjectTab;
  subject?: string;
  session?: string;
  scan?: string;
  ask?: string;
  filter?: Filter;
  worklist?: string;
  download?: string;
  /** On the runs page: one command's runs, launched since a time in ms, or one launch. */
  command?: number;
  since?: number;
  launch?: string;
}

/** Where a link or menu item goes: a partial route that ``normalize`` completes. */
export type Go = Partial<Route>;

const enc = encodeURIComponent;

function findQuery(r: Go) {
  const q = new URLSearchParams();
  if (r.ask) q.set('ask', r.ask);
  if (r.filter) {
    const f = Object.fromEntries(
      Object.entries(r.filter).filter(([, v]) =>
        Array.isArray(v) ? v.length : v != null && v !== '',
      ),
    );
    if (Object.keys(f).length) q.set('f', JSON.stringify(f));
  }
  const s = q.toString();
  return s ? '?' + s : '';
}

export function toPath(r: Route): string {
  if (r.view === 'incoming') return '/incoming';
  if (r.view === 'download') return `/downloads/${enc(r.download!)}`;
  if (r.view === 'downloads') return '/downloads';
  if (r.view === 'runs') {
    const q = new URLSearchParams();
    if (r.command) q.set('command', String(r.command));
    if (r.since) q.set('since', String(r.since));
    if (r.launch) q.set('launch', r.launch);
    const s = q.toString();
    return '/runs' + (s ? '?' + s : '');
  }
  if (r.view === 'find') return '/find' + findQuery(r);
  if (r.view === 'worklist')
    return `/w/${enc(r.worklist!)}${r.session ? '/e/' + enc(r.session) : ''}${r.scan ? '/scan/' + enc(r.scan) : ''}`;
  if (!r.project) return '/';
  return `/p/${enc(r.project)}${r.tab ? '/' + r.tab : ''}${r.subject ? '/s/' + enc(r.subject) : ''}${r.session ? '/e/' + enc(r.session) : ''}${r.scan ? '/scan/' + enc(r.scan) : ''}`;
}

/** The route an address names; home for one it can't read. */
export function fromPath(path: string, search = ''): Route {
  try {
    return readPath(path, search);
  } catch (e) {
    if (e instanceof URIError) return { view: 'home' };
    throw e;
  }
}

function readPath(path: string, search: string): Route {
  if (path === '/incoming') return { view: 'incoming' };
  if (path === '/downloads' || path === '/downloads/') return { view: 'downloads' };
  if (path === '/runs' || path === '/runs/') {
    const q = new URLSearchParams(search);
    const n = (k: string) => (/^[0-9]{1,15}$/.test(q.get(k) || '') ? Number(q.get(k)) : undefined);
    const launch = q.get('launch') || '';
    return {
      view: 'runs',
      command: n('command'),
      since: n('since'),
      launch: /^[A-Za-z0-9_.:-]{1,200}$/.test(launch) ? launch : undefined,
    };
  }
  const dl = path.match(/^\/downloads\/([^/]+)\/?$/);
  if (dl) return { view: 'download', download: decodeURIComponent(dl[1]) };
  if (path === '/find') {
    const q = new URLSearchParams(search);
    let filter: unknown;
    try {
      filter = q.get('f') ? JSON.parse(q.get('f')!) : undefined;
    } catch {
      filter = undefined;
    }
    return {
      view: 'find',
      ask: q.get('ask') || undefined,
      filter: filter && typeof filter === 'object' ? toFilter(filter) : undefined,
    };
  }
  const d = (x: string | undefined) => (x ? decodeURIComponent(x) : undefined);
  const w = path.match(/^\/w\/([^/]+)(?:\/e\/([^/]+))?(?:\/scan\/([^/]+))?\/?$/);
  if (w) return { view: 'worklist', worklist: d(w[1]), session: d(w[2]), scan: d(w[3]) };
  const m = path.match(
    /^\/p\/([^/]+)(?:\/(sessions|people|incoming|processing))?(?:\/s\/([^/]+))?(?:\/e\/([^/]+))?(?:\/scan\/([^/]+))?\/?$/,
  );
  if (!m) return { view: 'home' };
  return {
    view: 'project',
    project: d(m[1]),
    tab: m[2] as ProjectTab | undefined,
    subject: d(m[3]),
    session: d(m[4]),
    scan: d(m[5]),
  };
}

export const normalize = (r: Go): Route =>
  r.project
    ? { view: 'project', ...r }
    : r.view === 'incoming'
      ? { view: 'incoming' }
      : r.view === 'download'
        ? { view: 'download', download: r.download }
        : r.view === 'downloads'
          ? { view: 'downloads' }
          : r.view === 'runs'
            ? { view: 'runs', command: r.command, since: r.since, launch: r.launch }
            : r.view === 'find'
              ? { view: 'find', ask: r.ask, filter: r.filter }
              : r.view === 'worklist'
                ? { view: 'worklist', worklist: r.worklist, session: r.session, scan: r.scan }
                : { view: 'home' };
