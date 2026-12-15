import { ROLE, ROLE_ORDER, fmt, iso } from './format';
import type { FindRequest, Filter, Project, ProjectRole, Vocabulary } from './types';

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

/** The words a request can name: the projects, and the modalities when the site's are known. */
export const vocabulary = (projects: Project[], modalities?: string[]): Vocabulary => ({
  projects: projects.filter((p) => p.role !== 'none').map((p) => [p.id, p.name]),
  modalities: modalities || MOD_WORDS.map(([m]) => m),
});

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

// Words that name a modality in any case, then abbreviations that count only in capitals,
// since "us", "pt", "mr" and "mrs" are ordinary words too.
const MOD_WORDS: [string, RegExp, RegExp?][] = [
  ['CT', /\b(ct|cts|cat scans?)\b/],
  ['MR', /\b(mri|mris)\b/, /\bMRs?\b/],
  ['PT', /\bpet\b/, /\bPT\b/],
  ['US', /\bultrasounds?\b/, /\bUS\b/],
  ['XA', /\b(xa|angiograms?)\b/],
  ['CR', /\b(x-?rays?|radiographs?)\b/, /\bCR\b/],
  ['DX', /\b(x-?rays?|radiographs?)\b/, /\bDX\b/],
];
const named = ([, word, caps]: [string, RegExp, RegExp?], lower: string, original: string) =>
  word.test(lower) || (!!caps && caps.test(original));
const STOP = new Set([
  'contrast',
  'accession',
  'report',
  'reports',
  'the',
  'and',
  'any',
  'some',
  'their',
  'that',
  'those',
  'these',
  'without',
  'follow',
  'follow-up',
  'followup',
  'prior',
  'no',
  'not',
  'or',
  'with',
  'showing',
  'scan',
  'scans',
  'from',
  'in',
  'since',
  'after',
  'before',
  'added',
]);
const UNITS: Record<string, number> = { day: 1, week: 7, month: 30, year: 365 };

/** Reads a request by keywords, for sample mode and sites without a language model. */
export function parseAsk(q: string, vocab: Vocabulary): Filter {
  const text = ` ${q.toLowerCase().replace(/[“”]/g, '"')} `;
  const f: Filter = {
    ...EMPTY_FILTER,
    projects: [],
    roles: [],
    modalities: [],
    scanTerms: [],
    unmapped: [],
  };
  const year = new Date().getFullYear();
  let m: RegExpMatchArray | null;
  for (const entry of MOD_WORDS)
    if (named(entry, text, ` ${q} `) && vocab.modalities.includes(entry[0]))
      f.modalities.push(entry[0]);
  if (/\b(i own|i'm an owner|projects i own|my own projects|as owner)\b/.test(text))
    f.roles.push('owner');
  if (/\b(i'm a member|i am a member|member of)\b/.test(text)) f.roles.push('member');
  if (
    (m = text.match(
      /\b(?:(?:from|between)\s+((?:19|20)\d\d)\s*(?:to|and|-|–|through|until)|((?:19|20)\d\d)\s*(?:-|–|to))\s*((?:19|20)\d\d)\b/,
    ))
  ) {
    f.yearFrom = +(m[1] || m[2]);
    f.yearTo = +m[3];
  } else if ((m = text.match(/\b(since|after|before)\s+((?:19|20)\d\d)\b/))) {
    if (m[1] === 'before') f.yearTo = +m[2] - 1;
    else f.yearFrom = +m[2] + (m[1] === 'after' ? 1 : 0);
  } else if ((m = text.match(/\b((?:19|20)\d\d)\b/))) {
    f.yearFrom = f.yearTo = +m[1];
  } else if (/\blast year\b/.test(text)) {
    f.yearFrom = f.yearTo = year - 1;
  } else if (/\bthis year\b/.test(text)) {
    f.yearFrom = f.yearTo = year;
  }
  if ((m = text.match(/\badded (?:in )?(?:the )?(?:last|past) (\d+ )?(day|week|month|year)s?\b/)))
    f.addedWithinDays = (+m[1] || 1) * UNITS[m[2]];
  else if (/\b(newly added|recently added|new sessions)\b/.test(text)) f.addedWithinDays = 30;
  if (/\b(without|no|missing) (an )?accession/.test(text)) f.accession = 'without';
  else if (/\bwith (an )?accession/.test(text)) f.accession = 'with';
  for (const [id, name] of vocab.projects)
    if (
      text.includes(` ${id.toLowerCase()} `) ||
      (name.length > 5 && text.includes(name.toLowerCase()))
    )
      f.projects.push(id);
  for (const mm of text.matchAll(/"([^"]{2,40})"/g)) f.scanTerms.push(mm[1].trim());
  const scanWord = (w: string) => {
    if (!STOP.has(w) && !MOD_WORDS.some((entry) => named(entry, ` ${w} `, ` ${w} `)))
      f.scanTerms.push(w);
  };
  // "with T1 and FLAIR" asks for both scans, "with T1 or FLAIR" for either.
  const joins = new Set<string>();
  for (const mm of text.matchAll(
    /\b(?:with|showing)\s+(?:an?\s+|the\s+)?([a-z0-9][a-z0-9-]{1,30})/g,
  )) {
    scanWord(mm[1]);
    const next = /\s*(?:scans?\b)?\s*,?\s*(and|or)?\s+(?:an?\s+|the\s+)?([a-z0-9][a-z0-9-]{1,30})/y;
    next.lastIndex = mm.index! + mm[0].length;
    let n: RegExpExecArray | null;
    while ((n = next.exec(text)) && (n[1] || n[0].includes(','))) {
      if (n[1]) joins.add(n[1]);
      scanWord(n[2]);
    }
  }
  f.scanTerms = [...new Set(f.scanTerms)].slice(0, 3);
  if (f.scanTerms.length > 1 && joins.has('and') && !joins.has('or')) f.scanAll = true;
  return f;
}
