import { act, renderHook, waitFor } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import type { Ctx } from './ctx';
import type { Scan, Session } from './types';
import { useSessionFiles } from './downloadmodal';

const sessions = (n: number, from = 0) =>
  Array.from({ length: n }, (_, i) => ({ id: `E${from + i}` }) as Session);

/** An API whose scan lists answer only when ``answer`` is called. */
function slowApi() {
  const asked: string[] = [];
  const waiting: (() => void)[] = [];
  const api = {
    scans: (id: string) => {
      asked.push(id);
      return new Promise<Scan[]>((ok) => waiting.push(() => ok([{ id: '1', type: 'T1' } as Scan])));
    },
    files: async () => [],
  };
  const answer = () => act(async () => waiting.splice(0).forEach((ok) => ok()));
  return { ctx: { api } as unknown as Ctx, asked, answer };
}

describe("the download dialog's check of each session", () => {
  it('stops asking XNAT once the dialog closes', async () => {
    const { ctx, asked, answer } = slowApi();
    const list = sessions(20);
    const { unmount } = renderHook(() => useSessionFiles(ctx, list));
    await waitFor(() => expect(asked).toHaveLength(6));
    unmount();
    await answer();
    await answer();
    expect(asked).toHaveLength(6);
  });

  it('starts over for other sessions, and stops asking about the first ones', async () => {
    const { ctx, asked, answer } = slowApi();
    const { result, rerender } = renderHook(({ list }) => useSessionFiles(ctx, list), {
      initialProps: { list: sessions(20) },
    });
    await waitFor(() => expect(asked).toHaveLength(6));
    await answer();
    await waitFor(() => expect(result.current.checked).toBe(6));
    rerender({ list: sessions(2, 100) });
    expect(result.current).toMatchObject({ checked: 0, loading: true, data: null });
    await answer();
    await waitFor(() => expect(result.current.loading).toBe(false));
    expect(result.current.checked).toBe(2);
    expect(asked).toHaveLength(14);
  });
});

describe('the scan types of more sessions than are checked', () => {
  it('come from XNAT for every session, with the sample kept for sizes', async () => {
    const asked: string[][] = [];
    const api = {
      scans: async () => [{ id: '1', type: 'T1', desc: 'T1', frames: 10 } as Scan],
      files: async () => [],
      scanTypes: async (ids: string[]) => {
        asked.push(ids);
        return {
          types: [
            { type: 'T1', sessions: 400, scans: 410 },
            { type: 'RARE', sessions: 1, scans: 2 },
          ],
          partial: ['xnat:ctSessionData'],
        };
      },
    };
    const list = sessions(400);
    const { result } = renderHook(() => useSessionFiles({ api } as unknown as Ctx, list));
    await waitFor(() => expect(result.current.loading).toBe(false));
    await waitFor(() => expect(result.current.data?.types.map(([k]) => k)).toContain('RARE'));
    expect(asked[0]).toHaveLength(400);
    const [, rare] = result.current.data!.types.find(([k]) => k === 'RARE')!;
    expect(rare).toMatchObject({ sessions: 1, scans: 2, exact: true, routine: false });
    expect(result.current.data?.partial).toEqual(['xnat:ctSessionData']);
  });
});
