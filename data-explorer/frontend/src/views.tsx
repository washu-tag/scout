/* Data Explorer home, the project tables (sessions, people, incoming), downloads and the selection tray. */
import { Fragment, useEffect, useMemo, useState } from 'react';
import type { ReactNode } from 'react';
import { createPortal } from 'react-dom';
import type { Ctx } from './ctx';
import { ZIP_LIMIT, canPickFolder, isLive, useDownloadFeed } from './downloads';
import { OutLink, xnatHref } from './explorer';
import { MOD_TONE, ROLE, fmt } from './format';
import { isInactive, projectRoles } from './inactive';
import { isMr, isRoutine } from './scans';
import type {
  DownloadPlan,
  FileGroup,
  Person,
  Prearchived,
  Project,
  ProjectRole,
  Scan,
  Session,
} from './types';
import {
  Avatar,
  Drawer,
  Failed,
  Icon,
  Loading,
  Mod,
  Modal,
  Pill,
  RolePill,
  Spark,
  projectTile,
  StatusPill,
  Tile,
  useLoad,
} from './ui';
import { AddToWorklist, WorklistCards } from './worklists';

type Sort = [string, number];

function SortTh({
  col,
  sort,
  setSort,
  children,
  cls,
}: {
  col: string;
  sort: Sort;
  setSort: (sort: Sort) => void;
  children?: ReactNode;
  cls?: string;
}) {
  const on = sort[0] === col;
  return (
    <th className={cls} aria-sort={on ? (sort[1] > 0 ? 'ascending' : 'descending') : 'none'}>
      <button
        onClick={() => setSort([col, on ? -sort[1] : col === 'name' || col === 'label' ? 1 : -1])}
      >
        {children}
        {on && <span style={{ fontSize: '10px' }}>{sort[1] > 0 ? '▲' : '▼'}</span>}
      </button>
    </th>
  );
}

/* ---------- home ---------- */
type ProjectCol = 'name' | 'subjects' | 'sessions' | 'lastAdded';

export function Home({ ctx, bar }: { ctx: Ctx; bar: HTMLElement | null }) {
  const { api, nav } = ctx;
  const index = ctx.index!;
  const [q, setQ] = useState('');
  const [role, setRole] = useState('all');
  const [sort, setSort] = useState<Sort>(['lastAdded', -1]);
  const [all, setAll] = useState(false);
  const prearc = useLoad(() => api.prearchive(), []);
  const byId = ctx.byId;
  const recent = api
    .recent()
    .map((r) => ({ ...r, s: byId.get(r.id) }))
    .filter((r): r is typeof r & { s: Session } => !!r.s)
    .slice(0, 3);
  const projects = useMemo(() => {
    const s = q.trim().toLowerCase();
    return index.projects
      .filter(
        (p) =>
          (role === 'all' || p.role === role) &&
          (!s ||
            p.id.toLowerCase().includes(s) ||
            p.name.toLowerCase().includes(s) ||
            (p.description || '').toLowerCase().includes(s) ||
            (p.pi || '').toLowerCase().includes(s)),
      )
      .sort((a, b) => {
        const [c, d] = sort as [ProjectCol, number];
        const x = a[c] ?? (c === 'subjects' || c === 'sessions' ? -1 : ''),
          y = b[c] ?? (c === 'subjects' || c === 'sessions' ? -1 : '');
        return (
          (typeof x === 'number' && typeof y === 'number'
            ? x - y
            : String(x).localeCompare(String(y), undefined, { numeric: true })) * d
        );
      });
  }, [index, q, role, sort]);
  const counts = index.projects.reduce<Record<string, number>>(
    (m, p) => ((m[p.role] = (m[p.role] || 0) + 1), m),
    {},
  );
  const roles = projectRoles(index.projects);
  const waiting = (prearc.data || []).filter((x) =>
    ['owner', 'member'].includes(roles.get(x.project) ?? ''),
  );
  const attention = waiting.filter((x) => x.status === 'CONFLICT' || x.status === 'ERROR').length;
  const shown = all ? projects : projects.slice(0, 40);
  return (
    <div className="wrap">
      {bar &&
        createPortal(
          <>
            <button
              className="btn"
              aria-label={waiting.length ? `Incoming, ${waiting.length} waiting` : 'Incoming'}
              onClick={() => nav({ view: 'incoming' })}
            >
              <Icon name="inbox" />
              <span className="tl">Incoming</span>
              {waiting.length > 0 && <span className="count">{waiting.length}</span>}
            </button>
          </>,
          bar,
        )}
      {recent.length > 0 && (
        <section className="sec">
          <div className="sec-h">
            <div>
              <h2>Pick up where you left off</h2>
              <span className="sub">Sessions you opened recently</span>
            </div>
          </div>
          <div className="grid3">
            {recent.map(({ s, at }) => {
              const p = index.projects.find((x) => x.id === s.project);
              return (
                <button
                  key={s.id}
                  className={`card t-${MOD_TONE[s.modality] || 'slate'}`}
                  onClick={() => nav({ project: s.project, subject: s.subjectId, session: s.id })}
                >
                  <Tile tone={MOD_TONE[s.modality] || 'slate'} icon="session" />
                  <span className="card-body">
                    <span className="card-title trunc">{s.label}</span>
                    <p className="trunc">
                      {p ? p.name : s.project}
                      {' · '}
                      {fmt.date(s.date)}
                    </p>
                    <span className="stats">
                      <span>
                        {'Opened '}
                        {fmt.rel(at)}
                      </span>
                    </span>
                  </span>
                </button>
              );
            })}
          </div>
        </section>
      )}
      <WorklistCards ctx={ctx} />
      {waiting.length > 0 && (
        <button
          className="card t-amber"
          style={{ alignItems: 'center' }}
          onClick={() => nav({ view: 'incoming' })}
        >
          <Tile tone="amber" icon="inbox" />
          <span className="card-body">
            <span className="card-title">
              {fmt.plural(waiting.length, 'session')}
              {' waiting in Incoming'}
            </span>
            <p>
              {attention
                ? `${attention} need${attention === 1 ? 's' : ''} a decision before archiving. `
                : ''}
              Received from scanners and uploads into projects you can add data to.
            </p>
          </span>
          <span className="link">
            Review
            <Icon name="arrow" />
          </span>
        </button>
      )}
      <section className="sec">
        <div className="sec-h">
          <div>
            <h2>Projects</h2>
            <span className="sub">
              {fmt.num(index.projects.length)}
              {' you can see'}
              {!index.sessions && !ctx.indexError ? ' · counting sessions…' : ''}
            </span>
          </div>
        </div>
        {!!ctx.indexError && <Failed error={ctx.indexError} />}
        <div className="p-row">
          <div className="seg" role="tablist" aria-label="Your role">
            {[
              ['all', 'All'],
              ['owner', 'Owner'],
              ['member', 'Member'],
              ['collaborator', 'Collaborator'],
            ].map(([k, l]) => (
              <button
                key={k}
                role="tab"
                aria-selected={role === k}
                className={role === k ? 'on' : ''}
                onClick={() => setRole(k)}
              >
                {l}
                {k !== 'all' && (
                  <>
                    {' '}
                    <span className="num" style={{ opacity: 0.7 }}>
                      {counts[k] || 0}
                    </span>
                  </>
                )}
              </button>
            ))}
          </div>
          <div className="field" style={{ width: '280px', maxWidth: '100%' }}>
            <Icon name="search" />
            <input
              id="proj-q"
              aria-label="Filter projects"
              placeholder="Filter by name, ID, PI…"
              value={q}
              onChange={(ev) => setQ(ev.target.value)}
            />
          </div>
        </div>
        <div className="tbl">
          <table>
            <thead>
              <tr>
                <SortTh col="name" sort={sort} setSort={setSort}>
                  Project
                </SortTh>
                <th>Your role</th>
                <SortTh col="subjects" sort={sort} setSort={setSort} cls="num">
                  Subjects
                </SortTh>
                <SortTh col="sessions" sort={sort} setSort={setSort}>
                  Sessions
                </SortTh>
                <th>Added, 12 months</th>
                <SortTh col="lastAdded" sort={sort} setSort={setSort}>
                  Last added
                </SortTh>
              </tr>
            </thead>
            <tbody>
              {shown.map((p) => (
                <tr key={p.id} className="click" onClick={() => nav({ project: p.id })}>
                  <td style={{ whiteSpace: 'normal', minWidth: '280px' }}>
                    <div className="who">
                      <Tile {...projectTile(p)} size={36} />
                      <div style={{ minWidth: 0 }}>
                        <a
                          href={ctx.href({ project: p.id })}
                          onClick={(ev) => {
                            ev.preventDefault();
                          }}
                          style={{ fontWeight: 600, color: 'var(--ink)', textDecoration: 'none' }}
                        >
                          {p.name}
                        </a>
                        {isInactive(p) ? (
                          <>
                            {' '}
                            <Pill tone="cyan">{fmt.plural(p.parts?.length, 'project')}</Pill>
                          </>
                        ) : (
                          p.name !== p.id && (
                            <>
                              {' '}
                              <span className="mono muted">{p.id}</span>
                            </>
                          )
                        )}
                        <div
                          className="muted"
                          style={{
                            fontSize: '13px',
                            maxWidth: '56ch',
                            overflow: 'hidden',
                            textOverflow: 'ellipsis',
                            whiteSpace: 'nowrap',
                          }}
                        >
                          {p.description}
                        </div>
                      </div>
                    </div>
                  </td>
                  <td>
                    {isInactive(p) ? <span className="muted">—</span> : <RolePill role={p.role} />}
                  </td>
                  <td className="num">
                    {p.subjects == null ? <span className="muted">…</span> : fmt.num(p.subjects)}
                  </td>
                  <td>
                    {p.sessions == null ? (
                      <span className="muted">…</span>
                    ) : (
                      <span className="num">{fmt.num(p.sessions)}</span>
                    )}{' '}
                    {(p.modalities || []).slice(0, 2).map((m) => (
                      <Mod key={m} m={m} />
                    ))}
                  </td>
                  <td>
                    <Spark months={p.months} />
                  </td>
                  <td className="muted">{p.lastAdded ? fmt.rel(p.lastAdded) : '—'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        {!projects.length && <p className="muted">No project matches.</p>}
        {!all && projects.length > 40 && (
          <button className="btn" style={{ alignSelf: 'flex-start' }} onClick={() => setAll(true)}>
            {'Show all '}
            {fmt.num(projects.length)}
            {' projects'}
          </button>
        )}
      </section>
    </div>
  );
}

/* ---------- sessions table ---------- */
export function SessionsTable({ ctx, project }: { ctx: Ctx; project: Project }) {
  const sessions = ctx.index?.sessions;
  const all = useMemo(
    () => (sessions || []).filter((s) => s.project === project.id),
    [sessions, project.id],
  );
  const mods = [...new Set(all.map((s) => s.modality).filter(Boolean))];
  const [q, setQ] = useState('');
  const [mod, setMod] = useState('');
  const [since, setSince] = useState('all');
  const [sort, setSort] = useState<Sort>(['date', -1]);
  const [limit, setLimit] = useState(200);
  const rows = useMemo(() => {
    const s = q.trim().toLowerCase();
    const cut =
      since === 'all'
        ? ''
        : (() => {
            const t = new Date();
            t.setFullYear(t.getFullYear() - (since === '1y' ? 1 : 3));
            return t.toISOString().slice(0, 10);
          })();
    return all
      .filter(
        (x) =>
          (!mod || x.modality === mod) &&
          (!cut || (x.date || '') >= cut) &&
          (!s ||
            x.label.toLowerCase().includes(s) ||
            (x.subjectLabel || '').toLowerCase().includes(s) ||
            (x.accession || '').toLowerCase().includes(s) ||
            (x.type || '').toLowerCase().includes(s)),
      )
      .sort(
        (a, b) =>
          String(a[sort[0] as keyof Session] || '').localeCompare(
            String(b[sort[0] as keyof Session] || ''),
            undefined,
            {
              numeric: true,
            },
          ) * sort[1],
      );
  }, [all, q, mod, since, sort]);
  const allSel = rows.length > 0 && rows.every((r) => ctx.sel.has(r.id));
  return (
    <div className="wrap" style={{ gap: '16px', paddingTop: '20px' }}>
      <div className="p-row">
        <div className="chips">
          <span className="muted" style={{ fontSize: '13px' }}>
            Modality
          </span>
          {['', ...mods].map((m) => (
            <button
              key={m || 'all'}
              className={`chip${mod === m ? ' on' : ''}`}
              aria-pressed={mod === m}
              onClick={() => setMod(m)}
            >
              {m || 'All'}
            </button>
          ))}
          <span className="muted" style={{ fontSize: '13px', marginLeft: '8px' }}>
            Exam date
          </span>
          {[
            ['all', 'Any time'],
            ['1y', 'Last year'],
            ['3y', 'Last 3 years'],
          ].map(([k, l]) => (
            <button
              key={k}
              className={`chip${since === k ? ' on' : ''}`}
              aria-pressed={since === k}
              onClick={() => setSince(k)}
            >
              {l}
            </button>
          ))}
        </div>
        <div className="field" style={{ width: '300px', maxWidth: '100%' }}>
          <Icon name="search" />
          <input
            id="sess-q"
            aria-label="Filter sessions"
            placeholder="Session, subject, accession, exam"
            value={q}
            onChange={(ev) => setQ(ev.target.value)}
          />
        </div>
      </div>
      <div className="tbl">
        <table>
          <thead>
            <tr>
              <th style={{ width: '1%' }}>
                <input
                  type="checkbox"
                  className="check"
                  aria-label="Select all shown sessions"
                  checked={allSel}
                  onChange={() =>
                    ctx.toggleSel(
                      rows.map((r) => r.id),
                      !allSel,
                    )
                  }
                />
              </th>
              <SortTh col="label" sort={sort} setSort={setSort}>
                Session
              </SortTh>
              <SortTh col="subjectLabel" sort={sort} setSort={setSort}>
                Subject
              </SortTh>
              {isInactive(project) && (
                <SortTh col="xnatProject" sort={sort} setSort={setSort}>
                  Project
                </SortTh>
              )}
              <SortTh col="date" sort={sort} setSort={setSort}>
                Exam date
              </SortTh>
              <th>Modality</th>
              <th>Accession</th>
              <SortTh col="type" sort={sort} setSort={setSort}>
                Exam
              </SortTh>
              <SortTh col="inserted" sort={sort} setSort={setSort}>
                Added
              </SortTh>
            </tr>
          </thead>
          <tbody>
            {rows.slice(0, limit).map((r) => (
              <tr
                key={r.id}
                className={`click${ctx.sel.has(r.id) ? ' sel' : ''}`}
                onClick={() =>
                  ctx.nav({ project: project.id, subject: r.subjectId, session: r.id })
                }
              >
                <td onClick={(ev) => ev.stopPropagation()}>
                  <input
                    type="checkbox"
                    className="check"
                    aria-label={`Select ${r.label}`}
                    checked={ctx.sel.has(r.id)}
                    onChange={() => ctx.toggleSel([r.id])}
                  />
                </td>
                <td style={{ fontWeight: 600 }}>{r.label}</td>
                <td>{r.subjectLabel}</td>
                {isInactive(project) && <td className="mono muted">{r.xnatProject}</td>}
                <td className="num">{fmt.date(r.date)}</td>
                <td>
                  <Mod m={r.modality} />
                </td>
                <td className="mono muted">{r.accession || '—'}</td>
                <td className="muted">{r.type || '—'}</td>
                <td className="muted">{fmt.rel(r.inserted)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div className="p-row">
        <span className="muted num" style={{ fontSize: '13px' }}>
          {fmt.plural(rows.length, 'session')}
          {rows.length !== all.length ? ` of ${fmt.num(all.length)}` : ''}
        </span>
        {rows.length > limit && (
          <button className="btn" onClick={() => setLimit(limit + 500)}>
            Show more
          </button>
        )}
      </div>
    </div>
  );
}

/* ---------- people ---------- */
// A member or an access request, as the people table shows either.
interface PersonRow {
  login: string;
  name: string;
  email: string;
  role?: string;
  since?: string;
  asked?: string;
  when?: string;
  note?: string;
}
// Runs one change to the project's people; true when it saved.
type Save = (work: Promise<unknown>, msg: string) => Promise<boolean>;

export function People({ ctx, project }: { ctx: Ctx; project: Project }) {
  const [version, setVersion] = useState(0);
  const people = useLoad(() => ctx.api.people(project.id), [project.id, version]);
  const reqs = useLoad(() => ctx.api.requests(project.id), [project.id, version]);
  const [tab, setTab] = useState('members');
  const [open, setOpen] = useState<PersonRow | null>(null);
  const [adding, setAdding] = useState(false);
  const owner = project.role === 'owner';
  const members: PersonRow[] = people.data || [];
  const pending: PersonRow[] = reqs.data || [];
  const list = tab === 'members' ? members : pending;
  // XNAT's member listing has no join dates and a request no email; their columns show only with data.
  const emails = list.some((p) => p.email);
  const dates = tab === 'requests' || list.some((p) => p.since);
  const save: Save = async (work, msg) => {
    try {
      await work;
    } catch (e) {
      ctx.toast((e as Error).message);
      return false;
    }
    ctx.toast(msg);
    const i = list.findIndex((x) => x.login === open?.login);
    setOpen(tab === 'requests' ? list[i + 1] || null : null);
    setVersion((v) => v + 1);
    return true;
  };
  const admin = ctx.me.launchpadUrl ? ctx.me.launchpadUrl.replace(/\/$/, '') + '/admin/users' : '';
  return (
    <div className="wrap" style={{ gap: '20px', paddingTop: '20px' }}>
      <div className="p-row">
        <div className="seg" role="tablist" aria-label="People">
          {(
            [
              ['members', 'Members', members.length],
              ...(owner ? [['requests', 'Access requests', pending.length]] : []),
            ] as [string, string, number][]
          ).map(([k, l, n]) => (
            <button
              key={k}
              role="tab"
              aria-selected={tab === k}
              className={tab === k ? 'on' : ''}
              onClick={() => setTab(k)}
            >
              {l}
              {k === 'requests' && n > 0 ? (
                <span className="count">{n}</span>
              ) : (
                <>
                  {' '}
                  <span className="num" style={{ opacity: 0.7 }}>
                    {n}
                  </span>
                </>
              )}
            </button>
          ))}
        </div>
        <span className="muted" style={{ fontSize: '13px', maxWidth: '60ch' }}>
          {
            "Project roles decide who can open this project's data in XNAT. Scout sign-in and data-access attributes live in "
          }
          {admin ? (
            <a className="link" href={admin} target="_top">
              User administration
            </a>
          ) : (
            'User administration'
          )}
          .
        </span>
        {owner && tab === 'members' && (
          <button className="btn" style={{ marginLeft: 'auto' }} onClick={() => setAdding(true)}>
            <Icon name="plus" />
            Add people
          </button>
        )}
      </div>
      {people.loading && <Loading what="people" />}
      {people.error && <Failed error={people.error} />}
      {people.data && (
        <div className="tbl">
          <table>
            <thead>
              <tr>
                <th>Person</th>
                {emails && <th>Email</th>}
                <th>{tab === 'members' ? 'Role' : 'Asked for'}</th>
                {dates && <th>{tab === 'members' ? 'Since' : 'Requested'}</th>}
                <th />
              </tr>
            </thead>
            <tbody>
              {list.map((p) => (
                <tr key={p.login} className="click" onClick={() => setOpen(p)}>
                  <td>
                    <div className="who">
                      <Avatar name={p.name} accent />
                      <div>
                        <div style={{ fontWeight: 600 }}>
                          {p.name}
                          {p.login === ctx.me.username && (
                            <>
                              {' '}
                              <span className="muted" style={{ fontWeight: 400 }}>
                                (you)
                              </span>
                            </>
                          )}
                        </div>
                        <div className="muted" style={{ fontSize: '12.5px' }}>
                          {p.login}
                        </div>
                      </div>
                    </div>
                  </td>
                  {emails && <td className="muted">{p.email || '—'}</td>}
                  <td>
                    <RolePill role={(tab === 'members' ? p.role : p.asked) || ''} />
                  </td>
                  {dates && (
                    <td className="muted">
                      {tab === 'members' ? (p.since ? fmt.date(p.since) : '—') : fmt.rel(p.when)}
                    </td>
                  )}
                  <td style={{ textAlign: 'right' }}>
                    <span className="link">
                      {tab === 'members' ? (owner ? 'Manage' : 'View') : 'Review'}
                    </span>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          {!list.length && (
            <div className="empty">
              {tab === 'members' ? 'No members.' : 'No one is waiting for access.'}
            </div>
          )}
        </div>
      )}
      {open && (
        <PersonDrawer
          ctx={ctx}
          project={project}
          person={open}
          request={tab === 'requests'}
          owner={owner}
          onClose={() => setOpen(null)}
          onSave={save}
        />
      )}
      {adding && (
        <AddPeople
          ctx={ctx}
          project={project}
          members={members}
          onClose={() => setAdding(false)}
          onSave={save}
        />
      )}
    </div>
  );
}

function RolePicker({
  role,
  setRole,
  disabled,
}: {
  role: ProjectRole;
  setRole: (role: ProjectRole) => void;
  disabled?: boolean;
}) {
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '8px' }} role="radiogroup">
      {(['owner', 'member', 'collaborator'] as const).map((k) => (
        <label key={k} className={`radio-card${role === k ? ' on' : ''}`}>
          <input
            type="radio"
            name="role"
            value={k}
            checked={role === k}
            disabled={disabled}
            onChange={() => setRole(k)}
          />
          <span>
            <b>{ROLE[k].label}</b>
            <span>{ROLE[k].can}</span>
          </span>
        </label>
      ))}
    </div>
  );
}

function AddPeople({
  ctx,
  project,
  members,
  onClose,
  onSave,
}: {
  ctx: Ctx;
  project: Project;
  members: PersonRow[];
  onClose: () => void;
  onSave: Save;
}) {
  const [q, setQ] = useState('');
  const [found, setFound] = useState<Person[]>([]);
  const [who, setWho] = useState<Person | null>(null);
  const [role, setRole] = useState<ProjectRole>('member');
  const [busy, setBusy] = useState(false);
  const api = ctx.api;
  useEffect(() => {
    if (!q.trim()) return undefined;
    const t = setTimeout(() => api.findPeople(q).then(setFound, () => setFound([])), 200);
    return () => clearTimeout(t);
  }, [q, api]);
  const suggestions = found.filter((p) => !members.some((m) => m.login === p.username));
  const add = async () => {
    if (!who) return;
    setBusy(true);
    const label = ROLE[role].label.toLowerCase();
    const saved = await onSave(
      api.setMember(project.id, who.username, role),
      `Added ${who.name || who.username} as ${label}.`,
    );
    setBusy(false);
    if (saved) onClose();
  };
  const head = (
    <div style={{ flex: 1, minWidth: 0 }}>
      <h2 style={{ margin: 0, fontSize: '16px' }}>Add people</h2>
      <p className="muted" style={{ margin: '2px 0 0', fontSize: '13px' }}>
        {project.name}
      </p>
    </div>
  );
  const foot = (
    <>
      <button className="btn" onClick={onClose}>
        Cancel
      </button>
      <button className="btn primary" disabled={!who || busy} onClick={add}>
        {'Add as '}
        {ROLE[role].label.toLowerCase()}
      </button>
    </>
  );
  return (
    <Drawer label={'Add people to ' + project.name} onClose={onClose} head={head} foot={foot}>
      <div>
        <label className="label" htmlFor="people-q">
          Person
        </label>
        {who ? (
          <div className="li">
            <Avatar name={who.name || who.username} />
            <span className="row-main">
              <span style={{ fontWeight: 600 }}>{who.name || who.username}</span>
              <span className="row-l2">{who.username}</span>
            </span>
            <button className="btn" onClick={() => setWho(null)}>
              Change
            </button>
          </div>
        ) : (
          <>
            <div className="field">
              <input
                id="people-q"
                autoFocus
                autoComplete="off"
                placeholder="Name or username"
                value={q}
                onChange={(ev) => {
                  setQ(ev.target.value);
                  if (!ev.target.value.trim()) setFound([]);
                }}
              />
            </div>
            {q.trim() && (
              <div className="suggest" role="listbox" aria-label="People">
                {suggestions.map((p) => (
                  <button
                    key={p.username}
                    className="li"
                    role="option"
                    aria-selected={false}
                    disabled={p.xnat === false}
                    onClick={() => setWho(p)}
                  >
                    <Avatar name={p.name || p.username} />
                    <span className="row-main">
                      <span style={{ fontWeight: 600 }}>{p.name || p.username}</span>
                      <span className="row-l2">
                        {p.username}
                        {p.xnat === false ? ' · no XNAT account yet' : ''}
                      </span>
                    </span>
                  </button>
                ))}
                {!suggestions.length && (
                  <p className="muted" style={{ margin: 0, fontSize: '13px' }}>
                    No one by that name who isn't already here has opened Data Explorer. People
                    appear once they have.
                  </p>
                )}
              </div>
            )}
          </>
        )}
      </div>
      <div>
        <span className="label">Role</span>
        <RolePicker role={role} setRole={setRole} />
      </div>
    </Drawer>
  );
}

function PersonDrawer({
  ctx,
  project,
  person,
  request,
  owner,
  onClose,
  onSave,
}: {
  ctx: Ctx;
  project: Project;
  person: PersonRow;
  request: boolean;
  owner: boolean;
  onClose: () => void;
  onSave: Save;
}) {
  const roleOf = () => (request ? person.asked : person.role) as ProjectRole;
  const [role, setRole] = useState<ProjectRole>(roleOf);
  const [roleFor, setRoleFor] = useState(person.login);
  const [busy, setBusy] = useState(false);
  if (roleFor !== person.login) {
    setRoleFor(person.login);
    setRole(roleOf());
  }
  const run = async (work: Promise<unknown>, msg: string) => {
    setBusy(true);
    await onSave(work, msg);
    setBusy(false);
  };
  const label = ROLE[role].label.toLowerCase();
  const api = ctx.api;
  const head = (
    <>
      <Avatar name={person.name} accent />
      <div style={{ flex: 1, minWidth: 0 }}>
        <h2 style={{ margin: 0, fontSize: '16px' }}>{person.name}</h2>
        <p className="muted" style={{ margin: '2px 0 0', fontSize: '13px' }}>
          {person.login}
          {person.email ? ' · ' + person.email : ''}
        </p>
      </div>
    </>
  );
  const foot = !owner ? null : request ? (
    <>
      <button
        className="btn danger"
        disabled={busy}
        onClick={() =>
          run(api.answerRequest(project.id, person.login, false), `Declined ${person.name}.`)
        }
      >
        Decline
      </button>
      <button
        className="btn primary"
        disabled={busy}
        onClick={() =>
          run(
            api.answerRequest(project.id, person.login, true, role),
            `Added ${person.name} as ${label}.`,
          )
        }
      >
        {'Approve as '}
        {label}
      </button>
    </>
  ) : (
    <>
      <button
        className="btn danger"
        disabled={busy || person.login === ctx.me.username}
        onClick={() =>
          run(
            api.removeMember(project.id, person.login),
            `Removed ${person.name} from ${project.name}.`,
          )
        }
      >
        Remove from project
      </button>
      <button
        className="btn primary"
        disabled={busy || role === person.role}
        onClick={() =>
          run(api.setMember(project.id, person.login, role), `${person.name} is now ${label}.`)
        }
      >
        Save role
      </button>
    </>
  );
  return (
    <Drawer label={person.name} onClose={onClose} head={head} foot={foot}>
      {request && !!person.note && (
        <div>
          <span className="label">Their note</span>
          <p style={{ margin: 0, lineHeight: 1.5, whiteSpace: 'pre-wrap' }}>{person.note}</p>
        </div>
      )}
      <div>
        <span className="label">{request ? 'Role to grant' : 'Role in ' + project.name}</span>
        <RolePicker role={role} setRole={setRole} disabled={!owner} />
      </div>
      {!owner && (
        <div className="note t-slate">
          <Icon name="shield" />
          Only owners can change roles in this project.
        </div>
      )}
    </Drawer>
  );
}

/* ---------- incoming (prearchive) ---------- */
export function Incoming({ ctx, project }: { ctx: Ctx; project?: Project }) {
  const data = useLoad(() => ctx.api.prearchive(), []);
  const [open, setOpen] = useState<Prearchived | null>(null);
  const rows = (data.data || []).filter(
    (x) =>
      (!project || x.project === project.id) && !ctx.done.has(x.project + x.timestamp + x.name),
  );
  const done = (msg: string, row: Prearchived) => {
    ctx.markDone(row.project + row.timestamp + row.name);
    ctx.toast(msg);
    const i = rows.indexOf(row);
    setOpen(rows[i + 1] || rows[i - 1] || null);
  };
  return (
    <div
      className={project ? 'wrap' : ''}
      style={project ? { gap: '16px', paddingTop: '20px' } : { display: 'contents' }}
    >
      {data.loading && <Loading what="incoming sessions" />}
      {data.error && <Failed error={data.error} />}
      {data.data &&
        (rows.length ? (
          <div className="tbl">
            <table>
              <thead>
                <tr>
                  <th>Session</th>
                  {!project && <th>Project</th>}
                  <th>Subject</th>
                  <th>Received</th>
                  <th>Status</th>
                  <th />
                </tr>
              </thead>
              <tbody>
                {rows.map((r) => (
                  <tr
                    key={r.project + r.timestamp + r.name}
                    className="click"
                    onClick={() => setOpen(r)}
                  >
                    <td style={{ fontWeight: 600 }}>{r.name}</td>
                    {!project && <td>{r.project}</td>}
                    <td>{r.subject || <span className="muted">Not matched</span>}</td>
                    <td className="muted">{fmt.rel(r.uploaded)}</td>
                    <td>
                      <StatusPill status={r.status} />
                    </td>
                    <td style={{ textAlign: 'right' }}>
                      <span className="link">Review</span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <div className="panel empty">
            <Tile tone="emerald" icon="inbox" />
            <span>Nothing waiting. New sessions appear here while they are being received.</span>
          </div>
        ))}
      {open && <IncomingDrawer ctx={ctx} row={open} onClose={() => setOpen(null)} onDone={done} />}
    </div>
  );
}

// A subject label never holds "+", so this choice can't collide with one.
const NEW_SUBJECT = '+new';
const SUBJECT_LABEL = /^[A-Za-z0-9_-]{1,64}$/;

function IncomingDrawer({
  ctx,
  row,
  onClose,
  onDone,
}: {
  ctx: Ctx;
  row: Prearchived;
  onClose: () => void;
  onDone: (msg: string, row: Prearchived) => void;
}) {
  const api = ctx.api;
  const key = [row.project, row.timestamp, row.name];
  const flagged = row.status === 'CONFLICT' || row.status === 'ERROR';
  const reason = useLoad(
    () => (flagged || !!row.message ? api.incomingReason(row) : Promise.resolve('')),
    key,
  );
  const subjects = useLoad(
    () => (row.status === 'ERROR' ? api.subjects(row.project) : Promise.resolve([])),
    [row.project, row.status],
  );
  const [subject, setSubject] = useState('');
  const [label, setLabel] = useState('');
  const [busy, setBusy] = useState(false);
  const [keyFor, setKeyFor] = useState(key.join('/'));
  if (keyFor !== key.join('/')) {
    setKeyFor(key.join('/'));
    setSubject('');
    setLabel('');
  }
  const chosen = subject === NEW_SUBJECT ? label.trim() : subject;
  const run = async (work: () => Promise<unknown>, msg: string) => {
    setBusy(true);
    try {
      await work();
      onDone(msg, row);
    } catch (e) {
      ctx.toast((e as Error).message);
    }
    setBusy(false);
  };
  const merge = row.status === 'CONFLICT';
  const archive = () =>
    run(
      () => api.archiveIncoming(row, { merge, subject: chosen || undefined }),
      `Archived ${row.name} into ${row.project}${chosen ? ' under ' + chosen : ''}.`,
    );
  const remove = () => {
    if (confirm(`Delete ${row.name} from Incoming? Its images are removed from XNAT's prearchive.`))
      run(() => api.deleteIncoming(row), `Deleted ${row.name}.`);
  };
  const tone = row.status === 'ERROR' ? 'rose' : row.status === 'CONFLICT' ? 'amber' : 'indigo';
  return (
    <Drawer
      label={row.name}
      onClose={onClose}
      head={
        <>
          <Tile tone="amber" icon="inbox" />
          <div style={{ flex: 1, minWidth: 0 }}>
            <h2 style={{ margin: 0, fontSize: '16px', wordBreak: 'break-all' }}>{row.name}</h2>
            <p className="muted" style={{ margin: '4px 0 0', fontSize: '13px' }}>
              {row.project}
              {' · received '}
              {fmt.rel(row.uploaded)}
            </p>
          </div>
        </>
      }
      foot={
        <>
          <button className="btn danger" disabled={busy} onClick={remove}>
            Delete
          </button>
          <span className="actions">
            {api.mode === 'live' && (
              <OutLink
                ctx={ctx}
                href={xnatHref(ctx, '/app/template/XDATScreen_prearchives.vm')}
                cls="btn"
              >
                <Icon name="external" />
                Review in legacy view
              </OutLink>
            )}
            <button
              className="btn primary"
              disabled={
                busy ||
                !ARCHIVABLE.has(row.status) ||
                (subject === NEW_SUBJECT && !SUBJECT_LABEL.test(chosen))
              }
              onClick={archive}
            >
              {busy ? 'Working…' : merge ? 'Archive and merge' : 'Archive'}
            </button>
          </span>
        </>
      }
    >
      <div style={{ display: 'flex', gap: '8px', alignItems: 'center' }}>
        <StatusPill status={row.status} />
      </div>
      {!!reason.data && (
        <div className={`note t-${tone}`}>
          <Icon name="alert" />
          <span style={{ whiteSpace: 'pre-wrap' }}>{reason.data}</span>
        </div>
      )}
      {reason.error && <Failed error={reason.error} />}
      <dl className="kv">
        <dt>Project</dt>
        <dd>{row.project}</dd>
        <dt>Subject</dt>
        <dd>{row.subject || 'Not matched'}</dd>
        <dt>Exam date</dt>
        <dd>{fmt.date(row.scanDate)}</dd>
        <dt>Received</dt>
        <dd>{row.uploaded}</dd>
        {row.scans != null && (
          <>
            <dt>Scans</dt>
            <dd>{row.scans}</dd>
          </>
        )}
      </dl>
      {row.status === 'ERROR' && (
        <div>
          <label className="label" htmlFor="pre-subj">
            Archive under
          </label>
          <select
            id="pre-subj"
            className="btn"
            style={{ width: '100%', justifyContent: 'flex-start' }}
            value={subject}
            onChange={(ev) => setSubject(ev.target.value)}
          >
            <option value="">
              {row.subject ? `${row.subject}, as received` : 'The subject in its headers'}
            </option>
            {(subjects.data || []).map((s) => (
              <option key={s.id} value={s.label}>
                {s.label}
              </option>
            ))}
            <option value={NEW_SUBJECT}>New subject…</option>
          </select>
          {subject === NEW_SUBJECT && (
            <div className="field" style={{ marginTop: '8px' }}>
              <label className="sr" htmlFor="pre-new">
                New subject label
              </label>
              <input
                id="pre-new"
                autoFocus
                maxLength={64}
                placeholder="Label: letters, digits, - and _"
                value={label}
                onChange={(ev) => setLabel(ev.target.value)}
              />
            </div>
          )}
        </div>
      )}
    </Drawer>
  );
}

/* ---------- downloads ---------- */
// Up to about 2 GB, one zip that XNAT builds from a download catalog; larger, the download tab.
// Every selected session is checked (its scan list and file listing, six at a time) up to
// CHECK_ALL; above that, CHECK_ALL picked at random stand in for the rest, and XNAT reports the
// exact total for what is chosen.
const CHECK_ALL = 300;
// The prearchive states XNAT can archive from; it's still at work on a session in the others.
const ARCHIVABLE = new Set(['READY', 'CONFLICT', 'ERROR']);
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
  sessions: Set<string>;
  scans: number;
  bytes: Record<string, number>;
  // Every scan of this type is a localizer, a dose or protocol page, or holds no images.
  routine: boolean;
}

function useSessionFiles(ctx: Ctx, sessions: Session[]) {
  const [rows, setRows] = useState<Checked[]>([]);
  const [done, setDone] = useState(false);
  const { api } = ctx;
  useEffect(() => {
    let live = true;
    const got: Checked[] = [];
    let next = 0;
    const order = sessions.length <= CHECK_ALL ? sessions : shuffled(sessions).slice(0, CHECK_ALL);
    const flush = () => {
      if (live) setRows([...got]);
    };
    const t = setInterval(flush, 400);
    Promise.all(
      Array.from({ length: Math.min(6, order.length) }, async () => {
        while (next < order.length) {
          const s = order[next++];
          try {
            const [scans, files] = await Promise.all([
              api.scans(s.id),
              api.files(s.id).catch(() => []),
            ]);
            got.push({ s, scans, files });
          } catch {
            // Left out.
          }
        }
      }),
    ).then(() => {
      clearInterval(t);
      flush();
      if (live) setDone(true);
    });
    return () => {
      live = false;
      clearInterval(t);
    };
  }, [api, sessions]);
  const data = useMemo(() => {
    if (!rows.length) return null;
    const types = new Map<string, TypeTally>();
    const formats = new Map<string, number>();
    for (const { s, scans, files } of rows) {
      const typeOf = new Map(scans.map((x) => [x.id, x.type || x.desc]));
      for (const x of scans) {
        const k = x.type || x.desc;
        if (!k) continue;
        const t = types.get(k) || { sessions: new Set(), scans: 0, bytes: {}, routine: true };
        t.sessions.add(s.id);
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
    return {
      sampled: rows.length,
      all: sessions.length <= CHECK_ALL,
      types: [...types].sort(
        (a, b) => b[1].sessions.size - a[1].sessions.size || a[0].localeCompare(b[0]),
      ),
      formats: [...formats].sort((a, b) => b[1] - a[1]),
    };
  }, [rows, sessions.length]);
  return {
    data,
    loading: !done,
    checked: rows.length,
    of: Math.min(sessions.length, CHECK_ALL),
    error: done && !rows.length ? new Error('XNAT did not list any of these sessions.') : null,
  };
}
const OUTSIDE =
  "It runs in a new tab: browsers don't let a page inside Scout's frame choose a folder.";
type Phase =
  | { step: 'choose' }
  | { step: 'preparing' }
  | { step: 'tab'; url: string; id: string; folder: boolean }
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
  const { byId } = ctx;
  const sessions = useMemo(
    () => ids.map((id) => byId.get(id)).filter((s): s is Session => !!s),
    [ids, byId],
  );
  const plans = useSessionFiles(ctx, sessions);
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
  const scanCount = Math.round(picked.reduce((a, [, t]) => a + t.scans, 0) * scale);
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
  const live = ctx.api.mode === 'live';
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
  const why = (e: unknown) => (e instanceof Error ? e.message : String(e));
  const openTab = (mode: 'folder' | 'parts') => {
    const id = ctx.api.downloadId();
    const saving = ctx.api.createDownload({ ...plan(), mode, id });
    if (ctx.api.mode === 'sample') {
      saving.then(
        () => {
          onClose();
          ctx.toggleSel(
            sessions.map((s) => s.id),
            false,
          );
          ctx.nav({ view: 'download', download: id });
        },
        (e) => setPhase({ step: 'error', message: why(e) }),
      );
      return;
    }
    const url = `/downloads/${encodeURIComponent(id)}`;
    window.open(url, '_blank', 'noopener');
    setPhase({ step: 'tab', url, id, folder: mode === 'folder' });
    saving.catch((e) => setPhase({ step: 'error', message: why(e) }));
  };
  const start = async () => {
    setPhase({ step: 'preparing' });
    try {
      const r = await ctx.api.prepareArchive(plan());
      if (ctx.api.recordsZips())
        ctx.api.createDownload({ ...plan(), mode: 'zip', size: r.size || null }).catch(() => {});
      const href = ctx.api.archiveUrl(r.id, name);
      if (href) {
        const a = document.createElement('a');
        a.href = href;
        a.download = name;
        document.body.appendChild(a);
        a.click();
        a.remove();
      }
      setPhase({ step: 'started', size: r.size || estimate, sample: !href });
    } catch (e) {
      setPhase({ step: 'error', message: why(e) });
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
          <p className="muted">XNAT is building the list of files for your zip.</p>
        </div>
      ) : phase.step === 'tab' ? (
        (() => {
          // The download tab reports here as it goes, so this dialog follows it.
          const m = feed.messages.get(phase.id);
          const on = isLive(feed, phase.id);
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
              ? 'Opening the download tab…'
              : m.status === 'listing'
                ? `Listing files: ${fmt.num(m.filesDone || 0)} of ${fmt.plural(m.filesTotal || 0, 'session')}`
                : m.status === 'ready'
                  ? m.parts
                    ? 'Download the zip parts from the download tab.'
                    : 'Choose a folder in the download tab to start.'
                  : m.status === 'running'
                    ? `${fmt.bytes(m.bytesDone || 0)} of ${fmt.bytes(m.bytesTotal || 0)}${m.speed ? ` · ${fmt.bytes(m.speed)}/s` : ''}${left != null ? ` · ${left < 90 ? 'under 2 minutes left' : left < 5400 ? `about ${Math.round(left / 60)} minutes left` : `about ${(left / 3600).toFixed(1)} hours left`}` : ''}`
                    : m.status === 'paused'
                      ? 'Paused in the download tab.'
                      : m.status === 'done'
                        ? `Finished: ${fmt.plural(m.filesDone || 0, m.parts ? 'zip part' : 'file')} saved.`
                        : m.status === 'cancelled'
                          ? 'Cancelled.'
                          : '';
          return (
            <div className="dl-state">
              <Tile
                tone={on && m?.status === 'done' ? 'emerald' : 'indigo'}
                icon={on && m?.status === 'done' ? 'check' : 'download'}
              />
              <h3>
                {on && m?.status === 'done'
                  ? 'Download finished'
                  : 'The download runs in its own tab'}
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
              <p className="muted num">{line}</p>
              <p className="muted dl-note">
                {phase.folder ? `${OUTSIDE} ` : ''}
                You can close this and keep using Data Explorer; Downloads in the top bar shows how
                it's going.
                {on ? (
                  ''
                ) : (
                  <>
                    {' If no tab opened, your browser blocked it: '}
                    <a href={phase.url} target="_blank" rel="noopener">
                      open the download tab
                    </a>
                    .
                  </>
                )}
              </p>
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
            {'. '}
            {phase.sample
              ? 'Sample data has no files.'
              : "Your browser shows its progress. You can keep working; closing this doesn't stop it."}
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

  const off = !ready || plans.loading;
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
              ? `Saves file by file to a folder you choose, with progress, and picks up where it stopped.${live ? ' ' + OUTSIDE : ''}`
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
      {plans.loading && (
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
                    <Icon name={chosenFmts.has(k) ? 'check' : 'plus'} size={14} />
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
                const sampled = plans.data?.sampled ?? 0;
                const cover = t.sessions.size / Math.max(1, sampled);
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
                          title={`In ${t.sessions.size} of ${sampled} sessions${scale > 1 ? ' checked' : ''}`}
                        >
                          <i style={{ width: Math.round(cover * 100) + '%' }} />
                        </span>
                        <span className="muted num dl-cover-n">{Math.round(cover * 100)}%</span>
                      </>
                    )}
                    <span className="muted num">
                      {fmt.plural(Math.round(t.scans * scale), 'scan')}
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
            {scale > 1 && (
              <p className="muted dl-note">
                {'Scan types come from '}
                {fmt.num(plans.data.sampled)}
                {' of '}
                {fmt.num(sessions.length)}
                {' sessions picked at random. '}
                {exact
                  ? "The total is XNAT's exact size for all of them."
                  : 'XNAT is working out the exact total…'}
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

/* ---------- selection ---------- */
export function Tray({ ctx }: { ctx: Ctx }) {
  const n = ctx.sel.size;
  const [adding, setAdding] = useState(false);
  if (!n) return null;
  const projects = new Set([...ctx.sel].map((id) => ctx.byId.get(id)?.project));
  return (
    <Fragment>
      <div className="tray" role="region" aria-label="Selected sessions">
        <span>
          <b className="num">{fmt.plural(n, 'session')}</b>{' '}
          <span className="muted">
            selected{projects.size > 1 ? ` across ${projects.size} projects` : ''}
          </span>
        </span>
        <span className="actions">
          <button
            className="btn sm"
            onClick={() => ctx.toggleSel([...ctx.sel], false)}
            aria-label="Clear the selection"
          >
            <span className="tl">Clear</span>
            <span className="ti">
              <Icon name="x" size={16} />
            </span>
          </button>
          {ctx.me.showDownloads && (
            <button
              className="btn sm"
              onClick={() => ctx.openDownload([...ctx.sel])}
              aria-label="Download"
            >
              <Icon name="download" />
              <span className="tl">Download</span>
            </button>
          )}
          <button className="btn sm primary" onClick={() => setAdding(true)}>
            <Icon name="plus" />
            Add to worklist
          </button>
        </span>
      </div>
      {adding && <AddToWorklist ctx={ctx} ids={[...ctx.sel]} onClose={() => setAdding(false)} />}
    </Fragment>
  );
}
