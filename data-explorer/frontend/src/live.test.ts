import { afterEach, describe, expect, it, vi } from 'vitest';
import { FRESH_MS, liveApi } from './live';
import type { Prearchived, Scan, Session } from './types';

afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

function stub(routes: Record<string, unknown>, headers: () => HeadersInit = () => ({})) {
  const calls: string[] = [];
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string) => {
      calls.push(url);
      const path = url.split('?')[0];
      if (!(path in routes))
        return new Response(JSON.stringify({ detail: 'Not found' }), { status: 404 });
      return new Response(JSON.stringify(routes[path]), { status: 200, headers: headers() });
    }),
  );
  return calls;
}

describe('live XNAT', () => {
  it("reads a session's scans, files and headers from the app's own reads, not XNAT's", async () => {
    const tags = [{ tag: '(0008,0060)', vr: 'CS', value: 'CT', name: 'Modality' }];
    const calls = stub({
      '/api/sessions/E1/scans': { scans: [{ id: '3', desc: 'T1', frames: 176 }] },
      '/api/sessions/E1/scans/3%20a/resources': {
        resources: [{ label: 'DICOM', format: 'DICOM', count: 2, size: 9 }],
      },
      '/api/sessions/E1/scans/3/images': { urls: ['/api/download/a/1.dcm'] },
      '/api/sessions/E1/scans/4/images': { urls: [] },
      '/api/sessions/E1/scans/3/dicom': { tags },
      '/api/sessions/E1/files': { groups: [{ key: 'k', files: [] }] },
      '/api/sessions/E1/extras': {
        assessors: [
          { id: 'A1', label: 'roi', type: 'Roi Collection', detail: 'icr:roiCollectionData' },
        ],
        resources: [],
      },
    });
    const api = liveApi();
    const session = { id: 'E1', project: 'P1', xnatProject: 'P1' } as Session;
    expect(await api.scans('E1')).toEqual([{ id: '3', desc: 'T1', frames: 176, live: true }]);
    expect(await api.scanResources('E1', '3 a')).toEqual([
      { label: 'DICOM', format: 'DICOM', count: 2, size: 9 },
    ]);
    expect(await api.images('E1', { id: '3' } as Scan)).toEqual({
      urls: ['/api/download/a/1.dcm'],
    });
    expect(await api.images('E1', { id: '4' } as Scan)).toBeNull();
    expect(await api.dicomHeader(session, { id: '3' } as Scan)).toEqual(tags);
    expect(await api.files('E1')).toEqual([{ key: 'k', files: [] }]);
    expect((await api.extras('E1')).assessors[0].tone).toBe('rose');
    expect(calls).toContain('/api/sessions/E1/scans/3/dicom?project=P1');
    expect(calls.filter((c) => c.startsWith('/api/xnat'))).toEqual([]);
    expect(api.thumb('E1', { id: '3 a' } as Scan)).toBe('/api/sessions/E1/scans/3%20a/thumbnail');
  });

  it('asks only for pages the server takes', async () => {
    const calls = stub({
      '/api/projects/P1/sessions': { total: 0, page: 1, size: 100, rows: [] },
      '/api/projects': { projects: [] },
    });
    await liveApi().projectSessions('P1', { sort: 'date', dir: 'desc', page: 0, size: 500 });
    const q = new URL(calls.find((c) => c.includes('/sessions'))!, 'http://x').searchParams;
    expect([q.get('page'), q.get('size')]).toEqual(['1', '100']);
  });

  it('asks once for the same data, and again after a failure', async () => {
    const calls = stub({ '/api/projects': { projects: [] } });
    const api = liveApi();
    await Promise.all([api.projects(), api.projects()]);
    expect(calls).toEqual(['/api/projects']);
    await expect(api.prearchive()).rejects.toMatchObject({ status: 404 });
    await expect(api.prearchive()).rejects.toMatchObject({ status: 404 });
    expect(calls.filter((c) => c === '/api/incoming')).toHaveLength(2);
  });

  it('keeps worklists and downloads on the server', async () => {
    const calls = stub({
      '/api/worklists': { worklists: [] },
      '/api/downloads': { downloads: [] },
    });
    const api = liveApi();
    expect(await api.lists()).toEqual([]);
    expect(await api.listDownloads()).toEqual([]);
    expect(calls).toEqual(['/api/worklists', '/api/downloads']);
    expect(api.downloadId()).not.toMatch(/^local-/);
  });
});

describe('per-view reads', () => {
  const row = (id: string, project = 'P1', subjectId = 'S1') =>
    ({ id, label: id + '_MR', project, subjectId, subjectLabel: 'Alpha' }) as Session;
  type Hit = { method: string; url: string; body: unknown };
  /** A server answering by method and path; a function route sees the request body. */
  function serve(routes: Record<string, unknown | ((body: unknown, url: string) => unknown)>) {
    const hits: Hit[] = [];
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string, init?: RequestInit) => {
        const method = init?.method || 'GET';
        const body = init?.body ? JSON.parse(String(init.body)) : undefined;
        hits.push({ method, url, body });
        const path = url.split('?')[0];
        const r = routes[`${method} ${path}`];
        if (r === undefined)
          return new Response(JSON.stringify({ detail: 'Not found' }), { status: 404 });
        const out = typeof r === 'function' ? r(body, url) : r;
        if (out instanceof Response) return out;
        return new Response(JSON.stringify(out), { status: 200 });
      }),
    );
    return hits;
  }
  const projects = {
    projects: [
      { id: 'P1', name: 'One', role: 'owner' },
      {
        id: '~inactive',
        name: 'Inactive projects',
        role: 'viewer',
        parts: [{ id: 'OLD', role: 'owner' }],
      },
    ],
  };

  it("reads one page of a project's sessions with its filters, Inactive projects folded", async () => {
    const hits = serve({
      'GET /api/projects': projects,
      'GET /api/projects/~inactive/sessions': {
        total: 1,
        page: 2,
        size: 50,
        rows: [row('E1', 'OLD')],
        facets: { modality: [{ value: 'MR', count: 1 }], year: [] },
      },
    });
    const page = await liveApi().projectSessions('~inactive', {
      q: 'pn',
      modality: ['MR', 'CT'],
      from: '2020-01-01',
      sort: 'date',
      dir: 'desc',
      page: 2,
      size: 50,
    });
    expect(hits.map((h) => h.url)).toEqual([
      '/api/projects/~inactive/sessions?q=pn&modality=MR&modality=CT&from=2020-01-01&sort=date&dir=desc&page=2&size=50',
      '/api/projects',
    ]);
    expect(page.rows[0]).toMatchObject({
      project: '~inactive',
      xnatProject: 'OLD',
      xnatSubject: 'S1',
    });
    expect(page.facets?.modality).toEqual([{ value: 'MR', count: 1 }]);
  });

  it("asks for a project view's IDs with its filters and sort, not its page", async () => {
    const hits = serve({ 'GET /api/projects/P1/sessions/ids': { ids: ['E2', 'E1'] } });
    const ids = await liveApi().projectSessionIds(
      'P1',
      { q: 'pn', modality: ['MR'], sort: 'label', dir: 'asc', page: 3, size: 50 },
      1000,
    );
    expect(ids).toEqual(['E2', 'E1']);
    expect(hits.map((h) => h.url)).toEqual([
      '/api/projects/P1/sessions/ids?q=pn&modality=MR&sort=label&dir=asc&limit=1000',
    ]);
  });

  it("shows Inactive projects' subjects as the server merged and paged them", async () => {
    const merged = {
      total: 2,
      page: 1,
      size: 50,
      merged: true,
      rows: [
        { id: 'label:PAT1', label: 'PAT1', project: 'PI', projects: ['PI', 'PJ'], subjects: 2 },
        { id: 'label:PAT2', label: 'PAT2', project: 'PI', projects: ['PI'], subjects: 1 },
      ],
    };
    serve({
      'GET /api/me': { username: 'u', name: 'U', mergeInactiveSubjects: true },
      'GET /api/projects/~inactive/subjects': merged,
    });
    const api = liveApi();
    await api.me();
    expect(await api.projectSubjects('~inactive', {})).toEqual(merged);
  });

  it('looks sessions up a thousand at a time, asking only about ones not just seen', async () => {
    const asked: string[][] = [];
    const hits = serve({
      'GET /api/projects': projects,
      'GET /api/projects/P1/subjects/S1/sessions': { rows: [row('E1'), row('E2')] },
      'POST /api/sessions/lookup': (body: unknown) => {
        const ids = (body as { ids: string[] }).ids;
        asked.push(ids);
        return { sessions: ids.filter((id) => id !== 'E9').map((id) => row(id)) };
      },
    });
    const api = liveApi();
    await api.subjectSessions('P1', 'S1');
    const ids = Array.from({ length: 1500 }, (_, i) => `E${i + 1}`);
    const found = await api.lookup(ids);
    expect(asked.map((a) => a.length)).toEqual([1000, 498]);
    expect(asked.flat()).not.toContain('E1');
    expect(found.map((s) => s.id)).not.toContain('E9');
    expect(found).toHaveLength(1499);
    await api.lookup(['E1', 'E9', 'E3']);
    expect(asked).toHaveLength(2);
    expect(hits.filter((h) => h.method === 'POST')).toHaveLength(2);
  });

  it("doesn't take a lookup that failed for sessions that are gone", async () => {
    let down = true;
    serve({
      'GET /api/projects': () =>
        down ? new Response(JSON.stringify({ detail: 'Down' }), { status: 503 }) : projects,
      'POST /api/sessions/lookup': { sessions: [row('E1')] },
    });
    const api = liveApi();
    await expect(api.lookup(['E1'])).rejects.toMatchObject({ status: 503 });
    down = false;
    expect((await api.lookup(['E1'])).map((s) => s.id)).toEqual(['E1']);
  });

  it('says a session is gone when XNAT has nothing by its ID', async () => {
    serve({
      'GET /api/projects': projects,
      'GET /api/sessions/E1': row('E1'),
    });
    const api = liveApi();
    expect(await api.session('E1')).toMatchObject({ id: 'E1', project: 'P1' });
    expect(await api.session('E404')).toBeNull();
  });

  it("posts Find's filters, pages and lists the search, and names an expired one 410", async () => {
    const hits = serve({
      'GET /api/projects': projects,
      'POST /api/find': {
        token: 't1',
        total: 120,
        page: 1,
        size: 50,
        rows: [row('E1')],
        facets: { modality: [], project: [], year: [] },
      },
      'GET /api/find/t1': { total: 120, page: 2, size: 50, rows: [row('E51')] },
      'GET /api/find/t1/ids': { ids: ['E1', 'E2'] },
      'GET /api/find/old': () =>
        new Response(JSON.stringify({ detail: 'This search has expired.' }), { status: 410 }),
    });
    const api = liveApi();
    const found = await api.find({ modalities: ['MR'], sort: 'date', dir: 'desc', size: 50 });
    expect(found.token).toBe('t1');
    expect(hits.find((h) => h.method === 'POST')?.body).toEqual({
      modalities: ['MR'],
      sort: 'date',
      dir: 'desc',
      size: 50,
    });
    expect((await api.findPage('t1', 2, 'label', 'asc')).rows[0].id).toBe('E51');
    expect(hits.at(-1)?.url).toBe('/api/find/t1?page=2&sort=label&dir=asc');
    expect(await api.findIds('t1', 1000)).toEqual(['E1', 'E2']);
    expect(hits.at(-1)?.url).toBe('/api/find/t1/ids?limit=1000');
    await expect(api.findPage('old', 1, 'date', 'desc')).rejects.toMatchObject({ status: 410 });
  });

  it('searches for the palette and counts projects, each once in half a minute', async () => {
    vi.useFakeTimers({ toFake: ['Date'] });
    const hits = serve({
      'GET /api/projects': projects,
      'GET /api/quick': { projects: [], subjects: [], sessions: [row('E1')] },
      'GET /api/projects/counts': {
        counts: { P1: { MR: 1, CT: 0, PET: 0, other: 0, total: 1 } },
        built: 0,
      },
    });
    const api = liveApi();
    await api.quick('al');
    await api.quick('al');
    expect((await api.projectCounts()).P1.total).toBe(1);
    await api.projectCounts();
    vi.setSystemTime(Date.now() + FRESH_MS);
    await api.projectCounts();
    expect(hits.map((h) => h.url)).toEqual([
      '/api/quick?q=al',
      '/api/projects',
      '/api/projects/counts',
      '/api/projects/counts',
    ]);
  });

  it("reads a project's sessions again after an archive into it", async () => {
    const hits = serve({
      'GET /api/projects': projects,
      'GET /api/projects/P1/sessions': { total: 0, page: 1, size: 50, rows: [] },
      'POST /api/incoming/P1/1/N/archive': { archived: 'N' },
    });
    const api = liveApi();
    const read = () => hits.filter((h) => h.url.startsWith('/api/projects/P1/sessions')).length;
    await api.projectSessions('P1', {});
    await api.projectSessions('P1', {});
    expect(read()).toBe(1);
    await api.archiveIncoming({ project: 'P1', timestamp: '1', name: 'N' } as Prearchived, {
      merge: false,
    });
    await api.projectSessions('P1', {});
    expect(read()).toBe(2);
  });

  it("launches a worklist's command from the worklist, which records the launch", async () => {
    const hits = serve({
      'POST /api/worklists/W1/launch': {
        launched: 2,
        failed: 0,
        messages: [],
        sessions: ['E1', 'E2'],
        launchedAt: '2026-12-14T10:00:00+00:00',
        launchedBy: 'u',
      },
    });
    const r = await liveApi().launchList('W1', [{ session: 'E1' }, { session: 'E2', scan: '3' }], {
      x: '1',
    });
    expect(r.launchedAt).toBe('2026-12-14T10:00:00+00:00');
    expect(hits).toEqual([
      {
        method: 'POST',
        url: '/api/worklists/W1/launch',
        body: { sessions: ['E1'], scans: { E2: ['3'] }, inputs: { x: '1' } },
      },
    ]);
  });

  it('sends a launch on scans grouped by session', async () => {
    const hits = serve({ 'POST /api/process/launch': { launched: 3, failed: 0, messages: [] } });
    await liveApi().launch(5, 'scan', [
      { session: 'E1', scan: '3' },
      { session: 'E1', scan: '4' },
      { session: 'E2', scan: '3' },
    ]);
    expect(hits[0].body).toEqual({
      wrapperId: 5,
      root: 'scan',
      sessions: [],
      scans: { E1: ['3', '4'], E2: ['3'] },
      inputs: {},
    });
  });

  it('reads a request in plain words on the server alone', async () => {
    serve({
      'GET /api/projects': projects,
      'GET /api/find/interpret': new Response(JSON.stringify({ detail: 'Not found' }), {
        status: 404,
      }),
    });
    await expect(liveApi().interpret('CT from 2024')).rejects.toMatchObject({ status: 404 });
  });

  it('never asks for a listing of every session', async () => {
    const hits = serve({
      'GET /api/me': { username: 'u', name: 'U' },
      'GET /api/projects': projects,
      'GET /api/projects/counts': { counts: {}, built: 0 },
      'GET /api/projects/P1/sessions': { total: 0, page: 1, size: 50, rows: [] },
      'GET /api/projects/P1/subjects': { total: 0, page: 1, size: 50, rows: [] },
      'GET /api/projects/P1/subjects/S1/sessions': { rows: [] },
      'POST /api/sessions/lookup': { sessions: [] },
      'GET /api/find/interpret': { filter: {}, model: null },
      'GET /api/quick': { projects: [], subjects: [], sessions: [] },
      'POST /api/find': {
        token: 't',
        total: 0,
        page: 1,
        size: 50,
        rows: [],
        facets: { modality: [], project: [], year: [] },
      },
    });
    const api = liveApi();
    await api.me();
    await api.projects();
    await api.projectCounts();
    await api.projectSessions('P1', {});
    await api.projectSubjects('P1', {});
    await api.subjectSessions('P1', 'S1');
    await api.lookup(['E1']);
    await api.session('E2');
    await api.quick('ab');
    await api.find({ modalities: ['MR'] });
    await api.interpret('MRI from 2020');
    expect(hits.length).toBeGreaterThan(10);
    expect(hits.filter((h) => /^\/api\/sessions(\?|$)/.test(h.url))).toEqual([]);
  });
});

describe("a project's people", () => {
  it('changes them through the app and reads them again after', async () => {
    const calls: [string, string, unknown][] = [];
    const bob = { login: 'bob', name: 'Bob', email: '', group: 'Members' };
    let people = [{ ...bob, role: 'member' }];
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string, init?: RequestInit) => {
        calls.push([
          init?.method || 'GET',
          url,
          init?.body ? JSON.parse(String(init.body)) : undefined,
        ]);
        if (url === '/api/projects/P1/people') return new Response(JSON.stringify({ people }));
        if (url === '/api/projects/P1/access')
          return new Response(
            JSON.stringify({
              requests: [
                {
                  username: 'carol',
                  name: 'Carol',
                  role: 'member',
                  note: 'QC',
                  askedAt: '2026-11-25',
                },
              ],
            }),
          );
        return new Response(JSON.stringify({}));
      }),
    );
    const api = liveApi();
    expect((await api.people('P1'))[0]).toMatchObject({ login: 'bob', role: 'member' });
    people = [{ ...bob, role: 'collaborator' }];
    await api.setMember('P1', 'bob', 'collaborator');
    expect(calls).toContainEqual(['PUT', '/api/projects/P1/members/bob', { role: 'collaborator' }]);
    expect((await api.people('P1'))[0].role).toBe('collaborator');
    expect(await api.requests('P1')).toEqual([
      { login: 'carol', name: 'Carol', email: '', asked: 'member', when: '2026-11-25', note: 'QC' },
    ]);
    await api.answerRequest('P1', 'carol', true, 'collaborator');
    expect(calls).toContainEqual([
      'POST',
      '/api/projects/P1/access/carol',
      { approve: true, role: 'collaborator' },
    ]);
    await api.removeMember('P1', 'bob');
    expect(calls).toContainEqual(['DELETE', '/api/projects/P1/members/bob', undefined]);
  });
});

describe('Incoming', () => {
  it('archives, deletes and explains a waiting session by its prearchive folder', async () => {
    const calls: [string, string, unknown][] = [];
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string, init?: RequestInit) => {
        calls.push([
          init?.method || 'GET',
          url,
          init?.body ? JSON.parse(String(init.body)) : undefined,
        ]);
        if (url === '/api/incoming/P1/20260101_101010123/S1_MR/log')
          return new Response(
            JSON.stringify({ reason: 'Session already exists with matching files.' }),
          );
        if (url === '/api/incoming')
          return new Response(
            JSON.stringify({
              sessions: [
                {
                  project: 'P1',
                  timestamp: '20260101_101010123',
                  name: 'S1 MR',
                  status: 'CONFLICT',
                  folder: 'S1_MR',
                },
              ],
            }),
          );
        return new Response(JSON.stringify({}));
      }),
    );
    const api = liveApi();
    const [row] = await api.prearchive();
    expect(row.folder).toBe('S1_MR');
    expect(await api.incomingReason(row)).toBe('Session already exists with matching files.');
    await api.archiveIncoming(row, { merge: true });
    await api.deleteIncoming(row);
    const base = '/api/incoming/P1/20260101_101010123/S1_MR';
    expect(calls).toContainEqual(['POST', base + '/archive', { merge: true, subject: null }]);
    expect(calls).toContainEqual(['DELETE', base, undefined]);
  });
});

describe("a download's progress", () => {
  it('reports an ended session without sending the tab to sign in', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => new Response(JSON.stringify({ detail: 'Sign in.' }), { status: 440 })),
    );
    sessionStorage.removeItem('data-explorer-signin');
    const before = window.location.href;
    await expect(
      liveApi().updateDownload('d1', { status: 'running' } as never),
    ).rejects.toMatchObject({ status: 440 });
    expect(window.location.href).toBe(before);
    expect(sessionStorage.getItem('data-explorer-signin')).toBeNull();
  });
});

describe("a session's reads", () => {
  it('are read again after a while, and all of them at once when the session is refreshed', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const scan = { id: '3' } as Scan;
    const calls = stub({
      '/api/sessions/E1/scans': { scans: [] },
      '/api/sessions/E1/files': { groups: [] },
      '/api/sessions/E1/extras': { assessors: [], resources: [] },
      '/api/sessions/E1/scans/3/resources': { resources: [] },
      '/api/sessions/E1/scans/3/images': { urls: [] },
      '/api/sessions/E1/scans/3/dicom': { tags: [] },
      '/api/sessions/E10/scans/3/images': { urls: [] },
      '/api/incoming': { sessions: [] },
      '/api/projects/P1/people': { people: [] },
    });
    const api = liveApi();
    const s = { id: 'E1', project: 'P1' } as Session;
    const readAll = () =>
      Promise.all([
        api.scans('E1'),
        api.files('E1'),
        api.extras('E1'),
        api.scanResources('E1', '3'),
        api.images('E1', scan),
        api.dicomHeader(s, scan),
        api.images('E10', scan),
        api.prearchive(),
        api.people('P1'),
      ]);
    await readAll();
    await readAll();
    expect(calls).toHaveLength(9);
    api.refresh('E1');
    await readAll();
    expect(calls.filter((u) => u.startsWith('/api/sessions/E1/'))).toHaveLength(12);
    expect(calls.filter((u) => u.startsWith('/api/sessions/E10/'))).toHaveLength(1);
    await vi.advanceTimersByTimeAsync(FRESH_MS);
    await readAll();
    for (const u of [
      '/api/sessions/E1/scans',
      '/api/sessions/E1/files',
      '/api/sessions/E1/extras',
      '/api/incoming',
      '/api/projects/P1/people',
    ])
      expect(calls.filter((c) => c.split('?')[0] === u).length).toBeGreaterThanOrEqual(2);
    expect(calls.filter((c) => c === '/api/incoming')).toHaveLength(2);
  });
});

describe('the targets of launches', () => {
  it('are asked about 200 launches at a time', async () => {
    const asked: { url: string; body: { launches: string[] } }[] = [];
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string, init: RequestInit) => {
        const body = JSON.parse(String(init.body));
        asked.push({ url, body });
        const fromHere = { [`m${asked.length}`]: { projects: { P1: null } } };
        return new Response(JSON.stringify({ targets: [], fromHere }), { status: 200 });
      }),
    );
    const launches = Array.from({ length: 450 }, (_, n) => `bulk-o'brien${n}`);
    expect(Object.keys((await liveApi().launchTargets(launches)).fromHere)).toEqual([
      'm1',
      'm2',
      'm3',
    ]);
    expect(asked.map((a) => [a.url, a.body.launches.length])).toEqual([
      ['/api/process/launches', 200],
      ['/api/process/launches', 200],
      ['/api/process/launches', 50],
    ]);
    expect(asked[0].body).toEqual({ launches: launches.slice(0, 200) });
    asked.length = 0;
    await liveApi().launchTargets(['bulk-1'], '2026-01-02T03:04:05.000Z');
    expect(asked[0].body).toEqual({ launches: ['bulk-1'], since: '2026-01-02T03:04:05.000Z' });
  });
});
