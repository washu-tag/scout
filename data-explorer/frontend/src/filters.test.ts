import { describe, expect, it } from 'vitest';
import { EMPTY_FILTER, findRequest, hasCriteria, parseAsk, vocabulary } from './filters';
import type { Project } from './types';

const projects: Project[] = [
  { id: 'PULM_NODULE', name: 'Pulmonary Nodule Cohort', role: 'owner' },
  { id: 'LDCT', name: 'Lung Screening', role: 'none' },
];

describe('reading a request without a language model', () => {
  const vocab = vocabulary(projects, ['CT', 'MR']);

  it('lists only the projects the reader can open', () => {
    expect(vocab.projects).toEqual([['PULM_NODULE', 'Pulmonary Nodule Cohort']]);
  });

  it('finds modality, years, project and scan type words', () => {
    const f = parseAsk(
      'chest CTs from 2023 to 2024 in the pulmonary nodule cohort, "axial", with a t1 scan',
      vocab,
    );
    expect(f.modalities).toEqual(['CT']);
    expect([f.yearFrom, f.yearTo]).toEqual([2023, 2024]);
    expect(f.projects).toEqual(['PULM_NODULE']);
    expect(f.scanTerms).toEqual(['axial', 't1']);
  });

  it('reads accession and recency', () => {
    const f = parseAsk('sessions without an accession added in the last 2 weeks', vocab);
    expect(f.accession).toBe('without');
    expect(f.addedWithinDays).toBe(14);
  });

  it('ignores modalities the site does not have', () => {
    expect(parseAsk('ultrasounds', vocab).modalities).toEqual([]);
  });

  it('reads US, PT and MR only in capitals, since they are words too', () => {
    const wide = { ...vocab, modalities: ['CT', 'MR', 'PT', 'US', 'CR', 'DX'] };
    expect(parseAsk('show us the brain MRIs from 2024', wide).modalities).toEqual(['MR']);
    expect(parseAsk('pt with nodules on CT', wide).modalities).toEqual(['CT']);
    expect(parseAsk('Mrs Smith CT', wide).modalities).toEqual(['CT']);
    expect(parseAsk('US and PT exams', wide).modalities).toEqual(['PT', 'US']);
    expect(parseAsk('chest x-rays', wide).modalities).toEqual(['CR', 'DX']);
  });

  it('reads a bare range of years and skips "no" and "follow-up" as scan words', () => {
    const range = parseAsk('CT chest 2020-2023', vocab);
    expect([range.yearFrom, range.yearTo]).toEqual([2020, 2023]);
    const none = parseAsk('CTs with no accession number', vocab);
    expect(none.scanTerms).toEqual([]);
    expect(none.accession).toBe('without');
    expect(parseAsk('CTs with follow-up', vocab).scanTerms).toEqual([]);
  });

  it('reads "and" between scan types as all of them and "or" as any', () => {
    const both = parseAsk('brain MRI with T1 and FLAIR from 2024', vocab);
    expect(both.scanTerms).toEqual(['t1', 'flair']);
    expect(both.scanAll).toBe(true);
    expect(both.yearFrom).toBe(2024);
    const either = parseAsk('MRI with a T1 or a FLAIR scan', vocab);
    expect(either.scanTerms).toEqual(['t1', 'flair']);
    expect(either.scanAll).toBeUndefined();
    const listed = parseAsk('MRI with a T1 scan, DWI and SWI', vocab);
    expect(listed.scanTerms).toEqual(['t1', 'dwi', 'swi']);
    expect(listed.scanAll).toBe(true);
    const one = parseAsk('CT with contrast and no accession', vocab);
    expect([one.scanTerms, one.scanAll, one.accession]).toEqual([[], undefined, 'without']);
    expect(parseAsk('MRI with T1 and in 2024', vocab)).toMatchObject({ scanTerms: ['t1'] });
    expect(parseAsk('MRI with T1 and in 2024', vocab).scanAll).toBeUndefined();
  });
});

describe("Find's request", () => {
  const inactive: Project[] = [
    { id: 'LIVER', name: 'Liver', role: 'member' },
    { id: 'OWN', name: 'Own', role: 'owner' },
    {
      id: '~inactive',
      name: 'Inactive projects',
      role: 'viewer',
      parts: [
        { id: '202609', role: 'owner' },
        { id: '202610', role: 'viewer' },
      ],
    },
  ];

  it('has nothing to search for until a filter is set', () => {
    expect(hasCriteria(EMPTY_FILTER)).toBe(false);
    expect(hasCriteria({ ...EMPTY_FILTER, q: '  ' })).toBe(false);
    expect(hasCriteria({ ...EMPTY_FILTER, modalities: ['MR'] })).toBe(true);
    expect(hasCriteria({ ...EMPTY_FILTER, q: 'PN-1' })).toBe(true);
  });

  it('sends XNAT project IDs, dates and the accession choice', () => {
    expect(
      findRequest(
        {
          ...EMPTY_FILTER,
          projects: ['~inactive', 'LIVER'],
          modalities: ['CT'],
          yearFrom: 2020,
          yearTo: 2021,
          accession: 'without',
          scanTerms: ['t1'],
          q: ' PN ',
        },
        inactive,
      ),
    ).toEqual({
      projects: ['202609', '202610', 'LIVER'],
      modalities: ['CT'],
      from: '2020-01-01',
      to: '2021-12-31',
      accession: 'missing',
      scan: ['t1'],
      q: 'PN',
    });
  });

  it('asks for all scan types only when there are two or more', () => {
    const two = { ...EMPTY_FILTER, scanTerms: ['t1 mprage', 'flair'], scanAll: true };
    expect(findRequest(two, inactive)).toEqual({ scan: ['t1 mprage', 'flair'], scanAll: true });
    expect(findRequest({ ...two, scanAll: undefined }, inactive)).toEqual({
      scan: ['t1 mprage', 'flair'],
    });
    expect(findRequest({ ...two, scanTerms: ['flair'] }, inactive)).toEqual({ scan: ['flair'] });
  });

  it('turns a role into the projects held in it, and into nothing when none are', () => {
    expect(findRequest({ ...EMPTY_FILTER, roles: ['owner'] }, inactive)).toEqual({
      projects: ['OWN', '202609'],
    });
    expect(findRequest({ ...EMPTY_FILTER, roles: ['collaborator'] }, inactive)).toBeNull();
  });
});
