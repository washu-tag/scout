import { ROLE, ROLE_ORDER, fmt, iso } from './format';
import type { FindRequest, Filter, Project, ProjectRole } from './types';

export const EMPTY_FILTER: Filter = {
  projects: [],
  roles: [],
  modalities: [],
  yearFrom: null,
  yearTo: null,
  addedWithinDays: null,
  accession: null,
  scanTerms: [],
};

const strings = (v: unknown) =>
  Array.isArray(v) ? v.filter((x): x is string => typeof x === 'string') : [];
const whole = (v: unknown) => (Number.isInteger(v) ? (v as number) : null);

/** A filter from outside the page, such as an address or a worklist: each field of the right type,
    the others empty. */
export function toFilter(v: unknown): Filter {
  const o = v && typeof v === 'object' && !Array.isArray(v) ? (v as Record<string, unknown>) : {};
  return {
    projects: strings(o.projects),
    roles: strings(o.roles).filter((r) => ROLE_ORDER.includes(r as ProjectRole)),
    modalities: strings(o.modalities),
    yearFrom: whole(o.yearFrom),
    yearTo: whole(o.yearTo),
    addedWithinDays: whole(o.addedWithinDays),
    accession: o.accession === 'with' || o.accession === 'without' ? o.accession : null,
    scanTerms: strings(o.scanTerms),
    ...(o.scanAll === true ? { scanAll: true } : {}),
    ...(typeof o.q === 'string' ? { q: o.q } : {}),
  };
}

type Chip = [label: string, patch: Partial<Filter>];

export const withoutScan = (f: Filter, v: string): Partial<Filter> => {
  const scanTerms = f.scanTerms.filter((x) => x !== v);
  return scanTerms.length > 1 ? { scanTerms } : { scanTerms, scanAll: undefined };
};

// One line per applied filter, so the request's reading can be checked and undone piece by piece.
export function applied(f: Filter, projects: Project[]) {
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
  f.scanTerms.forEach((v) => out.push([`Scan type contains “${v}”`, withoutScan(f, v)]));
  if (f.scanAll && f.scanTerms.length > 1) out.push(['All scan types', { scanAll: undefined }]);
  if (f.q?.trim())
    out.push([`Label, subject or accession contains “${f.q.trim()}”`, { q: undefined }]);
  return out;
}
/** A filter from outside the page as words, one per part. */
export const describeFilter = (f: unknown, projects: Project[]) =>
  applied(toFilter(f), projects).map(([l]) => l);

/** Some filter is set, so Find has something to search for. */
export const hasCriteria = (f: Filter) =>
  !!(
    f.projects.length ||
    f.roles.length ||
    f.modalities.length ||
    f.yearFrom ||
    f.yearTo ||
    f.addedWithinDays ||
    f.accession ||
    f.scanTerms.length ||
    f.q?.trim()
  );

/** The search Find sends for a filter, in XNAT project IDs; null when the roles leave no project. */
export function findRequest(f: Filter, projects: Project[]): FindRequest | null {
  const xnatIds = (id: string) =>
    projects.find((p) => p.id === id)?.parts?.map((x) => x.id) ?? [id];
  let ids = [...new Set(f.projects.flatMap(xnatIds))];
  if (f.roles.length) {
    const held = new Set(
      projects
        .flatMap((p) => (p.parts ? p.parts : [p]))
        .filter((p) => f.roles.includes(p.role))
        .map((p) => p.id),
    );
    ids = ids.length ? ids.filter((id) => held.has(id)) : [...held];
    if (!ids.length) return null;
  }
  const req: FindRequest = {};
  if (ids.length) req.projects = ids;
  if (f.modalities.length) req.modalities = f.modalities;
  if (f.yearFrom) req.from = `${f.yearFrom}-01-01`;
  if (f.yearTo) req.to = `${f.yearTo}-12-31`;
  if (f.q?.trim()) req.q = f.q.trim();
  if (f.accession) req.accession = f.accession === 'with' ? 'present' : 'missing';
  if (f.scanTerms.length) req.scan = f.scanTerms;
  if (f.scanAll && f.scanTerms.length > 1) req.scanAll = true;
  if (f.addedWithinDays) {
    const t = new Date();
    t.setDate(t.getDate() - f.addedWithinDays);
    req.addedSince = iso(t);
  }
  return req;
}
