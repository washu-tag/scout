import { afterEach, describe, expect, it, vi } from 'vitest';
import { FRESH_MS, dicomTags, groupFiles, liveApi } from './live';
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
  it('reads a frame count of 0 as unknown', async () => {
    stub({
      '/api/xnat/data/experiments/E1/scans': {
        ResultSet: {
          Result: [
            { ID: '3', type: 'T1', frames: '176' },
            { ID: '32000', type: 'SEG', frames: '0', xsiType: 'xnat:segScanData' },
          ],
        },
      },
    });
    expect((await liveApi().scans('E1')).map((s) => s.frames)).toEqual([176, null]);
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

  it("reads a scan's DICOM header, with sequence items under their sequence", async () => {
    const calls = stub({
      '/api/xnat/data/services/dicomdump': {
        ResultSet: {
          Result: [
            { tag1: '(0008,0060)', tag2: '', vr: 'CS', value: 'CT', desc: 'Modality' },
            {
              tag1: '(0008,1110)',
              tag2: '(0008,1110)',
              vr: 'SQ',
              value: '',
              desc: 'ReferencedStudySequence',
            },
            {
              tag1: '(0008,1110)',
              tag2: '(0008,1155)',
              vr: 'UI',
              value: '1.2.3',
              desc: 'ReferencedSOPInstanceUID',
            },
          ],
        },
      },
    });
    const session = { id: 'E1', project: 'P1' } as Session;
    const tags = await liveApi().dicomHeader(session, { id: '2' } as Scan);
    expect(decodeURIComponent(calls[0])).toBe(
      '/api/xnat/data/services/dicomdump?src=/archive/projects/P1/experiments/E1/scans/2',
    );
    expect(tags).toEqual([
      { tag: '(0008,0060)', vr: 'CS', value: 'CT', name: 'Modality' },
      {
        tag: '(0008,1110)',
        vr: 'SQ',
        value: '',
        name: 'ReferencedStudySequence',
        items: [
          [{ tag: '(0008,1155)', vr: 'UI', value: '1.2.3', name: 'ReferencedSOPInstanceUID' }],
        ],
      },
    ]);
  });

  it('asks once for the same data, and again after a failure', async () => {
    const calls = stub({ '/api/projects': { projects: [] } });
    const api = liveApi();
    await Promise.all([api.projects(), api.projects()]);
    expect(calls).toEqual(['/api/projects']);
    await expect(api.prearchive()).rejects.toMatchObject({ status: 404 });
    await expect(api.prearchive()).rejects.toMatchObject({ status: 404 });
    expect(calls.filter((c) => c.startsWith('/api/xnat/data/prearchive'))).toHaveLength(2);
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
      { id: 'OLD', name: 'Old', role: 'owner', inactive: true },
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

  it('shows one subject per label in Inactive projects when the site merges them', async () => {
    serve({
      'GET /api/me': { username: 'u', name: 'U', mergeInactiveSubjects: true },
      'GET /api/projects/~inactive/subjects': {
        total: 3,
        page: 1,
        size: 50,
        rows: [
          { id: 'S1', label: 'PAT1' },
          { id: 'S7', label: 'PAT1' },
          { id: 'S2', label: 'PAT2' },
        ],
      },
    });
    const api = liveApi();
    await api.me();
    const page = await api.projectSubjects('~inactive', {});
    expect(page.rows.map((s) => s.id)).toEqual(['label:PAT1', 'label:PAT2']);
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
        body: { sessions: ['E1'], scans: [{ session: 'E2', scan: '3' }], inputs: { x: '1' } },
      },
    ]);
  });

  it('never asks for a listing of every session', async () => {
    const hits = serve({
      'GET /api/me': { username: 'u', name: 'U', sharedWorklists: true },
      'GET /api/projects': projects,
      'GET /api/projects/counts': { counts: {}, built: 0 },
      'GET /api/projects/P1/sessions': { total: 0, page: 1, size: 50, rows: [] },
      'GET /api/projects/P1/subjects': { total: 0, page: 1, size: 50, rows: [] },
      'GET /api/projects/P1/subjects/S1/sessions': { rows: [] },
      'POST /api/sessions/lookup': { sessions: [] },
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
    let users = [{ login: 'bob', displayname: 'Members', GROUP_ID: 'P1_member', firstname: 'Bob' }];
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string, init?: RequestInit) => {
        calls.push([
          init?.method || 'GET',
          url,
          init?.body ? JSON.parse(String(init.body)) : undefined,
        ]);
        if (url.startsWith('/api/xnat/data/projects/P1/users'))
          return new Response(JSON.stringify({ ResultSet: { Result: users } }));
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
    users = [
      { login: 'bob', displayname: 'Collaborators', GROUP_ID: 'P1_collaborator', firstname: 'Bob' },
    ];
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
        if (url.startsWith('/api/xnat/data/prearchive/projects/P1/'))
          return new Response(
            JSON.stringify({
              ResultSet: {
                Result: [
                  {
                    id: '2',
                    date: '2026-01-01 10:02',
                    entry: 'Session already exists with matching files.\n',
                  },
                  { id: '1', date: '2026-01-01 10:01', entry: 'Built.' },
                ],
              },
            }),
          );
        if (url.startsWith('/api/xnat/data/prearchive/projects'))
          return new Response(
            JSON.stringify({
              ResultSet: {
                Result: [
                  {
                    project: 'P1',
                    timestamp: '20260101_101010123',
                    name: 'S1 MR',
                    status: 'CONFLICT',
                    url: '/prearchive/projects/P1/20260101_101010123/S1_MR',
                  },
                ],
              },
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

describe("XNAT's file listing", () => {
  it('groups files by resource, scans first', () => {
    const groups = groupFiles([
      { URI: '/data/experiments/E1/resources/SNAPSHOTS/files/a.gif', Size: '5' },
      {
        URI: '/data/experiments/E1/scans/2/resources/DICOM/files/b%201.dcm',
        Size: '10',
        collection: 'DICOM',
      },
      {
        URI: '/data/experiments/E1/scans/2/resources/DICOM/files/c.dcm',
        Size: '20',
        collection: 'DICOM',
      },
      { URI: '/somewhere/else', Size: '1' },
    ]);
    expect(groups.map((g) => [g.kind, g.owner, g.label, g.size, g.files.length])).toEqual([
      ['scan', '2', 'DICOM', 30, 2],
      ['session', '', 'SNAPSHOTS', 5, 1],
    ]);
    expect(groups[0].files[0]).toEqual({
      name: 'b 1.dcm',
      size: 10,
      path: '/data/experiments/E1/scans/2/resources/DICOM/files/b%201.dcm',
    });
  });
});

describe("XNAT's DICOM dump", () => {
  const row = (tag1: string, tag2: string, vr: string, value: string, desc: string) => ({
    tag1,
    tag2,
    vr,
    value,
    desc,
  });
  const ref = (uid: string) => [
    row('(0008,1140)', '(0008,1140)', 'SQ', '', 'ReferencedImageSequence'),
    row('(0008,1140)', '(0008,1150)', 'UI', '1.2.840.10008.5.1.4.1.1.2', 'ReferencedSOPClassUID'),
    row('(0008,1140)', '(0008,1155)', 'UI', uid, 'ReferencedSOPInstanceUID'),
  ];

  it('starts an item at each repeat of the sequence row', () => {
    const tags = dicomTags([
      row('(0008,0060)', '', 'CS', 'CT', 'Modality'),
      ...ref('1.2.3.1'),
      ...ref('1.2.3.2'),
      row('(0010,0010)', '', 'PN', 'P1', 'PatientName'),
    ]);
    expect(tags.map((t) => t.tag)).toEqual(['(0008,0060)', '(0008,1140)', '(0010,0010)']);
    expect(tags[1]).toMatchObject({ vr: 'SQ', name: 'ReferencedImageSequence' });
    expect(tags[1].items!.map((item) => item.map((t) => [t.tag, t.value]))).toEqual([
      [
        ['(0008,1150)', '1.2.840.10008.5.1.4.1.1.2'],
        ['(0008,1155)', '1.2.3.1'],
      ],
      [
        ['(0008,1150)', '1.2.840.10008.5.1.4.1.1.2'],
        ['(0008,1155)', '1.2.3.2'],
      ],
    ]);
  });

  it("decodes XNAT's HTML escaping into plain text", () => {
    const tags = dicomTags([
      row('(0008,0080)', '', 'LO', 'Barnes-Jewish H&ocirc;pital &amp; Clinic', ''),
      row('(0008,1010)', '', 'SH', 'O&#39;Neil&#x2019;s CT', 'StationName'),
      row('(0008,103E)', '', 'LO', 'R&D <b>bold</b> & more', 'SeriesDescription'),
      row('(0010,4000)', '', 'LT', '&lt;img src=x onerror=alert(1)&gt;', 'Patient&#39;s Comments'),
    ]);
    expect(tags.map((t) => t.value)).toEqual([
      'Barnes-Jewish Hôpital & Clinic',
      "O'Neil’s CT",
      'R&D <b>bold</b> & more',
      '<img src=x onerror=alert(1)>',
    ]);
    expect(tags[3].name).toBe("Patient's Comments");
    expect(document.querySelector('img')).toBeNull();
  });

  it('reads a sequence row with no item rows as an empty sequence', () => {
    expect(
      dicomTags([row('(0008,1111)', '', 'SQ', '', 'ReferencedPerformedProcedureStepSequence')]),
    ).toEqual([
      {
        tag: '(0008,1111)',
        vr: 'SQ',
        value: '',
        name: 'ReferencedPerformedProcedureStepSequence',
        items: [],
      },
    ]);
  });

  it('keeps a sequence inside an item as one row, since XNAT stops one level down', () => {
    const [shared] = dicomTags([
      row('(5200,9229)', '(5200,9229)', 'SQ', '', 'SharedFunctionalGroupsSequence'),
      { tag1: '(5200,9229)', tag2: '(0028,9110)', vr: 'SQ', desc: 'PixelMeasuresSequence' },
      row('(5200,9229)', '(0020,9116)', 'SQ', '', 'PlaneOrientationSequence'),
    ]);
    expect(shared.items).toEqual([
      [
        { tag: '(0028,9110)', vr: 'SQ', value: '', name: 'PixelMeasuresSequence' },
        { tag: '(0020,9116)', vr: 'SQ', value: '', name: 'PlaneOrientationSequence' },
      ],
    ]);
  });

  it("gathers a Siemens CSA header's fields under the header's tag", () => {
    const desc = 'Siemens CSA Image Instance Shadow Header';
    const tags = dicomTags([
      row('(0029,1008)', '', 'CS', 'IMAGE NUM 4', ''),
      row('(0029,1010)', 'EchoLinePosition', 'IS', '128', desc),
      row('(0029,1010)', 'B_value', 'IS', '1000', desc),
      row('(0029,1020)', 'MrPhoenixProtocol', 'UN', '', 'Siemens CSA Image Series Shadow Header'),
    ]);
    expect(tags.map((t) => [t.tag, t.name, t.fields?.length])).toEqual([
      ['(0029,1008)', '', undefined],
      ['(0029,1010)', desc, 2],
      ['(0029,1020)', 'Siemens CSA Image Series Shadow Header', 1],
    ]);
    expect(tags[1].items).toBeUndefined();
    expect(tags[1].fields![1]).toEqual({ tag: '', vr: 'IS', value: '1000', name: 'B_value' });
  });
});
