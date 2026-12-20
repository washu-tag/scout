/* A project: its header and tabs, and the explorer that keeps subjects, sessions and the
 selected item on one screen. */
import { useEffect, useMemo, useState } from 'react';
import type { KeyboardEvent } from 'react';
import { Meters, Timeline, Years, modColor } from './charts';
import type { Ctx } from './ctx';
import { contents } from './dicom';
import { fmt, parseDate, sortedBy } from './format';
import { errorText } from './http';
import { isInactive, shownProject } from './inactive';
import { legacyItems } from './links';
import { type Offer, type Read, shown, useNewest } from './newest';
import type { Go, ProjectTab } from './route';
import { ScanView, SessionDetail } from './session';
import type { Api, Project, Session, SessionQuery, Subject } from './types';
import {
  Failed,
  Gone,
  Icon,
  Loading,
  MenuButton,
  Mod,
  NotSearched,
  Pager,
  Pill,
  RolePill,
  SessionThumb,
  Skeleton,
  Thumb,
  Tile,
  copy,
  Notice,
  projectTile,
  projectTotal,
  useDebounced,
  useLoad,
  usePage,
  useSlow,
} from './ui';
import { People } from './people';
import { Incoming, Reading, SessionsTable } from './views';
import { AddToWorklist } from './worklists';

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
  return (
    <ProjectView
      key={project.id}
      ctx={ctx}
      project={project}
      tab={route.tab || 'browse'}
      incoming={incoming}
    />
  );
}

// Keyed by project, so a project's page counts only from its own reads.
function ProjectView({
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
  const [newest, offer] = useNewest();
  return (
    <div style={{ display: 'flex', flexDirection: 'column', flex: 1, minHeight: 0 }}>
      <ProjectBar ctx={ctx} project={project} tab={tab} incoming={incoming} newest={newest} />
      {tab === 'browse' && <Explorer ctx={ctx} project={project} newest={newest} offer={offer} />}
      {tab === 'sessions' && (
        <div className="page">
          <SessionsTable ctx={ctx} project={project} newest={newest} offer={offer} />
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
  newest,
}: {
  ctx: Ctx;
  project: Project;
  tab: ProjectTab | 'browse';
  incoming: number;
  newest: Read | null;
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
  const parts = project.parts || [];
  const inactive = legacyItems(
    ctx,
    parts.map((p) => ({
      label: ctx.counts?.[p.id]
        ? `${p.id} · ${fmt.plural(ctx.counts[p.id].total, 'session')}`
        : p.id,
      path: `/data/projects/${p.id}?format=html`,
    })),
  );
  const total = newest?.total ?? projectTotal(project, ctx.counts);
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
          {combined && !inactive.length && (
            <span className="pill t-cyan">
              <Icon name="layers" />
              {`Combines ${fmt.plural(parts.length, 'project')}`}
            </span>
          )}
          {combined && inactive.length > 0 && (
            <MenuButton
              label={`Combines ${fmt.plural(parts.length, 'project')}`}
              cls="pill t-cyan btn-pill"
              width={300}
              head="Open an inactive project in the legacy view:"
              items={inactive}
            >
              <Icon name="layers" />
              {`Combines ${fmt.plural(parts.length, 'project')}`}
              <Icon name="down" />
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
              <Icon name="lock" />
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
            ...legacyItems(ctx, [
              {
                label: 'Open in legacy view',
                icon: 'external',
                path: `/data/projects/${project.id}?format=html`,
              },
            ]),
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
      ctx.toast('Access requested.');
    } catch (e) {
      ctx.toast(errorText(e));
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
          <Notice kind="info" icon="shield">
            You don't have access to this project.
          </Notice>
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

/** The session the route names: from the subject's sessions when they hold it, else from XNAT. */
export function useRouteSession(api: Api, project: string, subject?: string, session?: string) {
  return useLoad(async (): Promise<Session | null> => {
    if (!session) return null;
    const near = subject
      ? (await api.subjectSessions(project, subject).catch(() => null))?.rows.find(
          (s) => s.id === session,
        )
      : undefined;
    return near || api.session(session);
  }, [project, subject, session]);
}

function Explorer({
  ctx,
  project,
  newest,
  offer,
}: {
  ctx: Ctx;
  project: Project;
  newest: Read | null;
  offer: Offer;
}) {
  const { route, nav, api } = ctx;
  const [text, setText] = useState('');
  const q = useDebounced(text.trim(), 400);
  const [sort, setSort] = useState<'inserted' | 'label'>('inserted');
  const [page, setPage] = usePage(`${project.id}|${q}|${sort}`);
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
    () => (own.data ? sortedBy(own.data.rows, (s) => s.date || '', -1) : null),
    [own.data],
  );
  const shown = useRouteSession(api, project.id, route.subject, route.session);
  const session = shown.data;
  // A link to a session without its subject, as from a notice, opens beside its subject.
  const subjectOf = route.session && !route.subject ? session?.subjectId : undefined;
  useEffect(() => {
    if (subjectOf) nav({ ...route, subject: subjectOf }, true);
  }, [subjectOf, route, nav]);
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
              onPage={setPage}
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
          <NotSearched types={own.data?.partial} />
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
          <ProjectOverview
            ctx={ctx}
            project={project}
            subjects={subjects.data?.total ?? null}
            newest={newest}
            offer={offer}
          />
        )}
      </section>
    </div>
  );
}

function ProjectOverview({
  ctx,
  project,
  subjects,
  newest,
  offer,
}: {
  ctx: Ctx;
  project: Project;
  subjects: number | null;
  newest: Read | null;
  offer: Offer;
}) {
  const first = useLoad(() => {
    const query: SessionQuery = { sort: 'date', dir: 'desc', page: 1, size: SESSIONS_PAGE };
    return ctx.api.projectSessions(project.id, query).then((page) => {
      const read: Read = { ...page, query };
      offer(read);
      return read;
    });
  }, [project.id]);
  const slow = useSlow(first.data || first.error ? null : `overview:${project.id}`);
  const data = first.data;
  const counted = shown(newest, data);
  const years = counted?.facets?.year || [];
  const known = years.filter((y) => /^\d{4}$/.test(y.value)).map((y) => +y.value);
  const mods = [...(counted?.facets?.modality || [])].sort((a, b) => b.count - a.count);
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
        {slow ? (
          <Reading ctx={ctx} project={project} newest={newest} />
        ) : (
          <Skeleton rows={7} label="Loading" />
        )}
      </div>
    );
  const { total, partial } = counted ?? data;
  return (
    <div className="detail-in ov-page">
      <NotSearched types={partial} />
      <div className="ov-stats">
        <div className="panel stat">
          <span>Sessions</span>
          <b>{fmt.num(total)}</b>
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
            <small className="num">{`${(total / subjects).toFixed(1)} sessions each on average`}</small>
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
      {total > 0 && (
        <div className="cols2">
          <section className="panel" aria-label="Sessions per year">
            <h3>Sessions per year</h3>
            <Years facets={years} height={150} label="Sessions per exam year" />
          </section>
          <section className="panel" aria-label="By modality">
            <h3>By modality</h3>
            <Meters
              label="Sessions by modality"
              total={total}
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
              {`All ${fmt.plural(total, 'session')}`}
              <Icon name="right" />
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
      {!total && (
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
                ...legacyItems(ctx, [
                  {
                    label: 'Open in legacy view',
                    icon: 'external',
                    path: `/data/projects/${project.id}/subjects/${subject.id}?format=html`,
                  },
                ]),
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
            {contents(s) && <span className="row-l2 num">{contents(s)}</span>}
          </button>
        ))}
      </div>
    </section>
  );
}
