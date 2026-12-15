/* Sample mode's stand-in for the server's reading of a Find request by keywords. */
import { EMPTY_FILTER } from './filters';
import type { Filter, Project, Vocabulary } from './types';

/** The words a request can name: the projects, and the modalities when the site's are known. */
export const vocabulary = (projects: Project[], modalities?: string[]): Vocabulary => ({
  projects: projects.filter((p) => p.role !== 'none').map((p) => [p.id, p.name]),
  modalities: modalities || MOD_WORDS.map(([m]) => m),
});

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

/** Reads a request by keywords, as the server does without a language model. */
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
