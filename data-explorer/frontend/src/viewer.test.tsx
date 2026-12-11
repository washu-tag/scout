import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { Ctx } from './ctx';
import { VIEWER_SLOW_MS, ViewerModal } from './explorer';
import type { Session } from './types';

describe("XNAT's viewer", () => {
  const session = {
    id: 'XNAT_E10161',
    label: 'S1_MR1',
    project: 'P1',
    subjectId: 'XNAT_S1',
  } as Session;
  const ctx = {
    api: {
      mode: 'live',
      xnatUrl: () => 'https://xnat.example.org',
      prepareViewer: async () => ({ viewable: true }),
    },
    me: { launchpadUrl: '', legacyXnat: true },
    toast: () => {},
  } as unknown as Ctx;

  afterEach(() => vi.useRealTimers());

  it('covers the frame until the viewer has loaded, and offers the legacy view if it is slow', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    render(<ViewerModal ctx={ctx} session={session} onClose={() => {}} />);
    const frame = await screen.findByTitle('XNAT viewer for S1_MR1');
    expect(screen.getByRole('status')).toHaveTextContent("Opening XNAT's viewer");
    await act(async () => {
      await vi.advanceTimersByTimeAsync(VIEWER_SLOW_MS);
    });
    await waitFor(() =>
      expect(screen.getByRole('status')).toHaveTextContent('Open in legacy view'),
    );
    fireEvent.load(frame);
    expect(screen.queryByRole('status')).toBeNull();
  });

  it('offers no legacy view without the legacy-xnat role', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const plain = { ...ctx, me: { launchpadUrl: '' } } as unknown as Ctx;
    render(<ViewerModal ctx={plain} session={session} onClose={() => {}} />);
    await screen.findByTitle('XNAT viewer for S1_MR1');
    await act(async () => {
      await vi.advanceTimersByTimeAsync(VIEWER_SLOW_MS);
    });
    await waitFor(() =>
      expect(screen.getByRole('status')).toHaveTextContent('XNAT is taking a while.'),
    );
    expect(screen.getByRole('status')).not.toHaveTextContent('legacy view');
    expect(screen.queryByRole('link', { name: /legacy view/i })).toBeNull();
  });
});
