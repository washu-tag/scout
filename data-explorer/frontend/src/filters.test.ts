import { describe, expect, it } from 'vitest';
import { parseAsk, vocabulary } from './filters';
import type { Index } from './types';

const index: Index = {
  projects: [
    { id: 'PULM_NODULE', name: 'Pulmonary Nodule Cohort', role: 'owner', subjects: 1, sessions: 2 },
    { id: 'LDCT', name: 'Lung Screening', role: 'none', subjects: 0, sessions: 0 },
  ],
  sessions: [
    {
      id: 'E1',
      label: 'PN-1_CT',
      project: 'PULM_NODULE',
      subjectId: 'S1',
      subjectLabel: 'PN-1',
      date: '2024-03-01',
      modality: 'CT',
      accession: '1',
      type: 'CT CHEST WO CONTRAST',
      inserted: '2024-03-02',
      xsiType: 'xnat:ctSessionData',
    },
    {
      id: 'E2',
      label: 'PN-1_MR',
      project: 'PULM_NODULE',
      subjectId: 'S1',
      subjectLabel: 'PN-1',
      date: '2025-03-01',
      modality: 'MR',
      accession: '',
      type: 'MRI BRAIN WO CONTRAST',
      inserted: '2025-03-02',
      xsiType: 'xnat:mrSessionData',
    },
  ],
};

describe('reading a request without a language model', () => {
  const vocab = vocabulary(index);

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
});
