import { describe, expect, it } from 'vitest';
import {
  attempts,
  isLive,
  jobName,
  reopenLabel,
  rowStatus,
  withFeed,
  type Feed,
} from './downloads';
import type { DownloadRecord, Session } from './types';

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
  it('keeps its name on a later day, so a resume finds the files already saved', () => {
    const sessions = [{ label: 'A' }, { label: 'B' }] as Session[];
    expect(jobName(record(), sessions)).toBe('data-explorer-2-sessions-2026-12-08');
    expect(jobName(record({ sessions: ['s1'] }), [{ label: 'CT/1' } as Session])).toBe('CT_1');
  });

  it('is a new one for a download made again', () => {
    const sessions = [{ label: 'A' }, { label: 'B' }] as Session[];
    expect(jobName(record(), sessions, 1)).toBe('data-explorer-2-sessions-2026-12-08');
    expect(jobName(record(), sessions, 2)).toBe('data-explorer-2-sessions-2026-12-08-2');
    expect(jobName(record({ sessions: ['s1'] }), [{ label: 'CT/1' } as Session], 3)).toBe('CT_1-3');
  });
});
