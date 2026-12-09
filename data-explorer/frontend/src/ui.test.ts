import { act, renderHook } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { INACTIVE } from './inactive';
import { projectTile, useLoad } from './ui';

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
    expect(result.current).toEqual({ data: 'A', error: null, loading: false });

    rerender({ id: 'a', refresh: 1 });
    expect(result.current).toEqual({ data: 'A', error: null, loading: false });
    await act(async () => answer('A2'));
    expect(result.current.data).toBe('A2');

    rerender({ id: 'b', refresh: 1 });
    expect(result.current).toEqual({ data: null, error: null, loading: true });
  });
});
