import { describe, expect, it } from 'vitest';
import { ms, when } from './process';
import { newestFirst } from './runs';
import type { Run } from './types';

describe('run times', () => {
  it('reads XNAT times, and an unreadable one as none', () => {
    expect(when('2026-12-01 10:00:00')).toBe(new Date('2026-12-01T10:00:00').toISOString());
    expect(when(0)).toBe(new Date(0).toISOString());
    expect(when('not a time')).toBe('');
    expect(ms('not a time')).toBe(0);
  });

  it('sorts runs with unreadable times last', () => {
    const runs = [
      { id: 1, at: 'not a time' },
      { id: 2, at: '2026-12-01 10:00:00' },
      { id: 3, at: '', launched: 'never' },
    ] as Run[];
    expect([...runs].sort(newestFirst).map((r) => r.id)).toEqual([2, 3, 1]);
  });
});
