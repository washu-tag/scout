import { useDeferredValue, useEffect, useMemo, useRef, useState } from 'react';
import type { FormEvent, ReactNode } from 'react';
import type { Ctx } from './ctx';
import { EMPTY_FILTER } from './filters';
import { projectRoles, shownProject, xnatProject } from './inactive';
import { ROLE, fmt, sortedBy } from './format';
import type { Filter, Project, ProjectRole, Session } from './types';
import { Failed, Icon, Mod, Tile } from './ui';
import { AddToWorklist } from './worklists';

/* Finding sessions across every project, and the worklists made from what was found. A request in
 plain words becomes ordinary facet filters, which stay the source of truth: every filter can be
 seen, changed or removed, and the results are always the index filtered by them. */

type ListKey = 'projects' | 'roles' | 'modalities';
type SortCol = 'label' | 'project' | 'modality' | 'date';
type FacetValue = [key: string, label: string, n: number, extra?: ReactNode];
type Chip = [label: string, patch: Partial<Filter>];

interface Reading {
  ask: string;
  loading?: boolean;
  model?: string | null;
  unmapped?: string[];
  empty?: boolean;
  error?: unknown;
}

interface ScanMatch {
  loading?: boolean;
  error?: unknown;
  sessions?: Set<string>;
}

const ADDED: [number, string][] = [
  [7, 'Last 7 days'],
  [30, 'Last 30 days'],
  [90, 'Last 90 days'],
  [365, 'Last year'],
];
const daysAgo = (n: number) => {
  const t = new Date();
  t.setDate(t.getDate() - n);
  return t.toISOString().slice(0, 10);
};
const yearOf = (s: Session) => (s.date || '').slice(0, 4);
const NO_SESSIONS = new Set<string>();
const wide = () => window.matchMedia('(min-width: 900px)').matches;

function matcher(f: Filter, projects: Project[], matched: Set<string> | null, skip?: string) {
  const role = projectRoles(projects);
  const sets = {
    projects: new Set(f.projects),
    roles: new Set(f.roles),
    modalities: new Set(f.modalities),
  };
  const cut = f.addedWithinDays ? daysAgo(f.addedWithinDays) : '';
  return (s: Session) =>
    (skip === 'projects' || !sets.projects.size || sets.projects.has(s.project)) &&
    (skip === 'roles' || !sets.roles.size || sets.roles.has(role.get(xnatProject(s)) ?? '')) &&
    (skip === 'modalities' || !sets.modalities.size || sets.modalities.has(s.modality)) &&
    (skip === 'years' ||
      ((!f.yearFrom || +yearOf(s) >= f.yearFrom) &&
        (!f.yearTo || (yearOf(s) && +yearOf(s) <= f.yearTo)))) &&
    (skip === 'added' || !cut || (s.inserted || '') >= cut) &&
    (skip === 'accession' ||
      !f.accession ||
      (f.accession === 'with' ? !!s.accession : !s.accession)) &&
    (!matched || matched.has(s.id));
}

function count(list: Session[], key: (s: Session) => string | undefined) {
  const m = new Map<string, number>();
  for (const s of list) {
    const k = key(s);
    if (k) m.set(k, (m.get(k) || 0) + 1);
  }
  return m;
}

// One line per applied filter, so the request's reading can be checked and undone piece by piece.
function applied(f: Filter, ctx: Ctx) {
  const name = (id: string) => ctx.index!.projects.find((p) => p.id === id)?.name ?? id;
  const out: Chip[] = [];
  f.projects.forEach((v) =>
    out.push([`Project: ${name(v)}`, { projects: f.projects.filter((x) => x !== v) }]),
  );
  f.roles.forEach((v) =>
    out.push([
      `Your role: ${ROLE[v as ProjectRole].label}`,
      { roles: f.roles.filter((x) => x !== v) },
    ]),
  );
  f.modalities.forEach((v) => out.push([v, { modalities: f.modalities.filter((x) => x !== v) }]));
  if (f.yearFrom || f.yearTo)
    out.push([
      f.yearFrom === f.yearTo
        ? `Exam year ${f.yearFrom}`
        : f.yearFrom && f.yearTo
          ? `Exam ${f.yearFrom}–${f.yearTo}`
          : f.yearFrom
            ? `Exam ${f.yearFrom} or later`
            : `Exam ${f.yearTo} or earlier`,
      { yearFrom: null, yearTo: null },
    ]);
  if (f.addedWithinDays)
    out.push([
      `Added in the last ${fmt.plural(f.addedWithinDays, 'day')}`,
      { addedWithinDays: null },
    ]);
  if (f.accession)
    out.push([
      f.accession === 'with' ? 'Has an accession number' : 'No accession number',
      { accession: null },
    ]);
  f.scanTerms.forEach((v) =>
    out.push([`Scan type contains “${v}”`, { scanTerms: f.scanTerms.filter((x) => x !== v) }]),
  );
  return out;
}
export const describeFilter = (f: Partial<Filter>, ctx: Ctx) =>
  applied({ ...EMPTY_FILTER, ...f }, ctx).map(([l]) => l);

function FacetTitle({ title, n }: { title: string; n: number }) {
  return (
    <summary>
      <span>{title}</span>
      {n > 0 && (
        <span
          className="pill t-indigo"
          style={{ padding: '0 7px', textTransform: 'none', letterSpacing: 0 }}
        >
          {n}
        </span>
      )}
    </summary>
  );
}

function Facet({
  title,
  values,
  on,
  toggle,
  more,
}: {
  title: string;
  values: FacetValue[];
  on: Set<string>;
  toggle: (key: string) => void;
  more?: number;
}) {
  const [all, setAll] = useState(false);
  const [q, setQ] = useState('');
  const s = q.trim().toLowerCase();
  const list = values.filter(
    ([k, label]) =>
      !s ||
      String(label || k)
        .toLowerCase()
        .includes(s),
  );
  const shown = all || s ? list : list.slice(0, more || 8);
  return (
    <details className="facet" open={wide()}>
      <FacetTitle title={title} n={on.size} />
      <div className="facet-b">
        {values.length > 12 && (
          <div className="field" style={{ margin: '2px 0 6px', padding: '4px 8px' }}>
            <Icon name="search" size={14} />
            <input
              aria-label={`Filter ${title}`}
              placeholder={`Filter ${values.length}…`}
              value={q}
              onChange={(ev) => setQ(ev.target.value)}
            />
          </div>
        )}
        {shown.map(([k, label, n, extra]) => (
          <button
            key={k}
            className={`fv${on.has(k) ? ' on' : ''}`}
            aria-pressed={on.has(k)}
            disabled={!n && !on.has(k)}
            onClick={() => toggle(k)}
          >
            <span className="bx">{on.has(k) && <Icon name="check" size={11} />}</span>
            <span className="trunc">{label || k}</span>
            {extra}
            <span className="n">{fmt.num(n || 0)}</span>
          </button>
        ))}
        {!all && !s && list.length > shown.length && (
          <button
            className="link"
            style={{ fontSize: '13px', padding: '4px 6px' }}
            onClick={() => setAll(true)}
          >
            {'Show all '}
            {fmt.num(list.length)}
          </button>
        )}
        {!values.length && (
          <span className="muted" style={{ fontSize: '13px', padding: '4px 6px' }}>
            None recorded.
          </span>
        )}
      </div>
    </details>
  );
}

function SortTh({
  col,
  sort,
  setSort,
  children,
}: {
  col: SortCol;
  sort: [SortCol, number];
  setSort: (sort: [SortCol, number]) => void;
  children: ReactNode;
}) {
  const on = sort[0] === col;
  return (
    <th aria-sort={on ? (sort[1] > 0 ? 'ascending' : 'descending') : 'none'}>
      <button onClick={() => setSort([col, on ? -sort[1] : col === 'date' ? -1 : 1])}>
        {children}
        {on && <span style={{ fontSize: '10px' }}>{sort[1] > 0 ? '▲' : '▼'}</span>}
      </button>
    </th>
  );
}

export function Find({ ctx }: { ctx: Ctx }) {
  const { route, api } = ctx;
  const projects = ctx.index!.projects;
  const sessions = ctx.index!.sessions!;
  const firstAsk = route.ask && !route.filter ? route.ask.trim() : '';
  const [f, setF] = useState<Filter>(() => {
    const saved = { ...EMPTY_FILTER, ...(route.filter || {}) };
    return {
      ...saved,
      projects: [...new Set(saved.projects.map((id) => shownProject(id, projects)))],
    };
  });
  const [ask, setAsk] = useState(route.ask || '');
  const [reading, setReading] = useState<Reading | null>(() =>
    firstAsk.length >= 2 ? { ask: firstAsk, loading: true } : null,
  );
  const [scanDone, setScanDone] = useState<{ key: string; value: ScanMatch } | null>(null);
  const [term, setTerm] = useState('');
  const [text, setText] = useState('');
  const typed = useDeferredValue(text);
  const [sort, setSort] = useState<[SortCol, number]>(['date', -1]);
  const [limit, setLimit] = useState(100);
  const [saving, setSaving] = useState(false);
  const asked = useRef(false);

  const update = (patch: Partial<Filter>) => {
    const next = { ...f, ...patch };
    setF(next);
    setLimit(100);
    ctx.nav({ view: 'find', ask: reading?.ask, filter: next }, true);
  };
  const read = (q: string) =>
    api.interpret(q).then(
      ({ filter, model }) => {
        const { unmapped, ...rest } = filter;
        const next = {
          ...EMPTY_FILTER,
          ...rest,
          projects: rest.projects?.length ? rest.projects : f.projects,
        };
        setF(next);
        setLimit(100);
        setReading({ ask: q, model, unmapped: unmapped || [], empty: !applied(next, ctx).length });
        ctx.nav({ view: 'find', ask: q, filter: next }, true);
      },
      (error: unknown) => setReading({ ask: q, error }),
    );
  const interpret = (raw: string) => {
    const q = raw.trim();
    if (q.length < 2) return;
    setReading({ ask: q, loading: true });
    read(q);
  };
  useEffect(() => {
    if (!asked.current && firstAsk.length >= 2) {
      asked.current = true;
      read(firstAsk);
    }
    // The request in the address is read once, when the page opens.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const scanKey = JSON.stringify(f.scanTerms);
  useEffect(() => {
    const terms = JSON.parse(scanKey) as string[];
    if (!terms.length) return;
    let live = true;
    api.scanMatches(terms).then(
      (sessions) => live && setScanDone({ key: scanKey, value: { sessions } }),
      (error: unknown) => live && setScanDone({ key: scanKey, value: { error } }),
    );
    return () => {
      live = false;
    };
  }, [api, scanKey]);
  const scan: ScanMatch | null = !f.scanTerms.length
    ? null
    : scanDone?.key === scanKey
      ? scanDone.value
      : { loading: true };
  // Until XNAT answers, or when it fails, a scan type word matches no session.
  const matched = !scan ? null : scan.sessions || NO_SESSIONS;

  const sorted = useMemo(
    () => sortedBy(sessions, (x) => String(x[sort[0]] || ''), sort[1]),
    [sessions, sort],
  );
  const results = useMemo(() => {
    const ok = matcher(f, projects, matched);
    const s = typed.trim().toLowerCase();
    return sorted.filter(
      (x) =>
        ok(x) &&
        (!s ||
          x.label.toLowerCase().includes(s) ||
          (x.subjectLabel || '').toLowerCase().includes(s) ||
          (x.accession || '').toLowerCase().includes(s)),
    );
  }, [sorted, projects, f, matched, typed]);

  const facets = useMemo(() => {
    const base = (skip: string) => sessions.filter(matcher(f, projects, matched, skip));
    const role = projectRoles(projects);
    const proj = count(base('projects'), (s) => s.project);
    const roles = count(base('roles'), (s) => role.get(xnatProject(s)));
    const mods = count(base('modalities'), (s) => s.modality);
    const yrs = count(base('years'), yearOf);
    return {
      projects: projects
        .filter((p) => p.role !== 'none')
        .map(
          (p): FacetValue => [
            p.id,
            p.name,
            proj.get(p.id) || 0,
            p.name !== p.id ? (
              <span className="mono muted" style={{ fontSize: '11.5px' }}>
                {p.id}
              </span>
            ) : null,
          ],
        )
        .sort((a, b) => b[2] - a[2] || a[1].localeCompare(b[1])),
      roles: (['owner', 'member', 'collaborator'] as const).map(
        (r): FacetValue => [r, ROLE[r].label, roles.get(r) || 0],
      ),
      modalities: [...mods].sort((a, b) => b[1] - a[1]).map(([m, n]): FacetValue => [m, m, n]),
      years: [...yrs]
        .sort((a, b) => b[0].localeCompare(a[0]))
        .map(([y, n]): FacetValue => [y, y, n]),
    };
  }, [sessions, projects, f, matched]);

  const toggle = (key: ListKey) => (v: string) => {
    const patch: Partial<Filter> = {};
    patch[key] = f[key].includes(v) ? f[key].filter((x) => x !== v) : [...f[key], v];
    update(patch);
  };
  const pickYear = (year: string) => {
    const y = +year;
    if (f.yearFrom === y && f.yearTo === y) return update({ yearFrom: null, yearTo: null });
    if (!f.yearFrom && !f.yearTo) return update({ yearFrom: y, yearTo: y });
    update({ yearFrom: Math.min(y, f.yearFrom || y), yearTo: Math.max(y, f.yearTo || y) });
  };
  const inYears = new Set(
    facets.years
      .filter(
        ([y]) =>
          (f.yearFrom || f.yearTo) &&
          (!f.yearFrom || +y >= f.yearFrom) &&
          (!f.yearTo || +y <= f.yearTo),
      )
      .map(([y]) => y),
  );
  const addTerm = (ev: FormEvent) => {
    ev.preventDefault();
    // Letters, digits and . _ / + - only, as the scan search takes them: "T2*" becomes "t2".
    const t = term
      .toLowerCase()
      .replace(/[^a-z0-9 ._/+-]+/g, ' ')
      .replace(/\s+/g, ' ')
      .trim()
      .replace(/^[^a-z0-9]+/, '')
      .slice(0, 40);
    if (t && !f.scanTerms.includes(t) && f.scanTerms.length < 5)
      update({ scanTerms: [...f.scanTerms, t] });
    setTerm('');
  };
  const chips = applied(f, ctx);
  const projectsHit = useMemo(() => new Set(results.map((r) => r.project)).size, [results]);
  const selHere = useMemo(
    () => results.filter((r) => ctx.sel.has(r.id)).length,
    [results, ctx.sel],
  );
  const allSel =
    results.length > 0 &&
    selHere === Math.min(results.length, limit) &&
    results.slice(0, limit).every((r) => ctx.sel.has(r.id));
  const pname = (id: string) => projects.find((p) => p.id === id)?.name ?? id;
  const examples =
    api.mode === 'sample'
      ? ['CT exams from 2025', 'MRI in projects I own', 'MRI with a DWI scan']
      : ['CT exams from last year', 'Sessions added in the last 30 days'].concat([
          'MRI with a T1 scan',
        ]);

  return (
    <div className="wrap" style={{ gap: '20px' }}>
      <form
        className="ask"
        onSubmit={(ev) => {
          ev.preventDefault();
          interpret(ask);
        }}
        role="search"
      >
        <Icon name="search" size={18} />
        <label className="sr" htmlFor="ask-q">
          Describe the sessions you need
        </label>
        <input
          id="ask-q"
          value={ask}
          onChange={(ev) => setAsk(ev.target.value)}
          placeholder={`For example: ${examples[0].toLowerCase()}`}
          autoComplete="off"
        />
        <button className="btn primary" disabled={ask.trim().length < 2 || !!reading?.loading}>
          {reading && reading.loading ? 'Reading…' : 'Find'}
        </button>
      </form>
      {!reading && !chips.length && (
        <div className="chips">
          <span className="muted" style={{ fontSize: '13px' }}>
            Try
          </span>
          {examples.map((e) => (
            <button
              key={e}
              className="chip"
              onClick={() => {
                setAsk(e);
                interpret(e);
              }}
            >
              {e}
            </button>
          ))}
        </div>
      )}
      {!!reading?.error && <Failed error={reading.error} />}
      {reading && !reading.loading && !reading.error && (
        <p className="muted" style={{ margin: '-8px 0 0', fontSize: '13px' }}>
          {reading.model ? (
            <>
              {'Read by '}
              <span className="mono">{reading.model}</span>
            </>
          ) : (
            'Read by keyword matching'
          )}
          {reading.empty
            ? '. No filters matched the request, so all sessions are shown.'
            : '. Check the filters below.'}
          {reading.unmapped && reading.unmapped.length > 0 && (
            <>
              {' Not used: '}
              {reading.unmapped.map((u, i) => (
                <span key={i}>
                  {i ? ', ' : ''}“{u}”
                </span>
              ))}
              .
            </>
          )}
        </p>
      )}
      {chips.length > 0 && (
        <div className="chips" aria-label="Filters in use">
          {chips.map(([label, patch]) => (
            <button
              key={label}
              className="chip on"
              onClick={() => update(patch)}
              aria-label={`Remove ${label}`}
            >
              {label}
              <Icon name="x" size={13} />
            </button>
          ))}
          <button
            className="link"
            style={{ fontSize: '13px' }}
            onClick={() => {
              setReading(null);
              update({ ...EMPTY_FILTER });
            }}
          >
            Clear all
          </button>
        </div>
      )}
      <div className="find-grid">
        <aside className="facets" aria-label="Filters">
          <Facet
            title="Project"
            values={facets.projects}
            on={new Set(f.projects)}
            toggle={toggle('projects')}
            more={6}
          />
          <Facet
            title="Your role"
            values={facets.roles}
            on={new Set(f.roles)}
            toggle={toggle('roles')}
          />
          <Facet
            title="Modality"
            values={facets.modalities}
            on={new Set(f.modalities)}
            toggle={toggle('modalities')}
          />
          <Facet title="Exam year" values={facets.years} on={inYears} toggle={pickYear} more={6} />
          <details className="facet" open={wide()}>
            <FacetTitle title="Scan type contains" n={f.scanTerms.length} />
            <div className="facet-b">
              {f.scanTerms.map((t) => (
                <button
                  key={t}
                  className="fv on"
                  aria-pressed
                  onClick={() => update({ scanTerms: f.scanTerms.filter((x) => x !== t) })}
                >
                  <span className="bx">
                    <Icon name="check" size={11} />
                  </span>
                  <span className="trunc">{t}</span>
                </button>
              ))}
              <form onSubmit={addTerm} className="field" style={{ padding: '4px 8px' }}>
                <Icon name="search" size={14} />
                <input
                  aria-label="Word a scan type should contain"
                  placeholder={
                    f.scanTerms.length ? 'Another word, then Enter' : 'A word, then Enter'
                  }
                  value={term}
                  onChange={(ev) => setTerm(ev.target.value)}
                />
              </form>
              <p
                className="muted"
                style={{ fontSize: '12.5px', margin: '6px 4px 0', lineHeight: 1.45 }}
              >
                {scan && scan.loading
                  ? 'Asking XNAT…'
                  : scan && scan.error
                    ? ''
                    : scan && scan.sessions
                      ? `${fmt.plural(scan.sessions.size, 'session')} with a matching scan.`
                      : "Matched against each scan's type, usually its series description."}
              </p>
              {!!scan?.error && (
                <div style={{ marginTop: '6px' }}>
                  <Failed error={scan.error} />
                </div>
              )}
            </div>
          </details>
          <details className="facet" open={wide()}>
            <summary>
              <span>Added</span>
            </summary>
            <div className="facet-b chips" style={{ gap: '6px' }}>
              {ADDED.map(([d, l]) => (
                <button
                  key={d}
                  className={`chip${f.addedWithinDays === d ? ' on' : ''}`}
                  aria-pressed={f.addedWithinDays === d}
                  onClick={() => update({ addedWithinDays: f.addedWithinDays === d ? null : d })}
                >
                  {l}
                </button>
              ))}
            </div>
          </details>
          <details className="facet">
            <summary>
              <span>Accession number</span>
            </summary>
            <div className="facet-b chips" style={{ gap: '6px' }}>
              {(
                [
                  ['with', 'Has one'],
                  ['without', 'Missing'],
                ] as const
              ).map(([k, l]) => (
                <button
                  key={k}
                  className={`chip${f.accession === k ? ' on' : ''}`}
                  aria-pressed={f.accession === k}
                  onClick={() => update({ accession: f.accession === k ? null : k })}
                >
                  {l}
                </button>
              ))}
            </div>
          </details>
        </aside>
        <section className="sec" aria-label="Results" style={{ gap: '12px' }}>
          <div className="p-row">
            <div>
              <b className="num">{fmt.plural(results.length, 'session')}</b>{' '}
              <span className="muted">
                {results.length ? `in ${fmt.plural(projectsHit, 'project')}` : ''}
                {scan && scan.loading ? ' · checking scans…' : ''}
                {scan && scan.error ? ' · scan types could not be searched' : ''}
              </span>
            </div>
            <div className="actions">
              <div className="field" style={{ width: '220px', padding: '4px 10px' }}>
                <Icon name="search" size={14} />
                <input
                  aria-label="Filter results"
                  placeholder="Label, subject, accession"
                  value={text}
                  onChange={(ev) => setText(ev.target.value)}
                />
              </div>
              <button
                className="btn sm primary"
                disabled={!results.length || !!scan?.loading}
                onClick={() => setSaving(true)}
              >
                <Icon name="plus" />
                Add to worklist
              </button>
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
                      aria-label="Select the sessions shown"
                      checked={allSel}
                      onChange={() =>
                        ctx.toggleSel(
                          results.slice(0, limit).map((r) => r.id),
                          !allSel,
                        )
                      }
                    />
                  </th>
                  <SortTh col="label" sort={sort} setSort={setSort}>
                    Session
                  </SortTh>
                  <SortTh col="project" sort={sort} setSort={setSort}>
                    Project
                  </SortTh>
                  <SortTh col="modality" sort={sort} setSort={setSort}>
                    Modality
                  </SortTh>
                  <SortTh col="date" sort={sort} setSort={setSort}>
                    Exam date
                  </SortTh>
                  <th>Accession</th>
                </tr>
              </thead>
              <tbody>
                {results.slice(0, limit).map((r) => (
                  <tr
                    key={r.id}
                    className={`click${ctx.sel.has(r.id) ? ' sel' : ''}`}
                    onClick={() =>
                      ctx.nav({ project: r.project, subject: r.subjectId, session: r.id })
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
                    <td>
                      <div style={{ fontWeight: 600 }}>{r.label}</div>
                      <div className="muted" style={{ fontSize: '12.5px' }}>
                        {r.subjectLabel}
                      </div>
                    </td>
                    <td className="trunc" style={{ maxWidth: '200px' }}>
                      {pname(r.project)}
                    </td>
                    <td>
                      <Mod m={r.modality} />
                    </td>
                    <td className="num">{fmt.date(r.date)}</td>
                    <td className="mono muted">{r.accession || '—'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            {!results.length && (
              <div className="empty">
                <Tile tone="slate" icon="search" />
                <span>
                  {scan && scan.loading ? 'Asking XNAT…' : 'No session matches these filters.'}
                </span>
              </div>
            )}
          </div>
          {results.length > limit && (
            <button
              className="btn"
              style={{ alignSelf: 'flex-start' }}
              onClick={() => setLimit(limit + 400)}
            >
              Show more
            </button>
          )}
        </section>
      </div>
      {saving &&
        (() => {
          const picked = results.filter((r) => ctx.sel.has(r.id));
          return (
            <AddToWorklist
              ctx={ctx}
              ids={(picked.length ? picked : results).slice(0, 1000).map((r) => r.id)}
              results={results}
              ask={reading?.ask}
              filter={f}
              onClose={() => setSaving(false)}
            />
          );
        })()}
    </div>
  );
}
