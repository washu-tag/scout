import { act, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { Ctx } from './ctx';
import { DownloadsPage } from './downloads';
import { sampleApi } from './sample';
import type { Api, DownloadRecord, Session } from './types';
import { DownloadModal } from './views';

const realTimeout = globalThis.setTimeout;
const tick = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));
// Lets a message from another page's BroadcastChannel arrive while the clock is fake.
const arrive = async () => {
  await act(() => new Promise<void>((r) => realTimeout(r, 30)));
  await tick(0);
};

const LOCK = 'data-explorer-download:';
let held: Set<string>;
let tab: BroadcastChannel;
beforeEach(() => {
  held = new Set();
  Object.defineProperty(navigator, 'locks', {
    configurable: true,
    value: { query: async () => ({ held: [...held].map((name) => ({ name })), pending: [] }) },
  });
  tab = new BroadcastChannel('data-explorer-downloads');
  vi.useFakeTimers();
});
afterEach(() => {
  vi.useRealTimers();
  tab.close();
  delete (navigator as { locks?: unknown }).locks;
  vi.unstubAllGlobals();
});

const ctxOf = (api: Partial<Api>, byId = new Map<string, Session>()) =>
  ({
    api,
    byId,
    nav: () => {},
    toast: () => {},
    toggleSel: () => {},
  }) as unknown as Ctx;

describe('the download dialog', () => {
  it.each([
    ['done', 'Download finished'],
    ['cancelled', 'Download cancelled'],
  ])('stays %s after the download tab closes', async (status, heading) => {
    vi.stubGlobal('showDirectoryPicker', () => {});
    vi.stubGlobal('open', () => null);
    const api = { ...sampleApi(), mode: 'live' as const };
    const index = api.index();
    await tick(1000);
    const sessions = (await index).sessions.slice(0, 2);
    const ctx = ctxOf(api, new Map(sessions.map((s) => [s.id, s])));
    render(<DownloadModal ctx={ctx} ids={sessions.map((s) => s.id)} onClose={() => {}} />);
    await tick(3000);
    let id = '';
    const create = api.createDownload;
    api.createDownload = (plan) => {
      id = plan.id!;
      return create(plan);
    };
    fireEvent.click(screen.getByRole('button', { name: 'To a folder' }));
    expect(
      screen.getByRole('heading', { name: 'Your download opened in a new tab' }),
    ).toBeVisible();

    held.add(LOCK + id);
    tab.postMessage({ id, status: 'running', filesDone: 3, filesTotal: 12 });
    await arrive();
    held.delete(LOCK + id);
    tab.postMessage({ id, status, filesDone: 12, filesTotal: 12 });
    await arrive();
    expect(screen.getByRole('heading', { name: heading })).toBeVisible();

    await tick(30_000);
    expect(screen.getByRole('heading', { name: heading })).toBeVisible();
    expect(screen.queryByText(/close this and keep working/)).toBeNull();
    if (status === 'done') expect(screen.getByText('12 files saved.')).toBeVisible();
  });
});

const record = (over: Partial<DownloadRecord> = {}): DownloadRecord => ({
  id: 'a',
  mode: 'folder',
  sessions: ['s1', 's2'],
  scanTypes: ['AXIAL CHEST 1.25MM'],
  formats: ['DICOM'],
  layout: 'session',
  simplified: true,
  created: new Date().toISOString(),
  status: 'running',
  filesDone: 3,
  filesTotal: 12,
  bytesDone: 3000,
  bytesTotal: 12000,
  ...over,
});

describe('the downloads list', () => {
  it('stops saying a download runs in another tab soon after that tab closes', async () => {
    held.add(LOCK + 'a');
    render(<DownloadsPage ctx={ctxOf({ listDownloads: async () => [record()] })} />);
    await tick(0);
    tab.postMessage({ id: 'a', status: 'running', bytesDone: 4000, bytesTotal: 12000 });
    await arrive();
    await tick(1000);
    expect(screen.getByText(/running in another tab/)).toBeInTheDocument();

    held.delete(LOCK + 'a');
    await tick(2500);
    expect(screen.queryByText(/in another tab/)).toBeNull();
    expect(screen.getByText('Stopped')).toBeInTheDocument();
  });

  it.each([
    ['', 2000],
    [', though the list never saw its lock', 0],
  ])('shows where a download stopped once its tab closes%s', async (_, runs) => {
    let saved = record({ status: 'started', filesDone: 0, bytesDone: 0 });
    const listDownloads = vi.fn(async () => [saved]);
    render(<DownloadsPage ctx={ctxOf({ listDownloads })} />);
    await tick(0);
    expect(screen.getByText('Not started')).toBeInTheDocument();

    held.add(LOCK + 'a');
    saved = record({ status: 'running', bytesDone: 6000 });
    tab.postMessage({ id: 'a', status: 'running', bytesDone: 7000, bytesTotal: 12000 });
    await arrive();
    expect(screen.getByText(/running in another tab/)).toBeInTheDocument();
    await tick(runs);

    held.delete(LOCK + 'a');
    await tick(2000);
    expect(screen.queryByText(/in another tab/)).toBeNull();
    expect(screen.getByText('Stopped')).toBeInTheDocument();
    expect(screen.getByText('50%')).toBeInTheDocument();
  });

  it.each([
    ['still loading', () => new Promise<DownloadRecord[]>(() => {})],
    ['failed', () => Promise.reject(new Error('The server did not answer.'))],
  ])('keeps its rows while a refresh is %s', async (_, later) => {
    const rows = [record({ status: 'done' }), record({ id: 'b', status: 'cancelled' })];
    const listDownloads = vi.fn(async () => rows);
    render(<DownloadsPage ctx={ctxOf({ listDownloads })} />);
    await tick(0);
    expect(screen.getByText('Finished')).toBeInTheDocument();
    expect(screen.getByText('Cancelled')).toBeInTheDocument();

    listDownloads.mockImplementation(later);
    await tick(15_000);
    expect(listDownloads).toHaveBeenCalledTimes(2);
    expect(screen.getByText('Finished')).toBeInTheDocument();
    expect(screen.getByText('Cancelled')).toBeInTheDocument();
    expect(screen.queryByText(/^Loading/)).toBeNull();
    expect(screen.queryByText(/did not answer/)).toBeNull();
  });

  it('shows a download as finished once its tab says so, and then stops looking', async () => {
    const query = vi.spyOn(navigator.locks, 'query');
    held.add(LOCK + 'a');
    render(<DownloadsPage ctx={ctxOf({ listDownloads: async () => [record()] })} />);
    await tick(0);
    held.delete(LOCK + 'a');
    tab.postMessage({ id: 'a', status: 'done', filesDone: 12, filesTotal: 12 });
    await arrive();
    await tick(2500);
    expect(screen.getByText('Finished')).toBeInTheDocument();
    expect(screen.queryByText(/in another tab/)).toBeNull();

    const looks = query.mock.calls.length;
    await tick(10_000);
    expect(query.mock.calls.length).toBe(looks);
    expect(screen.getByText('Finished')).toBeInTheDocument();
  });
});
