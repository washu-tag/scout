import { describe, expect, it } from 'vitest';
import type { Ctx } from './ctx';
import { attempts, reopenLabel, rowStatus, withFeed } from './downloadlist';
import { isLive, jobName, listFiles, type Feed } from './downloads';
import type { DownloadRecord, FileGroup, Scan, Session } from './types';

const record = (over: Partial<DownloadRecord> = {}): DownloadRecord => ({
  id: 'a',
  mode: 'folder',
  sessions: ['s1', 's2'],
  scanTypes: ['AXIAL CHEST 1.25MM'],
  formats: ['DICOM'],
  layout: 'project',
  simplified: true,
  created: '2026-12-08T23:50:00+00:00',
  status: 'started',
  ...over,
});
const feed = (over: Partial<Feed> = {}): Feed => ({
  messages: new Map(),
  held: new Set(),
  ...over,
});

describe('download liveness', () => {
  it('counts a held lock as alive however long since the tab last reported', () => {
    const f = feed({
      held: new Set(['a']),
      messages: new Map([['a', { id: 'a', status: 'running', heard: 0 }]]),
    });
    expect(isLive(f, 'a', 600_000)).toBe(true);
  });

  it('never counts a finished or cancelled download as alive, though its page is still open', () => {
    const f = (status: 'running' | 'done' | 'cancelled') =>
      feed({ held: new Set(['a']), messages: new Map([['a', { id: 'a', status, heard: 0 }]]) });
    expect(withFeed(record(), f('running')).live).toBe(true);
    expect(withFeed(record(), f('done'))).toMatchObject({ status: 'done', live: false });
    expect(withFeed(record(), f('cancelled')).live).toBe(false);
    expect(withFeed(record({ status: 'done' }), feed({ held: new Set(['a']) })).live).toBe(false);
  });

  it('shows what a finished download last reported, long after its page closed', () => {
    const f = feed({
      messages: new Map([['a', { id: 'a', status: 'done', filesDone: 12, heard: 0 }]]),
    });
    expect(withFeed(record({ status: 'running' }), f, 600_000)).toMatchObject({
      status: 'done',
      filesDone: 12,
      live: false,
    });
  });

  it('falls back to a recent report without a lock', () => {
    const f = feed({ messages: new Map([['a', { id: 'a', status: 'running', heard: 1000 }]]) });
    expect(isLive(f, 'a', 5000)).toBe(true);
    expect(isLive(f, 'a', 8000)).toBe(false);
    expect(isLive(f, 'b', 5000)).toBe(false);
  });
});

describe('download rows', () => {
  it('say a zip was handed to the browser, not that it started', () => {
    expect(rowStatus(record({ mode: 'zip' }), false)[0]).toBe('Sent to your browser');
    expect(rowStatus(record({ mode: 'part' }), false)[0]).toBe('Sent to your browser');
  });

  it('show a folder download as running only while its page is alive', () => {
    expect(rowStatus(record({ status: 'running' }), true)[0]).toBe('Downloading');
    expect(rowStatus(record({ status: 'running' }), false)[0]).toBe('Stopped');
    expect(rowStatus(record({ status: 'ready' }), false)[0]).toBe('Not started');
    expect(rowStatus(record({ status: 'paused' }), false)[0]).toBe('Paused');
    expect(rowStatus(record({ status: 'done' }), false)[0]).toBe('Finished');
  });

  it('offer Resume only when something was saved', () => {
    expect(reopenLabel(record({ status: 'running', filesDone: 3 }))).toBe('Resume');
    expect(reopenLabel(record({ status: 'ready' }))).toBe('Start');
    expect(reopenLabel(record({ status: 'done' }))).toBe('Open');
    expect(reopenLabel(record({ status: 'cancelled' }))).toBe('Start again');
  });

  it('number repeats of the same download, oldest first', () => {
    const rows = [
      record({ id: 'new', mode: 'zip', created: '2026-12-09T10:00:00Z' }),
      record({ id: 'other', mode: 'zip', formats: ['NIFTI'], created: '2026-12-09T09:30:00Z' }),
      record({ id: 'old', mode: 'zip', sessions: ['s2', 's1'], created: '2026-12-09T09:00:00Z' }),
      record({ id: 'folder', created: '2026-12-09T08:00:00Z' }),
    ];
    const n = attempts(rows);
    expect(n.get('old')).toEqual([1, 2]);
    expect(n.get('new')).toEqual([2, 2]);
    expect(n.has('other')).toBe(false);
    expect(n.has('folder')).toBe(false);
  });
});

describe('the folder a download writes', () => {
  const id = '3f2a9c1b-7d4e-4c1a-9b2e-5a6f7c8d9e0f';
  it('keeps its name on a later day, so a resume finds the files already saved', () => {
    const sessions = [{ label: 'A' }, { label: 'B' }] as Session[];
    expect(jobName(record({ id }), sessions)).toBe('data-explorer-2-sessions-2026-12-08-7c8d9e0f');
    expect(jobName(record({ id, sessions: ['s1'] }), [{ label: 'CT/1' } as Session])).toBe(
      'CT_1-7c8d9e0f',
    );
  });

  it("is its own for every download, so two never skip each other's files", () => {
    const sessions = [{ label: 'A' }, { label: 'B' }] as Session[];
    const other = 'c0ffee00-1111-4222-8333-444455556666';
    expect(jobName(record({ id }), sessions)).not.toBe(jobName(record({ id: other }), sessions));
    const ct = [{ label: 'CT1' } as Session];
    expect(jobName(record({ id, sessions: ['s1'] }), ct)).not.toBe(
      jobName(record({ id: other, sessions: ['s9'] }), ct),
    );
  });
});

describe('the files a folder download writes', () => {
  const session = (id: string, project: string, label: string) =>
    ({ id, project, label, subjectLabel: 'SUBJ' }) as Session;
  const ctx = {
    api: {
      scans: async () => [{ id: '3', type: 'T1', desc: 'T1' }] as Scan[],
      files: async (id: string) =>
        [
          {
            kind: 'scan',
            owner: '3',
            label: 'DICOM',
            files: [{ name: '1.dcm', path: `/files/${id}/1.dcm`, size: 10 }],
          },
        ] as FileGroup[],
      downloadUrl: (path: string) => path,
    },
  } as unknown as Ctx;
  const paths = async (sessions: Session[], layout = 'session') =>
    (await listFiles(ctx, record({ layout, scanTypes: ['T1'] }), sessions, () => {})).entries
      .sort((a, b) => a.url!.localeCompare(b.url!))
      .map((e) => e.path.join('/'));

  it('names each session by its label', async () => {
    expect(await paths([session('E1', 'A', 'MR1'), session('E2', 'B', 'MR2')])).toEqual([
      'MR1/scans/3-T1/DICOM/1.dcm',
      'MR2/scans/3-T1/DICOM/1.dcm',
    ]);
  });

  it('keeps sessions apart whose labels are the same as saved', async () => {
    const twins = [
      session('E1', 'A', 'MR1'),
      session('E2', 'B', 'MR1'),
      session('E3', 'C', 'mr:1'),
    ];
    const got = await paths([...twins, session('E4', 'C', 'mr_1')]);
    expect(new Set(got.map((p) => p.toLowerCase())).size).toBe(4);
    expect(got).toEqual([
      'MR1-E1/scans/3-T1/DICOM/1.dcm',
      'MR1-E2/scans/3-T1/DICOM/1.dcm',
      'mr_1-E3/scans/3-T1/DICOM/1.dcm',
      'mr_1-E4/scans/3-T1/DICOM/1.dcm',
    ]);
  });

  it('keeps sessions apart whose added IDs would give a name another session has', async () => {
    const got = await paths([
      session('E1', 'A', 'scan'),
      session('E2', 'B', 'scan'),
      session('E3', 'C', 'scan-E1'),
    ]);
    expect(new Set(got.map((p) => p.split('/')[0].toLowerCase())).size).toBe(3);
  });

  it('gives files whose names would be the same on disk names of their own, the same each time', async () => {
    const files = ['a:b.dcm', 'a?b.dcm', 'A_B.dcm', 'c.dcm'];
    const many = {
      ...ctx,
      api: {
        ...ctx.api,
        files: async (id: string) =>
          [
            {
              kind: 'scan',
              owner: '3',
              label: 'DICOM',
              files: files.map((name) => ({ name, path: `/files/${id}/${name}`, size: 10 })),
            },
          ] as FileGroup[],
      },
    } as unknown as Ctx;
    const once = async () =>
      (
        await listFiles(
          many,
          record({ layout: 'session', scanTypes: ['T1'] }),
          [session('E1', 'A', 'MR1')],
          () => {},
        )
      ).entries.map((e) => e.path.join('/'));
    const got = await once();
    expect(new Set(got.map((p) => p.toLowerCase())).size).toBe(4);
    expect(got).toContain('MR1/scans/3-T1/DICOM/c.dcm');
    expect(await once()).toEqual(got);
  });

  it('keeps projects apart in the project layout without renaming', async () => {
    expect(await paths([session('E1', 'A', 'MR1'), session('E2', 'B', 'MR1')], 'project')).toEqual([
      'A/SUBJ/MR1/scans/3-T1/DICOM/1.dcm',
      'B/SUBJ/MR1/scans/3-T1/DICOM/1.dcm',
    ]);
  });
});
