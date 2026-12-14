import { renderHook, waitFor } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import type { Ctx } from './ctx';
import type { Run, Worklist, WorklistItem } from './types';
import { useRuns } from './worklists';

const run = (id: number, status: string, createdAgo: number): Run => ({
  id,
  session: 'E1',
  wrapperId: 4,
  status,
  at: Date.now() - createdAgo,
});

describe("a processing worklist's runs", () => {
  it('are read from every project, a few at a time', async () => {
    let going = 0;
    let most = 0;
    const asked: string[] = [];
    const api = {
      mode: 'live',
      runs: async (p: string) => {
        asked.push(p);
        most = Math.max(most, ++going);
        await new Promise((ok) => setTimeout(ok, 5));
        going--;
        return [{ ...run(1, 'Complete', 60_000), id: p, session: `E-${p}` }];
      },
    };
    const items = Array.from(
      { length: 30 },
      (_, i) => ({ id: `E-P${i}`, project: `P${i}`, state: 'todo' }) as WorklistItem,
    );
    const w = { kind: 'process', command: { wrapperId: 4 }, items } as unknown as Worklist;
    const known = { map: new Map(), missing: [], loading: false, error: null };
    const ctx = { api, me: { username: 'me' } } as unknown as Ctx;
    const { result } = renderHook(() => useRuns(ctx, w as never, known));
    await waitFor(() => expect(result.current.runs?.size).toBe(30));
    expect(asked).toHaveLength(30);
    expect(most).toBeLessThanOrEqual(6);
  });
});
