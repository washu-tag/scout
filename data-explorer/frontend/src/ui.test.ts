import { act, renderHook } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { INACTIVE } from './inactive';
import {
  WAIT_FAST_FOR_MS,
  WAIT_FAST_MS,
  WAIT_SLOW_MS,
  projectTile,
  useLoad,
  usePoll,
  useWaitMs,
} from './ui';

describe('projectTile', () => {
  it('gives every project the user can open one colour, whatever its modality', () => {
    for (const role of ['owner', 'member', 'collaborator'] as const)
      expect(projectTile({ id: 'P1', role })).toEqual({ tone: 'indigo', icon: 'folder' });
  });

  it('shows a project the user cannot open as a gray lock', () => {
    expect(projectTile({ id: 'P1', role: 'none' })).toEqual({ tone: 'slate', icon: 'lock' });
  });

  it('shows Inactive projects as a stack in the same colour', () => {
    expect(projectTile({ id: INACTIVE, role: 'none' })).toEqual({ tone: 'indigo', icon: 'layers' });
  });
});

describe('useLoad', () => {
  it('shows nothing while new deps load, and what it has while a refresh loads', async () => {
    let answer: (v: string) => void = () => {};
    const fn = () => new Promise<string>((r) => (answer = r));
    const { result, rerender } = renderHook(({ id, refresh }) => useLoad(fn, [id], { refresh }), {
      initialProps: { id: 'a', refresh: 0 },
    });
    await act(async () => answer('A'));
    expect(result.current).toEqual({ data: 'A', error: null, loading: false, busy: false });

    rerender({ id: 'a', refresh: 1 });
    expect(result.current).toEqual({ data: 'A', error: null, loading: false, busy: true });
    await act(async () => answer('A2'));
    expect(result.current).toMatchObject({ data: 'A2', busy: false });

    rerender({ id: 'b', refresh: 1 });
    expect(result.current).toEqual({ data: null, error: null, loading: true, busy: true });
  });
});

describe('polling', () => {
  it('skips a turn while the last read is still out, and waits less at first', async () => {
    vi.useFakeTimers();
    try {
      const fn = vi.fn();
      let busy = true;
      renderHook(() => usePoll(fn, 1000, () => busy));
      await act(() => vi.advanceTimersByTimeAsync(2500));
      expect(fn).not.toHaveBeenCalled();
      busy = false;
      await act(() => vi.advanceTimersByTimeAsync(1000));
      expect(fn).toHaveBeenCalledTimes(1);
      const { result } = renderHook(() => useWaitMs(true));
      expect(result.current).toBe(WAIT_FAST_MS);
      await act(() => vi.advanceTimersByTimeAsync(WAIT_FAST_FOR_MS));
      expect(result.current).toBe(WAIT_SLOW_MS);
    } finally {
      vi.useRealTimers();
    }
  });
});
