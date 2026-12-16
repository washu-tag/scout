import { describe, expect, it } from 'vitest';
import { EMPTY_FILTER } from './filters';
import { fromPath, normalize, toPath } from './route';

describe('routes', () => {
  it.each([
    '/',
    '/incoming',
    '/downloads',
    '/downloads/650ceba8-4545-4713-a8a8-ae607ded38a0',
    '/p/PULM_NODULE',
    '/p/PULM_NODULE/sessions',
    '/p/PULM_NODULE/s/XNAT_S00301/e/XNAT_E01041/scan/2',
    '/w/abc',
    '/w/abc/e/XNAT_E01041/scan/3',
    '/runs',
  ])('reads and writes %s', (path) => {
    expect(toPath(fromPath(path))).toBe(path);
  });

  it('keeps a find request and its filters in the address', () => {
    const route = normalize({
      view: 'find',
      ask: 'chest CT',
      filter: { ...EMPTY_FILTER, modalities: ['CT'] },
    });
    const path = toPath(route);
    expect(path).toBe('/find?ask=chest+CT&f=%7B%22modalities%22%3A%5B%22CT%22%5D%7D');
    const [pathname, search] = path.split('?');
    expect(fromPath(pathname, search)).toEqual({
      view: 'find',
      ask: 'chest CT',
      filter: route.filter,
    });
  });

  it('keeps all scan types in the address, and leaves it out for any', () => {
    const filter = { ...EMPTY_FILTER, scanTerms: ['t1 mprage', 'flair'], scanAll: true };
    const path = toPath(normalize({ view: 'find', filter }));
    const [pathname, search] = path.split('?');
    expect(fromPath(pathname, search).filter).toEqual(filter);
    const any = toPath(normalize({ view: 'find', filter: { ...filter, scanAll: undefined } }));
    expect(any).not.toContain('scanAll');
    expect(fromPath('/find', any.split('?')[1]).filter?.scanAll).toBeUndefined();
  });

  it('ignores a filter that is not JSON', () => {
    expect(fromPath('/find', 'f=%7Bnope')).toEqual({
      view: 'find',
      ask: undefined,
      filter: undefined,
    });
  });

  it('keeps only the parts of a filter in the address that are the right type', () => {
    const f = {
      projects: 'P1',
      roles: ['owner', 'boss', 'constructor'],
      modalities: ['CT', 3],
      yearFrom: '2020',
      yearTo: 2021,
      accession: 'maybe',
      scanTerms: [{}],
      scanAll: 'yes',
      q: 5,
    };
    expect(fromPath('/find', 'f=' + encodeURIComponent(JSON.stringify(f))).filter).toEqual({
      ...EMPTY_FILTER,
      roles: ['owner'],
      modalities: ['CT'],
      yearTo: 2021,
    });
    expect(fromPath('/find', 'f=%5B1%5D').filter).toEqual(EMPTY_FILTER);
  });

  it('sends an address it cannot decode home', () => {
    expect(fromPath('/p/%E0%A4%A')).toEqual({ view: 'home' });
    expect(fromPath('/downloads/%')).toEqual({ view: 'home' });
    expect(fromPath('/w/%zz/e/E1')).toEqual({ view: 'home' });
  });

  it('decodes encoded labels', () => {
    expect(fromPath('/p/A%20B/s/S%2F1')).toMatchObject({ project: 'A B', subject: 'S/1' });
  });

  it('sends unknown paths home', () => {
    expect(fromPath('/nowhere')).toEqual({ view: 'home' });
  });
});

it('keeps the launches the runs page shows in its address, one per project', () => {
  const path = toPath(normalize({ view: 'runs', launches: ['bulk-alex123', 'bulk-alex124'] }));
  expect(path).toBe('/runs?launch=bulk-alex123&launch=bulk-alex124');
  const [pathname, search] = path.split('?');
  expect(fromPath(pathname, '?' + search)).toEqual({
    view: 'runs',
    launches: ['bulk-alex123', 'bulk-alex124'],
  });
  expect(fromPath('/runs', '?launch=bulk-alex123').launches).toEqual(['bulk-alex123']);
  expect(fromPath('/runs', '?launch=a%00b&launch=ok').launches).toEqual(['ok']);
  expect(fromPath('/runs', "?launch=bulk-o'brien1&launch=a%3Cb").launches).toEqual([
    "bulk-o'brien1",
    'a<b',
  ]);
  expect(fromPath('/runs', '?since=1765467000000')).toEqual({ view: 'runs' });
});
