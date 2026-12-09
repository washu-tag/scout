import { afterEach, describe, expect, it, vi } from 'vitest';
import { INDEX_TTL, dicomTags, groupFiles, liveApi } from './live';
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

  it('reads the index again on the next page when the server answered with an older copy', async () => {
    vi.useFakeTimers({ toFake: ['Date'] });
    const sessions = { fields: ['id', 'label', 'project', 'subjectId'], rows: [] };
    const projects = { projects: [{ id: 'P1', name: 'One', role: 'owner' }] };
    let age = '90';
    const calls = stub({ '/api/projects': projects, '/api/sessions': sessions }, () => ({
      'x-index-age': age,
    }));
    const read = () => calls.filter((c) => c === '/api/sessions').length;
    const api = liveApi();
    await api.index();
    age = '0';
    await api.index();
    expect(read()).toBe(2);
    await api.index();
    expect(read()).toBe(2);
  });

  it('asks the server for a rebuilt index when told to, once', async () => {
    const calls = stub({
      '/api/projects': { projects: [{ id: 'P1', name: 'One', role: 'owner' }] },
      '/api/sessions': { fields: ['id', 'label', 'project', 'subjectId'], rows: [] },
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
