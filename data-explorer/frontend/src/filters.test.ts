import { describe, expect, it } from 'vitest';
import { EMPTY_FILTER, findRequest, hasCriteria } from './filters';
import type { Project } from './types';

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
