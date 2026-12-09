import { act, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { Ctx } from './ctx';
import { sampleApi } from './sample';
import type { Api, Session } from './types';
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
