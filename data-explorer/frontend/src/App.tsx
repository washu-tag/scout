/* The app: routing, the breadcrumb bar, shared state and the launchpad handshake. */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { Ctx } from './ctx';
import { DownloadManager, DownloadsButton, DownloadsPage } from './downloads';
import { ProjectPage, ViewerModal } from './explorer';
import { EMPTY_FILTER } from './filters';
import { Find } from './find';
import { fmt } from './format';
import { INACTIVE, foldInactive } from './inactive';
import { fromPath, normalize, toPath, type Go, type Route } from './route';
import type { Api, Index, Me, Project, Session } from './types';
import {
  Failed,
  Icon,
  Loading,
  Palette,
  Pill,
  Rail,
  Switcher,
  Toast,
  useLoad,
  type PaletteItem,
  type SwitchItem,
} from './ui';
import { DownloadModal, Home, Incoming, Tray } from './views';
import { WorklistPage, WorklistsButton, useWorklists } from './worklists';

interface Crumb {
  key: string;
  label: string;
  current?: string;
  go?: Go;
  items?: () => SwitchItem[];
}

const TITLES: Partial<Record<Route['view'], string>> = {
  incoming: 'Incoming · Data Explorer',
  find: 'Find sessions · Data Explorer',
  download: 'Download · Data Explorer',
  downloads: 'Downloads · Data Explorer',
};

function fromUrl(me: Me): Route {
  const r = fromPath(location.pathname, location.search);
  return me.showDownloads || (r.view !== 'download' && r.view !== 'downloads')
    ? r
    : { view: 'home' };
}

export default function App({ api, me }: { api: Api; me: Me }) {
  const live = api.mode === 'live';
  const [route, setRoute] = useState<Route & { k: number }>(() => ({
    ...(live ? fromUrl(me) : { view: 'home' }),
    k: 0,
  }));
  const [projects, setProjects] = useState<Project[] | null>(null);
  const [full, setFull] = useState<Index | null>(null);
  const [indexError, setIndexError] = useState<unknown>(null);
  const [error, setError] = useState<unknown>(null);
  const [sel, setSel] = useState<Set<string>>(() => new Set());
  const [quality, setQualityMap] = useState<Record<string, string>>({});
  const [done, setDone] = useState<Set<string>>(() => new Set());
  const [toast, setToastText] = useState('');
  const [palette, setPalette] = useState(false);
  const [download, setDownload] = useState<{ ids: string[]; scanType?: string } | null>(null);
  const [viewer, setViewer] = useState<{ session: Session; after?: () => void } | null>(null);
  const [dark, setDark] = useState(() => matchMedia('(prefers-color-scheme: dark)').matches);
  const [crumb, setCrumb] = useState<{ key: string; rect: DOMRect } | null>(null);
  const [barSlot, setBarSlot] = useState<HTMLElement | null>(null);
  const timer = useRef(0);
  const worklists = useWorklists(api);
  // A download page stays mounted once opened, so moving around the app never stops its transfer.
  const [kept, setKept] = useState<string[]>([]);
  if (route.view === 'download' && route.download && !kept.includes(route.download))
    setKept([...kept, route.download]);

  useEffect(() => {
    api.projects().then((ps) => setProjects(foldInactive(ps, []).projects), setError);
  }, [api]);
  useEffect(() => {
    api.index().then((i) => {
      setFull(i);
      setIndexError(null);
    }, setIndexError);
  }, [api, route]);
  const index = useMemo<Index | null>(
    () => full || (projects && { projects, sessions: null }),
    [full, projects],
  );
  useEffect(() => {
    if (!live) return;
    const f = () => setRoute({ ...fromUrl(me), k: Date.now() });
    window.addEventListener('popstate', f);
    return () => window.removeEventListener('popstate', f);
  }, [live, me]);
  useEffect(() => {
    const wl = route.view === 'worklist' && worklists.get(route.worklist);
    document.title =
      route.view === 'project'
        ? `${route.project === INACTIVE ? 'Inactive projects' : route.project} · Data Explorer`
        : TITLES[route.view] || (wl ? `${wl.name} · Data Explorer` : 'Data Explorer');
    if (live && window.parent !== window && me.launchpadUrl)
      window.parent.postMessage({ type: 'scout:location', href: location.href }, me.launchpadUrl);
    // Only a new route is announced, not every worklist reload.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [route]);
  useEffect(() => {
    const f = (ev: KeyboardEvent) => {
      const typing = /INPUT|TEXTAREA|SELECT/.test((ev.target as Element).tagName);
      if ((ev.key === 'k' && (ev.metaKey || ev.ctrlKey)) || (ev.key === '/' && !typing)) {
        ev.preventDefault();
        setPalette(true);
      }
    };
    window.addEventListener('keydown', f);
    return () => window.removeEventListener('keydown', f);
  }, []);

  // replace: the same page with new state (find filters), so history and focus stay put.
  const nav = useCallback(
    (r: Go, replace?: boolean) => {
      const next = normalize(r);
      setCrumb(null);
      setRoute((prev) => ({ ...next, k: replace ? prev.k : Date.now() }));
      if (live) {
        const p = toPath(next);
        if (p !== location.pathname + location.search)
          history[replace ? 'replaceState' : 'pushState'](null, '', p);
      }
      const d = document.querySelector('.detail');
      if (d && next.session && !replace) d.scrollTop = 0;
    },
    [live],
  );
  const showToast = useCallback((t: string) => {
    setToastText(t);
    clearTimeout(timer.current);
    timer.current = window.setTimeout(() => setToastText(''), 3200);
  }, []);
  const toggleSel = useCallback(
    (ids: string[], on?: boolean) =>
      setSel((prev) => {
        const n = new Set(prev);
        const add = on !== undefined ? on : !ids.every((id) => n.has(id));
        ids.forEach((id) => (add ? n.add(id) : n.delete(id)));
        return n;
      }),
    [],
  );
  const byId = useMemo(() => new Map((index?.sessions || []).map((s) => [s.id, s])), [index]);
  // A route to something the index doesn't hold, such as a session just uploaded through XNAT,
  // asks the server once for a rebuilt index.
  const refreshed = useRef(new Set<string>());
  useEffect(() => {
    if (!full?.sessions) return;
    const missing =
      (route.project && !full.projects.some((p) => p.id === route.project)) ||
      (route.session && !byId.has(route.session)) ||
      (route.subject &&
        !full.sessions.some((s) => s.project === route.project && s.subjectId === route.subject));
    const key = [route.project, route.subject, route.session].join('/');
    if (!missing || refreshed.current.has(key)) return;
    refreshed.current.add(key);
    api.index(true).then(setFull, () => {});
  }, [api, full, byId, route.project, route.subject, route.session]);
  const theme = () => {
    const d = !dark;
    setDark(d);
    document.documentElement.setAttribute('data-theme', d ? 'dark' : 'light');
  };

  const ctx: Ctx = {
    api,
    me,
    index,
    indexError,
    route,
    nav,
    byId,
    sel,
    toggleSel,
    toast: showToast,
    quality,
    done,
    worklists,
    href: (r) => toPath(normalize(r)),
    setQuality: (sid, scanId, v, quiet) => {
      const key = sid + '/' + scanId;
      const before = quality[key];
      setQualityMap((q) => ({ ...q, [key]: v }));
      if (!live) {
        if (!quiet) showToast(`Marked scan ${scanId} ${v}.`);
        return;
      }
      api.setScanQuality(sid, scanId, v).then(
        () => quiet || showToast(`Scan ${scanId} marked ${v} in XNAT.`),
        (e: unknown) => {
          setQualityMap((q) => {
            const next = { ...q };
            if (before === undefined) delete next[key];
            else next[key] = before;
            return next;
          });
          showToast(`Not saved: ${e instanceof Error ? e.message : 'XNAT refused the change.'}`);
        },
      );
    },
    markDone: (k) => setDone((d) => new Set(d).add(k)),
    openPalette: () => setPalette(true),
    openDownload: (ids, scanType) => setDownload({ ids, scanType }),
    openViewer: (session, after) => setViewer({ session, after }),
  };

  const project =
    index && route.project ? index.projects.find((p) => p.id === route.project) : null;
  const worklist = route.view === 'worklist' ? worklists.get(route.worklist) : null;
  const session = route.session ? byId.get(route.session) : null;
  const subjectLabel = session
    ? session.subjectLabel
    : route.subject && index?.sessions
      ? index.sessions.find((s) => s.project === route.project && s.subjectId === route.subject)
          ?.subjectLabel
      : null;
  const scans = useLoad(
    () => (route.session ? api.scans(route.session) : Promise.resolve(null)),
    [route.session],
  );
  const scan = scans.data && route.scan ? scans.data.find((s) => s.id === route.scan) : null;
  const scanItems = () =>
    (scans.data || []).map((s) => ({
      key: s.id,
      title: `${s.id} · ${s.desc}`,
      sub: s.frames ? fmt.plural(s.frames, 'image') : '',
      go: { ...route, scan: s.id },
    }));

  const crumbs: Crumb[] = [];
  if (route.view === 'incoming') crumbs.push({ key: 'incoming', label: 'Incoming' });
  if (route.view === 'find') crumbs.push({ key: 'find', label: 'Find sessions' });
  if (route.view === 'download') crumbs.push({ key: 'download', label: 'Download' });
  if (route.view === 'downloads') crumbs.push({ key: 'downloads', label: 'Downloads' });
  if (worklist)
    crumbs.push({
      key: 'worklist',
      label: worklist.name,
      current: worklist.id,
      go: { view: 'worklist', worklist: worklist.id },
      items: () =>
        worklists.all.map((w) => ({
          key: w.id,
          title: w.name,
          sub: fmt.plural(w.counts.total, 'session'),
          go: { view: 'worklist', worklist: w.id },
        })),
    });
  if (worklist && session)
    crumbs.push({
      key: 'wl-session',
      label: session.label,
      current: session.id,
      go: { view: 'worklist', worklist: worklist.id, session: session.id },
    });
  if (worklist && session && route.scan)
    crumbs.push({
      key: 'scan',
      label: scan ? `${scan.id} · ${scan.desc}` : route.scan,
      current: route.scan,
      go: { ...route },
      items: scanItems,
    });
  if (project && index)
    crumbs.push({
      key: 'project',
      label: project.name,
      items: () =>
        index.projects
          .filter((p) => p.role !== 'none')
          .map((p) => ({
            key: p.id,
            title: p.name,
            sub: `${p.id} · ${fmt.plural(p.sessions, 'session')}`,
            go: { project: p.id },
          })),
      current: project.id,
      go: { project: project.id, tab: route.tab },
    });
  if (project && index && route.subject)
    crumbs.push({
      key: 'subject',
      label: subjectLabel || route.subject,
      current: route.subject,
      go: { project: project.id, subject: route.subject },
      items: () => {
        const seen = new Map<string, SwitchItem>();
        for (const s of index.sessions || [])
          if (s.project === project.id && !seen.has(s.subjectId))
            seen.set(s.subjectId, {
              key: s.subjectId,
              title: s.subjectLabel,
              go: { project: project.id, subject: s.subjectId },
            });
        return [...seen.values()].sort((a, b) =>
          a.title.localeCompare(b.title, undefined, { numeric: true }),
        );
      },
    });
  if (project && index && session)
    crumbs.push({
      key: 'session',
      label: session.label,
      current: session.id,
      go: { project: project.id, subject: route.subject, session: session.id },
      items: () =>
        (index.sessions || [])
          .filter((s) => s.project === project.id && s.subjectId === session.subjectId)
          .sort((a, b) => (b.date || '').localeCompare(a.date || ''))
          .map((s) => ({
            key: s.id,
            title: s.label,
            sub: `${fmt.date(s.date)} · ${s.modality}`,
            go: { project: project.id, subject: route.subject, session: s.id },
          })),
    });
  if (project && session && route.scan)
    crumbs.push({
      key: 'scan',
      label: scan ? `${scan.id} · ${scan.desc}` : route.scan,
      current: route.scan,
      go: { ...route },
      items: scanItems,
    });

  const actions: PaletteItem[] = [
    {
      key: 'a-find',
      icon: 'filter',
      tone: 'violet',
      title: 'Find sessions',
      sub: 'Search every project by filters or a description',
      go: { view: 'find' },
    },
    {
      key: 'a-home',
      icon: 'folder',
      tone: 'indigo',
      title: 'All projects',
      sub: 'Data Explorer home',
      go: {},
    },
    {
      key: 'a-in',
      icon: 'inbox',
      tone: 'amber',
      title: 'Incoming',
      sub: 'Sessions waiting to be archived',
      go: { view: 'incoming' },
    },
    ...worklists.all.map(
      (w): PaletteItem => ({
        key: 'w' + w.id,
        icon: 'report',
        tone: 'violet',
        title: w.name,
        sub: `Worklist · ${fmt.plural(w.counts.total, 'session')}`,
        go: { view: 'worklist', worklist: w.id },
      }),
    ),
  ];
  const waiting = (
    <div className="page">
      <div className="wrap">
        {indexError ? <Failed error={indexError} /> : <Loading what="sessions" />}
      </div>
    </div>
  );
  let body;
  if (error)
    body = (
      <div className="page">
        <div className="wrap">
          <Failed error={error} />
          <button
            className="btn"
            style={{ alignSelf: 'flex-start' }}
            onClick={() => location.reload()}
          >
            Reload
          </button>
        </div>
      </div>
    );
  else if (!index)
    body = (
      <div className="page">
        <Loading what={live ? 'your projects from XNAT' : 'projects'} />
      </div>
    );
  else if (route.view === 'project') body = index.sessions ? <ProjectPage ctx={ctx} /> : waiting;
  else if (route.view === 'incoming')
    body = (
      <div className="page">
        <div className="wrap">
          <Incoming ctx={ctx} />
        </div>
      </div>
    );
  else if (
    (route.view === 'find' || route.view === 'worklist' || route.view === 'download') &&
    !index.sessions
  )
    body = waiting;
  else if (route.view === 'find')
    body = (
      <div className="page">
        <Find key={route.k} ctx={ctx} />
      </div>
    );
  else if (route.view === 'downloads')
    body = (
      <div className="page">
        <DownloadsPage ctx={ctx} />
      </div>
    );
  else if (route.view === 'download') body = null;
  else if (route.view === 'worklist') body = <WorklistPage ctx={ctx} />;
  else
    body = (
      <div className="page">
        <Home ctx={ctx} bar={barSlot} />
      </div>
    );

  // Outside the launchpad's frame a download page is the whole tab, with nothing else to reach.
  if (live && window.parent === window && route.view === 'download' && route.download)
    return (
      <div className="shell">
        <div className="app">
          <div className="topbar">
            <span className="dm-brand">
              <span className="tile t-cyan">
                <Icon name="imaging" />
              </span>
              Data Explorer
            </span>
            {me.launchpadUrl && (
              <a
                className="btn"
                href={`${me.launchpadUrl}/open/${location.host}/downloads`}
                target="_blank"
                rel="noopener"
              >
                <Icon name="external" />
                <span className="tl">All downloads</span>
              </a>
            )}
          </div>
          {error ? (
            <div className="page">
              <div className="wrap dm">
                <Failed error={error} />
              </div>
            </div>
          ) : index?.sessions ? (
            <div className="page">
              <DownloadManager ctx={ctx} id={route.download} />
            </div>
          ) : (
            waiting
          )}
        </div>
        <Toast text={toast} />
      </div>
    );

  const open = crumb && crumbs.find((x) => x.key === crumb.key);
  return (
    <div className="shell">
      {!live && (
        <Rail me={me} dark={dark} onTheme={theme} toast={showToast} goHome={() => nav({})} />
      )}
      <div className="app">
        <div className="topbar">
          <nav className="crumbs" aria-label="Breadcrumb">
            <button className={`crumb home${crumbs.length ? '' : ' cur'}`} onClick={() => nav({})}>
              <span className="tile t-cyan">
                <Icon name="imaging" />
              </span>
              <span className="lbl trunc">Data Explorer</span>
            </button>
            {crumbs.map((c, i) => (
              <span key={c.key} className="crumb-item">
                <span className="crumb-sep" aria-hidden="true">
                  /
                </span>
                <button
                  className={`crumb${i === crumbs.length - 1 ? ' cur' : ''}`}
                  aria-haspopup={c.items ? 'menu' : undefined}
                  aria-expanded={crumb?.key === c.key}
                  onClick={(ev) => {
                    if (!c.items) {
                      if (c.go && i < crumbs.length - 1) nav(c.go);
                      return;
                    }
                    if (
                      i < crumbs.length - 1 &&
                      crumb?.key !== c.key &&
                      ev.detail !== 0 &&
                      (ev.target as Element).closest('.lbl')
                    ) {
                      nav(c.go!);
                      return;
                    }
                    setCrumb(
                      crumb?.key === c.key
                        ? null
                        : { key: c.key, rect: ev.currentTarget.getBoundingClientRect() },
                    );
                  }}
                >
                  <span className="lbl trunc">{c.label}</span>
                  {c.items && (
                    <span className="chev">
                      <Icon name="down" size={12} />
                    </span>
                  )}
                </button>
              </span>
            ))}
          </nav>
          <Pill
            tone="violet"
            title="Data Explorer is still being built. Some features are missing, and some may change."
          >
            Early access
          </Pill>
          {!live && <Pill tone="amber">Sample data</Pill>}
          <button className="searchbtn" aria-label="Search" onClick={() => setPalette(true)}>
            <Icon name="search" />
            <span className="grow">Search</span>
            <kbd>⌘K</kbd>
          </button>
          {me.showDownloads && <DownloadsButton ctx={ctx} />}
          <WorklistsButton ctx={ctx} />
          <span className="bar-actions" ref={setBarSlot} />
          {index && route.view !== 'find' && (
            <button
              className="btn primary"
              aria-label={project ? `Find sessions in ${project.name}` : 'Find sessions'}
              onClick={() =>
                nav({
                  view: 'find',
                  filter: project ? { ...EMPTY_FILTER, projects: [project.id] } : undefined,
                })
              }
            >
              <Icon name="filter" />
              <span className="tl">{project ? 'Find in project' : 'Find sessions'}</span>
            </button>
          )}
        </div>
        {body}
        {!error &&
          index?.sessions &&
          kept.map((id) => (
            <div
              key={id}
              className="page"
              style={
                route.view === 'download' && route.download === id ? undefined : { display: 'none' }
              }
            >
              <DownloadManager ctx={ctx} id={id} />
            </div>
          ))}
      </div>
      {crumb && open?.items && (
        <Switcher
          items={open.items()}
          current={open.current}
          rect={crumb.rect}
          onClose={() => setCrumb(null)}
          onPick={(it) => nav(it.go)}
        />
      )}
      <Tray ctx={ctx} />
      <Toast text={toast} />
      {palette && index && (
        <Palette
          index={index}
          actions={actions}
          onClose={() => setPalette(false)}
          onPick={(it) => {
            setPalette(false);
            nav(it.go);
          }}
          ask={(q) => ({
            key: 'ask',
            icon: 'filter',
            tone: 'violet',
            title: `Find sessions matching “${q}”`,
            sub: 'Across every project, with filters',
            go: { view: 'find', ask: q },
          })}
        />
      )}
      {download && (
        <DownloadModal
          ctx={ctx}
          ids={download.ids}
          scanType={download.scanType}
          onClose={() => setDownload(null)}
        />
      )}
      {viewer && (
        <ViewerModal
          ctx={ctx}
          session={viewer.session}
          onClose={() => {
            setViewer(null);
            if (viewer.after) viewer.after();
          }}
        />
      )}
    </div>
  );
}
