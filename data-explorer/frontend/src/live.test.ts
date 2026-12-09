import { afterEach, describe, expect, it, vi } from 'vitest';
import { INDEX_TTL, groupFiles, liveApi } from './live';
import type { Prearchived, Scan, Session } from './types';

afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

function stub(routes: Record<string, unknown>) {
  const calls: string[] = [];
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string) => {
      calls.push(url);
      const path = url.split('?')[0];
      if (!(path in routes))
        return new Response(JSON.stringify({ detail: 'Not found' }), { status: 404 });
      return new Response(JSON.stringify(routes[path]), { status: 200 });
    }),
  );
  return calls;
}

describe('live XNAT', () => {
  it('builds the session index from the compact listing', async () => {
    stub({
      '/api/projects': { projects: [{ id: 'P1', name: 'One', role: 'owner' }] },
      '/api/sessions': {
        fields: ['id', 'label', 'project', 'subjectId', 'inserted', 'modality'],
        rows: [
          ['E1', 'S1_CT', 'P1', 'S1', '2020-01-01', 'CT'],
          ['E2', 'S2_MR', 'P1', 'S2', '2021-01-01', 'MR'],
        ],
      },
    });
    const index = await liveApi().index();
    expect(index.sessions[1]).toMatchObject({
      id: 'E2',
      label: 'S2_MR',
      subjectId: 'S2',
      modality: 'MR',
    });
    expect(index.projects[0]).toMatchObject({
      id: 'P1',
      subjects: 2,
      sessions: 2,
      lastAdded: '2021-01-01',
    });
  });

  it('reads the index and subject lists again once a minute old, or after an archive', async () => {
    vi.useFakeTimers({ toFake: ['Date'] });
    const rows = [['E1', 'S1_MR', 'P1', 'S1']];
    const subjects = [{ ID: 'S1' }];
    const calls = stub({
      '/api/projects': { projects: [{ id: 'P1', name: 'One', role: 'owner' }] },
      '/api/sessions': { fields: ['id', 'label', 'project', 'subjectId'], rows },
      '/api/xnat/data/projects/P1/subjects': { ResultSet: { Result: subjects } },
      '/api/incoming/P1/1/N/archive': { archived: 'N' },
    });
    const read = () => calls.filter((c) => c === '/api/sessions').length;
    const api = liveApi();
    await api.subjects('P1');
    vi.setSystemTime(Date.now() + INDEX_TTL - 1);
    await api.subjects('P1');
    expect(read()).toBe(1);

    rows.push(['E2', 'S2_MR', 'P1', 'S2']);
    subjects.push({ ID: 'S2' });
    vi.setSystemTime(Date.now() + 1);
    expect((await api.subjects('P1')).find((s) => s.id === 'S2')?.sessions).toEqual(['E2']);
    expect((await api.index()).sessions.map((s) => s.id)).toEqual(['E1', 'E2']);
    expect(read()).toBe(2);

    await api.archiveIncoming({ project: 'P1', timestamp: '1', name: 'N' } as Prearchived, {
      merge: false,
    });
    await api.index();
    expect(read()).toBe(3);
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
      { tag: '(0008,0060)', parent: '', vr: 'CS', value: 'CT', name: 'Modality' },
      { tag: '(0008,1110)', parent: '', vr: 'SQ', value: '', name: 'ReferencedStudySequence' },
      {
        tag: '(0008,1155)',
        parent: '(0008,1110)',
        vr: 'UI',
        value: '1.2.3',
        name: 'ReferencedSOPInstanceUID',
      },
    ]);
  });

  it('reads the index again on the next page when the server answered with an older copy', async () => {
    vi.useFakeTimers({ toFake: ['Date'] });
    const sessions = { fields: ['id', 'label', 'project', 'subjectId'], rows: [], age: 90 };
    const projects = { projects: [{ id: 'P1', name: 'One', role: 'owner' }], age: 90 };
    const calls = stub({ '/api/projects': projects, '/api/sessions': sessions });
    const read = () => calls.filter((c) => c === '/api/sessions').length;
    const api = liveApi();
    await api.index();
    sessions.age = 0;
    projects.age = 0;
    await api.index();
    expect(read()).toBe(2);
    await api.index();
    expect(read()).toBe(2);
  });

  it('asks the server for a rebuilt index when told to, once', async () => {
    const calls = stub({
      '/api/projects': { projects: [{ id: 'P1', name: 'One', role: 'owner' }], age: 0 },
      '/api/sessions': { fields: ['id', 'label', 'project', 'subjectId'], rows: [], age: 0 },
    });
    const api = liveApi();
    await api.index();
    await api.index(true);
    await api.index();
    expect(calls.filter((c) => c.startsWith('/api/sessions'))).toEqual([
      '/api/sessions',
      '/api/sessions?fresh=true',
    ]);
    expect(calls.filter((c) => c.startsWith('/api/projects'))).toEqual([
      '/api/projects',
      '/api/projects?fresh=true',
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

  it('keeps worklists in this browser when the site has no database', async () => {
    stub({ '/api/me': { username: 'u', name: 'U', sharedWorklists: false } });
    const api = liveApi();
    await api.me();
    expect(api.listsWhere()).toBe('browser');
    expect(api.downloadId()).toMatch(/^local-/);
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
