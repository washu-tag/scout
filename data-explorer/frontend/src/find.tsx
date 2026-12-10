import { useEffect, useMemo, useRef, useState } from 'react';
import type { FormEvent, ReactNode } from 'react';
import { Meters, Years, modColor } from './charts';
import type { Ctx } from './ctx';
import { EMPTY_FILTER, findRequest, hasCriteria } from './filters';
import { ROLE, fmt, iso } from './format';
import { ApiError } from './http';
import { shownProject } from './inactive';
import type {
  Api,
  Dir,
  Filter,
  FindRequest,
  Found,
  Project,
  ProjectRole,
  SessionPage,
  SessionSort,
} from './types';
import { Failed, Icon, Mod, Pager, Skeleton, Tile, projectTotal, useSlow } from './ui';
import { AddToWorklist } from './worklists';

/* Finding sessions across every project. Find starts from nothing and shows results only once a
 filter is set, so every search is a narrow one XNAT can answer quickly. A request in plain words
 becomes ordinary filters, which stay the source of truth: each can be seen, changed or removed. */

type Chip = [label: string, patch: Partial<Filter>];
type ListKey = 'projects' | 'modalities' | 'roles';
const ROLES = ['owner', 'member', 'collaborator'] as const;

interface Reading {
  ask: string;
  loading?: boolean;
  model?: string | null;
  unmapped?: string[];
  empty?: boolean;
  error?: unknown;
}

const PAGE = 50;
const SELECT_MAX = 1000;
const MODALITIES = ['MR', 'CT', 'PT', 'US', 'XA', 'CR', 'DX'];
const ADDED: [number, string][] = [
  [7, 'Last 7 days'],
  [30, 'Last 30 days'],
  [90, 'Last 90 days'],
];
const THIS_YEAR = new Date().getFullYear();
const YEARS: [string, Partial<Filter>][] = [
  ['This year', { yearFrom: THIS_YEAR, yearTo: THIS_YEAR }],
  ['Last year', { yearFrom: THIS_YEAR - 1, yearTo: THIS_YEAR - 1 }],
  ['Last 5 years', { yearFrom: THIS_YEAR - 4, yearTo: null }],
];

/* ---------- recent searches, kept in this browser ---------- */
const FINDS_KEY = 'scout-data-explorer-finds';
interface SavedFind {
  filter: Partial<Filter>;
  ask?: string;
  at: number;
}
function readFinds(): SavedFind[] {
  try {
    const v: unknown = JSON.parse(localStorage.getItem(FINDS_KEY) || '[]');
    return Array.isArray(v) ? v : [];
  } catch {
    return [];
  }
}
// A filter changed within a minute of the last one refines that search rather than starting another.
function rememberFind(f: Filter, ask?: string) {
  if (!hasCriteria(f)) return;
  const filter = Object.fromEntries(
    Object.entries(f).filter(([k, v]) => k !== 'unmapped' && (Array.isArray(v) ? v.length : v)),
  );
  const key = JSON.stringify(filter);
  try {
    const [last, ...rest] = readFinds();
    const kept = last && Date.now() - last.at < 60_000 ? rest : [last, ...rest].filter(Boolean);
    const list = [
      { filter, ask, at: Date.now() },
      ...kept.filter((x) => JSON.stringify(x.filter) !== key),
    ].slice(0, 6);
    localStorage.setItem(FINDS_KEY, JSON.stringify(list));
  } catch {
    // Storage blocked.
  }
}

// One line per applied filter, so the request's reading can be checked and undone piece by piece.
function applied(f: Filter, projects: Project[]) {
  const name = (id: string) => projects.find((p) => p.id === id)?.name ?? id;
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
  if (f.q?.trim())
    out.push([`Label, subject or accession contains “${f.q.trim()}”`, { q: undefined }]);
  return out;
}
export const describeFilter = (f: Partial<Filter>, ctx: Ctx) =>
  applied({ ...EMPTY_FILTER, ...f }, ctx.projects).map(([l]) => l);

/* ---------- the search, kept on the server and paged from there ---------- */
interface Search {
  token: string;
  total: number;
  facets: Found['facets'];
}
type Result = { at: string; search: Search; page: SessionPage } | { at: string; error: Error };

/** Builds XNAT's search when the request changes and pages it; an expired one is built again. */
function useFind(
  api: Api,
  req: FindRequest | null | undefined,
  sort: [SessionSort, Dir],
  page: number,
) {
  const key = JSON.stringify(req ?? null);
  const at = `${key}|${sort[0]}|${sort[1]}|${page}`;
  const searches = useRef(new Map<string, Search>());
  const [result, setResult] = useState<Result | null>(null);
  const build = async (k: string, s: [SessionSort, Dir]) => {
    const body = JSON.parse(k) as FindRequest;
    const found = await api.find({ ...body, sort: s[0], dir: s[1], size: PAGE });
    const search = { token: found.token, total: found.total, facets: found.facets };
    searches.current.set(k, search);
    return { search, first: found as SessionPage };
  };
  const [by, dir] = sort;
  useEffect(() => {
    if (key === 'null') return undefined;
    let live = true;
    const load = async () => {
      const kept = searches.current.get(key);
      if (!kept) {
        const b = await build(key, [by, dir]);
        return {
          search: b.search,
          page: page === 1 ? b.first : await api.findPage(b.search.token, page, by, dir),
        };
      }
      try {
        return { search: kept, page: await api.findPage(kept.token, page, by, dir) };
      } catch (e) {
        if (!(e instanceof ApiError && e.status === 410)) throw e;
        const b = await build(key, [by, dir]);
        return {
          search: b.search,
          page: page === 1 ? b.first : await api.findPage(b.search.token, page, by, dir),
        };
      }
    };
    load().then(
      (r) => live && setResult({ at, ...r }),
      (error: Error) => live && setResult({ at, error }),
    );
    return () => {
      live = false;
    };
    // The request and order are in ``key`` and ``at``; ``build`` is the same work every time.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [api, at]);
  /** Every matching session's ID, up to ``SELECT_MAX``, in the search's own order. */
  const ids = async () => {
    const kept = searches.current.get(key);
    const token = kept ? kept.token : (await build(key, sort)).search.token;
    try {
      return await api.findIds(token, SELECT_MAX);
    } catch (e) {
      if (!(e instanceof ApiError && e.status === 410)) throw e;
      return api.findIds((await build(key, sort)).search.token, SELECT_MAX);
    }
  };
  const now = result && result.at === at ? result : null;
  const shown = key !== 'null' && result && 'page' in result ? result : null;
  return {
    search: shown && shown.at.startsWith(key + '|') ? shown.search : null,
    page: shown ? shown.page : null,
    stale: !!shown && shown.at !== at,
    loading: key !== 'null' && !now,
    error: now && 'error' in now ? now.error : null,
    ids,
  };
}

/* ---------- pieces ---------- */
function SortTh({
  col,
  sort,
  setSort,
  children,
}: {
  col: SessionSort;
  sort: [SessionSort, Dir];
  setSort: (sort: [SessionSort, Dir]) => void;
  children: ReactNode;
}) {
  const on = sort[0] === col;
  const first: Dir = col === 'date' || col === 'inserted' ? 'desc' : 'asc';
  return (
    <th aria-sort={on ? (sort[1] === 'asc' ? 'ascending' : 'descending') : 'none'}>
      <button onClick={() => setSort([col, on ? (sort[1] === 'asc' ? 'desc' : 'asc') : first])}>
        {children}
        {on && <span style={{ fontSize: '10px' }}>{sort[1] === 'asc' ? '▲' : '▼'}</span>}
      </button>
    </th>
  );
}

function ProjectPicker({
  ctx,
  chosen,
  onPick,
  placeholder = 'Add a project…',
}: {
  ctx: Ctx;
  chosen: string[];
  onPick: (id: string) => void;
  placeholder?: string;
}) {
  const [q, setQ] = useState('');
  const s = q.trim().toLowerCase();
  const list = s
    ? ctx.projects
        .filter(
          (p) =>
            p.role !== 'none' &&
            !chosen.includes(p.id) &&
            (p.id.toLowerCase().includes(s) || p.name.toLowerCase().includes(s)),
        )
        .slice(0, 8)
    : [];
  return (
    <div className="picker">
      <div className="field">
        <Icon name="search" size={14} />
        <input
          aria-label="Find a project to search in"
          placeholder={placeholder}
          value={q}
          onChange={(ev) => setQ(ev.target.value)}
        />
      </div>
      {s && (
        <div className="picker-list" role="listbox" aria-label="Projects">
          {list.map((p) => {
            const n = projectTotal(p, ctx.counts);
            return (
              <button
                key={p.id}
                role="option"
                aria-selected={false}
                className="fv"
                onClick={() => {
                  onPick(p.id);
                  setQ('');
                }}
              >
                <span className="trunc">{p.name}</span>
                {n != null && <span className="n">{fmt.num(n)}</span>}
              </button>
            );
          })}
          {!list.length && <span className="muted picker-none">No project matches.</span>}
        </div>
      )}
    </div>
  );
}

function ScanWords({ f, update }: { f: Filter; update: (patch: Partial<Filter>) => void }) {
  const [term, setTerm] = useState('');
  const add = (ev: FormEvent) => {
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
  return (
    <form onSubmit={add} className="field">
      <Icon name="scan" size={14} />
      <input
        aria-label="Word a scan type should contain"
        placeholder={f.scanTerms.length ? 'Another word, then Enter' : 'T1, DWI, FLAIR…'}
        value={term}
        onChange={(ev) => setTerm(ev.target.value)}
      />
    </form>
  );
}

/* ---------- the page ---------- */
export function Find({ ctx }: { ctx: Ctx }) {
  const { route, api, projects } = ctx;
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
  const [text, setText] = useState(f.q || '');
  const typing = useRef(0);
  const [sort, setSort] = useState<[SessionSort, Dir]>(['date', 'desc']);
  const [saving, setSaving] = useState<{ ids: string[]; total: number } | null>(null);
  const [busy, setBusy] = useState(false);
  const [finds, setFinds] = useState(readFinds);
  const asked = useRef(false);

  const req = useMemo(() => (hasCriteria(f) ? findRequest(f, projects) : undefined), [f, projects]);
  const reqKey = JSON.stringify(req ?? null) + sort.join();
  const [paged, setPaged] = useState({ key: reqKey, page: 1 });
  const page = paged.key === reqKey ? paged.page : 1;
  const found = useFind(api, req, sort, page);
  const empty = !hasCriteria(f);
  const [picked, setPicked] = useState('');
  const site = useMemo(() => {
    const n: Record<string, number> = { MR: 0, CT: 0, PT: 0 };
    for (const p of projects)
      if (p.role !== 'none')
        for (const id of p.parts ? p.parts.map((x) => x.id) : [p.id]) {
          const c = ctx.counts?.[id];
          if (c) {
            n.MR += c.MR;
            n.CT += c.CT;
            n.PT += c.PET;
          }
        }
    return ctx.counts ? n : null;
  }, [projects, ctx.counts]);
  const slow = useSlow(found.loading && !found.page ? reqKey : null, 1200);

  const update = (patch: Partial<Filter>, q?: string) => {
    const next = { ...f, ...patch };
    setF(next);
    rememberFind(next, q ?? reading?.ask);
    if (!hasCriteria(next)) setFinds(readFinds());
    ctx.nav({ view: 'find', ask: q ?? reading?.ask, filter: next }, true);
  };
  const read = (q: string) =>
    api.interpret(q).then(
      ({ filter, model }) => {
        const { unmapped, ...rest } = filter;
        const next: Filter = {
          ...EMPTY_FILTER,
          ...rest,
          projects: rest.projects?.length ? rest.projects : f.projects,
          q: f.q,
        };
        setF(next);
        setReading({
          ask: q,
          model,
          unmapped: unmapped || [],
          empty: !applied(next, projects).length,
        });
        rememberFind(next, q);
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
  useEffect(() => () => clearTimeout(typing.current), []);

  const toggle = (key: ListKey) => (v: string) =>
    update({ [key]: f[key].includes(v) ? f[key].filter((x) => x !== v) : [...f[key], v] });
  const pickYear = (year: string) => {
    const y = +year;
    if (f.yearFrom === y && f.yearTo === y) return update({ yearFrom: null, yearTo: null });
    if (!f.yearFrom && !f.yearTo) return update({ yearFrom: y, yearTo: y });
    update({ yearFrom: Math.min(y, f.yearFrom || y), yearTo: Math.max(y, f.yearTo || y) });
  };
  const inYears = (y: string) =>
    !!(f.yearFrom || f.yearTo) &&
    (!f.yearFrom || +y >= f.yearFrom) &&
    (!f.yearTo || +y <= f.yearTo);
  const keyword = (v: string) => {
    setText(v);
    clearTimeout(typing.current);
    typing.current = window.setTimeout(() => update({ q: v.trim() || undefined }), 400);
  };
  const clear = () => {
    clearTimeout(typing.current);
    setText('');
    setReading(null);
    setAsk('');
    setF({ ...EMPTY_FILTER });
    setFinds(readFinds());
    ctx.nav({ view: 'find' }, true);
  };
  const chips = applied(f, projects);
  const searching = !!req;
  const none = hasCriteria(f) && req === null;
  const rows = found.page?.rows || [];
  const total = none ? 0 : (found.search?.total ?? found.page?.total ?? 0);
  const ids = rows.map((r) => r.id);
  const pageSel = ids.length > 0 && ids.every((id) => ctx.sel.has(id));
  const pname = (id: string) => projects.find((p) => p.id === id)?.name ?? id;
  const examples =
    api.mode === 'sample'
      ? ['CT exams from 2025', 'MRI in projects I own', 'MRI with a DWI scan']
      : ['CT exams from last year', 'Sessions added in the last 30 days', 'MRI with a T1 scan'];
  const allIds = async () => {
    setBusy(true);
    try {
      return await found.ids();
    } catch (e) {
      ctx.toast((e as Error).message);
      return null;
    } finally {
      setBusy(false);
    }
  };
  const selectAll = async () => {
    const got = await allIds();
    if (!got) return;
    ctx.toggleSel(got, true);
    setPicked(reqKey);
    ctx.toast(
      total > SELECT_MAX
        ? `Selected the first ${fmt.num(SELECT_MAX)} of ${fmt.num(total)} sessions.`
        : `Selected all ${fmt.plural(got.length, 'session')}.`,
    );
  };
  const saveAll = async () => {
    const got = await allIds();
    if (got) setSaving({ ids: got, total });
  };
  const facets = found.search?.facets;
  const projectFacet = useMemo(() => {
    const n = new Map<string, number>();
    for (const x of facets?.project || []) {
      const id = shownProject(x.value, projects);
      n.set(id, (n.get(id) || 0) + x.count);
    }
    return [...n].sort((a, b) => b[1] - a[1]);
  }, [facets, projects]);
  const [allProjects, setAllProjects] = useState(false);
  const mods = facets?.modality || [];
  const otherMods = f.modalities.length ? MODALITIES.filter((m) => !f.modalities.includes(m)) : [];

  const askBox = (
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
        placeholder={`Describe what you need, for example: ${examples[0].toLowerCase()}`}
        autoComplete="off"
      />
      <button className="btn primary" disabled={ask.trim().length < 2 || !!reading?.loading}>
        {reading && reading.loading ? 'Reading…' : 'Find'}
      </button>
    </form>
  );
  const readingNote = (
    <>
      {!!reading?.error && <Failed error={reading.error} />}
      {reading && !reading.loading && !reading.error && (
        <p className="muted find-read">
          {reading.model ? (
            <>
              {'Read by '}
              <span className="mono">{reading.model}</span>
            </>
          ) : (
            'Read by keyword matching'
          )}
          {reading.empty
            ? '. Nothing in it matched a filter: name a modality, a year, a project or a scan type.'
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
    </>
  );

  if (empty)
    return (
      <div className="wrap find-start">
        <header className="find-hero">
          <h1 className="h1">Find sessions</h1>
          <p className="lede">
            {'Search across '}
            {fmt.plural(projects.filter((p) => p.role !== 'none').length, 'project')}
            {' you can open. Describe what you need, or start from a filter below.'}
          </p>
          {askBox}
          {readingNote}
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
        </header>
        <div className="starts">
          <section className="panel start" aria-label="Modality">
            <h3>Modality</h3>
            <div className="chips">
              {MODALITIES.map((m) => (
                <button key={m} className="chip" onClick={() => update({ modalities: [m] })}>
                  <i className="chip-dot" style={{ background: modColor(m) }} aria-hidden="true" />
                  {m}
                  {site?.[m] ? <span className="n num">{fmt.num(site[m])}</span> : null}
                </button>
              ))}
            </div>
          </section>
          <section className="panel start" aria-label="Exam date">
            <h3>Exam date</h3>
            <div className="chips">
              {YEARS.map(([l, patch]) => (
                <button key={l} className="chip" onClick={() => update(patch)}>
                  {l}
                </button>
              ))}
            </div>
            <h3>Added to XNAT</h3>
            <div className="chips">
              {ADDED.map(([d, l]) => (
                <button key={d} className="chip" onClick={() => update({ addedWithinDays: d })}>
                  {l}
                </button>
              ))}
            </div>
          </section>
          <section className="panel start" aria-label="Projects">
            <h3>Projects</h3>
            <div className="chips">
              {[...projects]
                .filter((p) => p.role !== 'none')
                .sort(
                  (a, b) => (projectTotal(b, ctx.counts) ?? 0) - (projectTotal(a, ctx.counts) ?? 0),
                )
                .slice(0, 5)
                .map((p) => (
                  <button key={p.id} className="chip" onClick={() => update({ projects: [p.id] })}>
                    <span className="trunc" style={{ maxWidth: '22ch' }}>
                      {p.name}
                    </span>
                    {projectTotal(p, ctx.counts) ? (
                      <span className="n num">{fmt.num(projectTotal(p, ctx.counts))}</span>
                    ) : null}
                  </button>
                ))}
            </div>
            <ProjectPicker
              ctx={ctx}
              chosen={[]}
              onPick={(id) => update({ projects: [id] })}
              placeholder="Another project…"
            />
            <h3>Your role</h3>
            <div className="chips">
              {ROLES.map((r) => (
                <button key={r} className="chip" onClick={() => update({ roles: [r] })}>
                  {ROLE[r].label}
                </button>
              ))}
            </div>
          </section>
          <section className="panel start" aria-label="Scan type">
            <h3>Scan type contains</h3>
            <ScanWords f={f} update={update} />
            <p className="muted start-note">
              Matched against each scan's type, usually its series description.
            </p>
            <h3>Label, subject or accession</h3>
            <div className="field">
              <Icon name="search" size={14} />
              <input
                aria-label="Label, subject or accession number"
                placeholder="Part of a label"
                value={text}
                onChange={(ev) => keyword(ev.target.value)}
              />
            </div>
          </section>
        </div>
        {finds.length > 0 && (
          <section className="sec" aria-label="Recent searches">
            <div className="sec-h">
              <div>
                <h2>Recent searches</h2>
                <span className="sub">Kept in this browser</span>
              </div>
              <button
                className="link"
                onClick={() => {
                  try {
                    localStorage.removeItem(FINDS_KEY);
                  } catch {
                    // Storage blocked.
                  }
                  setFinds([]);
                }}
              >
                Forget them
              </button>
            </div>
            <div className="recent-finds">
              {finds.map((x) => {
                const g = { ...EMPTY_FILTER, ...x.filter };
                return (
                  <button
                    key={x.at}
                    className="row"
                    onClick={() => {
                      setF(g);
                      setText(g.q || '');
                      if (x.ask) setAsk(x.ask);
                      ctx.nav({ view: 'find', ask: x.ask, filter: g }, true);
                    }}
                  >
                    <Tile tone="violet" icon="filter" />
                    <span className="row-main">
                      <span className="row-l1">
                        <span className="trunc">
                          {x.ask ||
                            applied(g, projects)
                              .map(([l]) => l)
                              .join(' · ')}
                        </span>
                      </span>
                      {x.ask && (
                        <span className="row-l2 trunc">
                          {applied(g, projects)
                            .map(([l]) => l)
                            .join(' · ')}
                        </span>
                      )}
                    </span>
                    <span className="row-when">{fmt.rel(iso(new Date(x.at)))}</span>
                  </button>
                );
              })}
            </div>
          </section>
        )}
      </div>
    );

  return (
    <div className="wrap" style={{ gap: '20px' }}>
      {askBox}
      {readingNote}
      <div className="chips" aria-label="Filters in use">
        {chips.map(([label, patch]) => (
          <button
            key={label}
            className="chip on"
            onClick={() => {
              if ('q' in patch) setText('');
              update(patch);
            }}
            aria-label={`Remove ${label}`}
          >
            {label}
            <Icon name="x" size={13} />
          </button>
        ))}
        <button className="link" style={{ fontSize: '13px' }} onClick={clear}>
          Clear all
        </button>
      </div>
      <div className="find-grid">
        <aside className="facets" aria-label="Filters">
          <section className="facet">
            <h3 className="facet-h">Modality</h3>
            {facets && mods.length > 0 && (
              <Meters
                stack
                label="Modality"
                total={total}
                onPick={toggle('modalities')}
                items={[...mods]
                  .sort((a, b) => b.count - a.count)
                  .map((m) => ({
                    key: m.value,
                    label: m.value,
                    value: m.count,
                    color: modColor(m.value),
                    on: f.modalities.includes(m.value),
                  }))}
              />
            )}
            {!facets && searching && <Skeleton rows={3} label="Counting" />}
            {otherMods.length > 0 && (
              <div className="chips add-chips" role="group" aria-label="Add a modality">
                {otherMods.map((m) => (
                  <button key={m} className="chip sm" onClick={() => toggle('modalities')(m)}>
                    <Icon name="plus" size={12} />
                    {m}
                  </button>
                ))}
              </div>
            )}
          </section>
          <section className="facet">
            <h3 className="facet-h">Exam year</h3>
            {facets && (
              <Years
                facets={facets.year}
                selected={inYears}
                onPick={pickYear}
                height={92}
                ticks={4}
                label="Exam year"
              />
            )}
            {!facets && searching && <Skeleton rows={2} label="Counting" />}
            <div className="chips add-chips">
              {YEARS.map(([l, patch]) => (
                <button key={l} className="chip sm" onClick={() => update(patch)}>
                  {l}
                </button>
              ))}
            </div>
          </section>
          <section className="facet">
            <h3 className="facet-h">Project</h3>
            {facets && projectFacet.length > 0 && (
              <Meters
                stack
                label="Project"
                total={total}
                onPick={toggle('projects')}
                items={(allProjects ? projectFacet : projectFacet.slice(0, 6)).map(([id, n]) => ({
                  key: id,
                  label: pname(id),
                  title: pname(id),
                  value: n,
                  color: 'var(--c-one)',
                  on: f.projects.includes(id),
                }))}
              />
            )}
            {!allProjects && projectFacet.length > 6 && (
              <button className="link facet-more" onClick={() => setAllProjects(true)}>
                {`Show all ${fmt.num(projectFacet.length)}`}
              </button>
            )}
            <ProjectPicker ctx={ctx} chosen={f.projects} onPick={toggle('projects')} />
          </section>
          <section className="facet">
            <h3 className="facet-h">Your role</h3>
            <div className="chips add-chips">
              {ROLES.map((r) => (
                <button
                  key={r}
                  className={`chip sm${f.roles.includes(r) ? ' on' : ''}`}
                  aria-pressed={f.roles.includes(r)}
                  onClick={() => toggle('roles')(r)}
                >
                  {ROLE[r].label}
                </button>
              ))}
            </div>
          </section>
          <section className="facet">
            <h3 className="facet-h">Scan type contains</h3>
            {f.scanTerms.length > 0 && (
              <div className="chips add-chips scan-chips">
                {f.scanTerms.map((t) => (
                  <button
                    key={t}
                    className="chip on sm"
                    aria-label={`Remove scan word ${t}`}
                    onClick={() => update({ scanTerms: f.scanTerms.filter((x) => x !== t) })}
                  >
                    {t}
                    <Icon name="x" size={12} />
                  </button>
                ))}
              </div>
            )}
            <ScanWords f={f} update={update} />
          </section>
          <section className="facet">
            <h3 className="facet-h">Added to XNAT</h3>
            <div className="chips add-chips">
              {ADDED.map(([d, l]) => (
                <button
                  key={d}
                  className={`chip sm${f.addedWithinDays === d ? ' on' : ''}`}
                  aria-pressed={f.addedWithinDays === d}
                  onClick={() => update({ addedWithinDays: f.addedWithinDays === d ? null : d })}
                >
                  {l}
                </button>
              ))}
            </div>
          </section>
          <section className="facet">
            <h3 className="facet-h">Accession number</h3>
            <div className="chips add-chips">
              {(
                [
                  ['with', 'Has one'],
                  ['without', 'Missing'],
                ] as const
              ).map(([k, l]) => (
                <button
                  key={k}
                  className={`chip sm${f.accession === k ? ' on' : ''}`}
                  aria-pressed={f.accession === k}
                  onClick={() => update({ accession: f.accession === k ? null : k })}
                >
                  {l}
                </button>
              ))}
            </div>
          </section>
        </aside>
        <section className="sec" aria-label="Results" style={{ gap: '12px' }}>
          <div className="p-row">
            <div>
              {found.page || none ? (
                <>
                  <b className="num">{fmt.plural(total, 'session')}</b>{' '}
                  <span className="muted">
                    {projectFacet.length > 1
                      ? `in ${fmt.plural(projectFacet.length, 'project')}`
                      : ''}
                  </span>
                </>
              ) : (
                <span className="muted">Searching XNAT…</span>
              )}
            </div>
            <div className="actions">
              <div className="field" style={{ width: '240px', padding: '4px 10px' }}>
                <Icon name="search" size={14} />
                <input
                  aria-label="Filter results"
                  placeholder="Label, subject, accession"
                  value={text}
                  onChange={(ev) => keyword(ev.target.value)}
                />
              </div>
              <button
                className="btn sm primary"
                disabled={!total || busy || found.loading}
                onClick={saveAll}
              >
                <Icon name="plus" />
                {total > SELECT_MAX
                  ? `Save the first ${fmt.num(SELECT_MAX)} as a worklist`
                  : 'Save as a worklist'}
              </button>
            </div>
          </div>
          {pageSel && total > ids.length && picked === reqKey && (
            <div className="note t-indigo sel-note">
              <Icon name="check" />
              <span>
                {total > SELECT_MAX
                  ? `The first ${fmt.num(SELECT_MAX)} of ${fmt.num(total)} matching sessions are selected.`
                  : `All ${fmt.plural(total, 'matching session')} are selected.`}
              </span>
            </div>
          )}
          {pageSel && total > ids.length && picked !== reqKey && (
            <div className="note t-indigo sel-note">
              <Icon name="check" />
              <span>
                {'The '}
                {fmt.plural(ids.length, 'session')}
                {' on this page are selected. '}
                <button className="link" disabled={busy} onClick={selectAll}>
                  {busy
                    ? 'Selecting…'
                    : total > SELECT_MAX
                      ? `Select the first ${fmt.num(SELECT_MAX)} of ${fmt.num(total)} matching`
                      : `Select all ${fmt.num(total)} matching`}
                </button>
              </span>
            </div>
          )}
          {found.error && <Failed error={found.error} />}
          <div className={`tbl${found.stale ? ' busy' : ''}`}>
            <table>
              <thead>
                <tr>
                  <th style={{ width: '1%' }}>
                    <input
                      type="checkbox"
                      className="check"
                      aria-label="Select the sessions on this page"
                      checked={pageSel}
                      disabled={!ids.length}
                      onChange={() => ctx.toggleSel(ids, !pageSel)}
                    />
                  </th>
                  <SortTh col="label" sort={sort} setSort={setSort}>
                    Session
                  </SortTh>
                  <th>Project</th>
                  <SortTh col="modality" sort={sort} setSort={setSort}>
                    Modality
                  </SortTh>
                  <SortTh col="date" sort={sort} setSort={setSort}>
                    Exam date
                  </SortTh>
                  <th>Accession</th>
                  <SortTh col="inserted" sort={sort} setSort={setSort}>
                    Added
                  </SortTh>
                </tr>
              </thead>
              <tbody>
                {rows.map((r) => (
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
                    <td className="muted">{fmt.rel(r.inserted)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            {!found.page && !found.error && !none && (
              <>
                {slow && (
                  <p className="reading" role="status">
                    <span className="spin sm" aria-hidden="true" />
                    Searching XNAT. A broad search or a scan type takes a few seconds…
                  </p>
                )}
                <Skeleton rows={8} label="Loading results" />
              </>
            )}
            {(none || (found.page && !rows.length && !found.loading)) && (
              <div className="empty">
                <Tile tone="slate" icon="search" />
                <span>
                  {none
                    ? 'You have no projects in that role.'
                    : 'No session matches these filters.'}
                </span>
              </div>
            )}
          </div>
          {found.page && total > 0 && (
            <Pager
              page={found.page.page}
              size={found.page.size || PAGE}
              total={total}
              onPage={(p) => setPaged({ key: reqKey, page: p })}
            />
          )}
        </section>
      </div>
      {saving && (
        <AddToWorklist
          ctx={ctx}
          ids={saving.ids}
          total={saving.total}
          ask={reading?.ask}
          filter={f}
          onClose={() => setSaving(null)}
        />
      )}
    </div>
  );
}
