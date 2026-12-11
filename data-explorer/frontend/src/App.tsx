/* The app: routing, the breadcrumb bar, shared state and the launchpad handshake. */
import { useCallback, useEffect, useRef, useState } from 'react';
import type { Ctx } from './ctx';
import { DownloadManager, DownloadsButton, DownloadsPage } from './downloads';
import { ProjectPage, ViewerModal } from './explorer';
import { EMPTY_FILTER } from './filters';
import { Find } from './find';
import { fmt } from './format';
import { INACTIVE } from './inactive';
import { fromPath, normalize, toPath, type Go, type Route } from './route';
import { RunsButton, RunsPage } from './runs';
import type { Api, Me, Project, Session } from './types';
import {
  Failed,
  Icon,
  Loading,
  Palette,
  Pill,
  Rail,
  Switcher,
  Toast,
  projectTotal,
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
  search?: (q: string) => Promise<SwitchItem[]>;
}

const TITLES: Partial<Record<Route['view'], string>> = {
  incoming: 'Incoming · Data Explorer',
  find: 'Find sessions · Data Explorer',
  download: 'Download · Data Explorer',
  downloads: 'Downloads · Data Explorer',
  runs: 'Runs · Data Explorer',
};

function fromUrl(me: Me): Route {
  const r = fromPath(location.pathname, location.search);
  return (me.showDownloads || (r.view !== 'download' && r.view !== 'downloads')) &&
    (me.canLaunch || r.view !== 'runs')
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
    api.projects().then(setProjects, setError);
  }, [api]);
  useEffect(() => {
    api.projects().then(setProjects, () => {});
  }, [api, route]);
  // A link to a project the list doesn't hold, such as one just made, reads the list anew once.
  const renewed = useRef(new Set<string>());
  useEffect(() => {
    const id = route.project;
    if (!projects || !id || projects.some((p) => p.id === id) || renewed.current.has(id)) return;
    renewed.current.add(id);
    api.projects(true).then(setProjects, () => {});
  }, [api, projects, route.project]);
  const counts = useLoad(() => api.projectCounts(), []);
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
  const theme = () => {
    const d = !dark;
    setDark(d);
    document.documentElement.setAttribute('data-theme', d ? 'dark' : 'light');
  };

  const ctx: Ctx = {
    api,
    me,
    projects: projects || [],
    counts: counts.data ?? (counts.error ? {} : null),
    route,
    nav,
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

  const project = projects && route.project ? projects.find((p) => p.id === route.project) : null;
  const worklist = route.view === 'worklist' ? worklists.get(route.worklist) : null;
  const inSubject = route.view === 'project' && !!route.project && !!route.subject;
  const siblings = useLoad(
    () => (inSubject ? api.subjectSessions(route.project!, route.subject!) : Promise.resolve(null)),
    [inSubject, route.project, route.subject],
  );
  const shown = useLoad(async (): Promise<Session | null> => {
    if (!route.session) return null;
    const near = inSubject
      ? (await api.subjectSessions(route.project!, route.subject!).catch(() => [])).find(
          (s) => s.id === route.session,
        )
      : undefined;
    return near || api.session(route.session);
  }, [inSubject, route.project, route.subject, route.session]);
  const session = shown.data;
  const subjectLabel = session?.subjectLabel || siblings.data?.[0]?.subjectLabel;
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
  if (route.view === 'runs') crumbs.push({ key: 'runs', label: 'Runs' });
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
  if (worklist && route.session)
    crumbs.push({
      key: 'wl-session',
      label: session?.label || route.session,
      current: route.session,
      go: { view: 'worklist', worklist: worklist.id, session: route.session },
    });
  if (worklist && route.session && route.scan)
    crumbs.push({
      key: 'scan',
      label: scan ? `${scan.id} · ${scan.desc}` : route.scan,
      current: route.scan,
      go: { ...route },
      items: scanItems,
    });
  if (project && projects)
    crumbs.push({
      key: 'project',
      label: project.name,
      items: () =>
        projects
          .filter((p) => p.role !== 'none')
          .map((p) => {
            const n = projectTotal(p, counts.data);
            return {
              key: p.id,
              title: p.name,
              sub: n == null ? p.id : `${p.id} · ${fmt.plural(n, 'session')}`,
              go: { project: p.id },
            };
          }),
      current: project.id,
      go: { project: project.id, tab: route.tab },
    });
  if (project && route.subject)
    crumbs.push({
      key: 'subject',
      label: subjectLabel || route.subject,
      current: route.subject,
      go: { project: project.id, subject: route.subject },
      search: async (q) =>
        (
          await api.projectSubjects(project.id, { q, sort: 'label', dir: 'asc', size: 50 })
        ).rows.map((x) => ({
          key: x.id,
          title: x.label,
          sub: x.sessions != null ? fmt.plural(x.sessions, 'session') : undefined,
          go: { project: project.id, subject: x.id },
        })),
    });
  if (project && route.session)
    crumbs.push({
      key: 'session',
      label: session?.label || route.session,
      current: route.session,
      go: { project: project.id, subject: route.subject, session: route.session },
      items: siblings.data
        ? () =>
            siblings.data!.map((s) => ({
              key: s.id,
              title: s.label,
              sub: `${fmt.date(s.date)} · ${s.modality}`,
              go: { project: project.id, subject: route.subject, session: s.id },
            }))
        : undefined,
    });
  if (project && route.session && route.scan)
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
  else if (!projects)
    body = (
      <div className="page">
        <Loading what={live ? 'your projects from XNAT' : 'projects'} />
      </div>
    );
  else if (route.view === 'project') body = <ProjectPage ctx={ctx} />;
  else if (route.view === 'incoming')
    body = (
      <div className="page">
        <div className="wrap">
          <Incoming ctx={ctx} />
        </div>
      </div>
    );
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
  else if (route.view === 'runs')
    body = (
      <div className="page">
        <RunsPage key={route.k} ctx={ctx} />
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
          ) : (
            <div className="page">
              <DownloadManager ctx={ctx} id={route.download} />
            </div>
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
                  aria-haspopup={c.items || c.search ? 'menu' : undefined}
                  aria-expanded={crumb?.key === c.key}
                  onClick={(ev) => {
                    if (!c.items && !c.search) {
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
                  {(c.items || c.search) && (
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
          {me.canLaunch && <RunsButton ctx={ctx} />}
          <WorklistsButton ctx={ctx} />
          <span className="bar-actions" ref={setBarSlot} />
          {projects && route.view !== 'find' && (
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
      {crumb && (open?.items || open?.search) && (
        <Switcher
          items={open.items?.()}
          search={open.search}
          current={open.current}
          rect={crumb.rect}
          onClose={() => setCrumb(null)}
          onPick={(it) => nav(it.go)}
        />
      )}
      <Tray ctx={ctx} />
      <Toast text={toast} />
      {palette && projects && (
        <Palette
          api={api}
          projects={projects}
          counts={counts.data}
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
