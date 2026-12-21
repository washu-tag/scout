/* A project's people: its members by role, access requests its owners answer, and adding or
 removing people, all as XNAT allows the signed-in user. */
import { useState } from 'react';
import type { Ctx } from './ctx';
import { MEMBER_ROLES, ROLE, fmt } from './format';
import { errorText } from './http';
import type { Person, Project, ProjectRole } from './types';
import {
  Avatar,
  Drawer,
  Failed,
  Icon,
  Loading,
  NOT_A_LOGIN,
  Notice,
  PeopleFound,
  RolePill,
  useLoad,
  usePeople,
} from './ui';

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
  // Members carry their XNAT login, requests their Scout username.
  const mine = tab === 'members' ? (ctx.me.xnatLogin ?? ctx.me.username) : ctx.me.username;
  // XNAT's member listing has no join dates and a request no email; their columns show only with data.
  const emails = list.some((p) => p.email);
  const dates = tab === 'requests' || list.some((p) => p.since);
  const save: Save = async (work, msg) => {
    try {
      await work;
    } catch (e) {
      ctx.toast(errorText(e));
      return false;
    }
    ctx.toast(msg);
    const i = list.findIndex((x) => x.login === open?.login);
    setOpen(tab === 'requests' ? list[i + 1] || null : null);
    setVersion((v) => v + 1);
    return true;
  };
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
                          {p.login === mine && (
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
      {MEMBER_ROLES.map((k) => (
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
  const [who, setWho] = useState<Person | null>(null);
  const [role, setRole] = useState<ProjectRole>('member');
  const [busy, setBusy] = useState(false);
  const api = ctx.api;
  const found = usePeople(api, q);
  const suggestions = found.filter(
    (p) => !members.some((m) => m.login === (p.login ?? p.username)),
  );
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
            <div className="field combo">
              <input
                id="people-q"
                autoFocus
                {...NOT_A_LOGIN}
                placeholder="Name or username"
                value={q}
                onChange={(ev) => setQ(ev.target.value)}
              />
              {q.trim() && (
                <PeopleFound
                  people={suggestions}
                  onPick={setWho}
                  empty="No one by that name has opened Data Explorer yet."
                  needsXnat
                />
              )}
            </div>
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
        disabled={busy || person.login === (ctx.me.xnatLogin ?? ctx.me.username)}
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
        <Notice kind="info" icon="shield">
          Only owners can change roles in this project.
        </Notice>
      )}
    </Drawer>
  );
}
