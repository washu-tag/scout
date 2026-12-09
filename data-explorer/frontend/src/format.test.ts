import { describe, expect, it } from 'vitest';
import { fmt, parseDate, reflow, sortedBy, stripLabel, summarize } from './format';
import type { Session } from './types';

describe('formatting', () => {
  it('formats dates and sizes', () => {
    expect(fmt.date('2026-11-05')).toBe('Nov 5, 2026');
    expect(fmt.date('')).toBe('—');
    expect(fmt.bytes(1_530_000)).toBe('1.5 MB');
    expect(fmt.bytes(512)).toBe('512 B');
    expect(fmt.plural(1, 'session')).toBe('1 session');
    expect(fmt.plural(1200, 'session')).toBe('1,200 sessions');
  });

  it('says how far apart two dates are', () => {
    expect(fmt.gap('2026-11-02', '2026-11-02')).toBe('same day');
    expect(fmt.gap('2026-11-02', '2026-11-05')).toBe('3 days');
    expect(fmt.gap('2026-10-01', '2026-11-02')).toBe('5 weeks');
    expect(fmt.gap('2024-09-28', '2025-04-07')).toBe('6 months');
    expect(fmt.gap('2025-04-07', '2026-03-29')).toBe('12 months');
    expect(fmt.gap('2023-02-05', '2026-11-02')).toBe('3.7 years');
    expect(fmt.gap('2024-01-01', '2026-01-01')).toBe('2 years');
    expect(fmt.gap('', '2026-11-02')).toBe('');
  });

  it('cleans up report text', () => {
    expect(stripLabel('IMPRESSION: Normal study.', 'impression')).toBe('Normal study.');
    expect(stripLabel('Normal study.', 'impression')).toBe('Normal study.');
    expect(stripLabel('  Impression :\n Normal.', 'impression')).toBe('Normal.');
    expect(stripLabel('Impressionistic.', 'impression')).toBe('Impressionistic.');
    expect(stripLabel('a.b: c', 'a+b')).toBe('a.b: c');
    expect(
      reflow(
        'EXAMINATION: Thorax PET-CT focusing on metabolic\nactivity and anatomy.\n\nFINDINGS:\nThe lungs are clear\n(no nodules).',
      ),
    ).toEqual([
      'EXAMINATION: Thorax PET-CT focusing on metabolic activity and anatomy.',
      'FINDINGS:',
      'The lungs are clear (no nodules).',
    ]);
    expect(reflow('Lungs: Clear.\nMediastinum: Normal.')).toEqual([
      'Lungs: Clear.',
      'Mediastinum: Normal.',
    ]);
    expect(reflow('Lungs: Clear\n\nno pleural effusion.')).toEqual([
      'Lungs: Clear',
      'no pleural effusion.',
    ]);
  });

  it('reads XNAT dates with or without a time', () => {
    expect(parseDate('2026-11-05 14:30:00')?.getHours()).toBe(14);
    expect(parseDate('not a date')).toBeNull();
  });

  it('summarizes a project from its sessions', () => {
    const now = new Date();
    const thisMonth = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}-01`;
    const session = (id: string, modality: string, inserted: string) =>
      ({ id, modality, inserted }) as Session;
    const s = summarize(
      [
        session('1', 'CT', thisMonth),
        session('2', 'CT', '2001-01-01'),
        session('3', 'MR', thisMonth),
      ],
      2,
    );
    expect(s).toMatchObject({
      subjects: 2,
      sessions: 3,
      lastAdded: thisMonth,
      modalities: ['CT', 'MR'],
    });
    expect(s.months[11]).toBe(2);
  });
});

describe('sorting', () => {
  const by = (list: string[], dir: number) => sortedBy(list, (x) => x, dir);

  it('orders numbers by value, lower case first, and empty values first going up', () => {
    const labels = ['S10', 'b', '', 'S2', 'B', 'S1', 'a', 'A'];
    expect(by(labels, 1)).toEqual(['', 'a', 'A', 'b', 'B', 'S1', 'S2', 'S10']);
    expect(by(labels, -1)).toEqual(['S10', 'S2', 'S1', 'B', 'b', 'A', 'a', '']);
  });

  it('keeps the list order among equal keys, either way', () => {
    const list = [
      { key: 'S1', n: 1 },
      { key: 'S2', n: 2 },
      { key: 'S01', n: 3 },
      { key: 'S1', n: 4 },
    ];
    const order = (dir: number) => sortedBy(list, (x) => x.key, dir).map((x) => x.n);
    expect(order(1)).toEqual([1, 3, 4, 2]);
    expect(order(-1)).toEqual([2, 1, 3, 4]);
  });

  it('orders as comparing each pair with localeCompare did', () => {
    let seed = 7;
    const pick = (s: string) => s[(seed = (seed * 48271) % 2147483647) % s.length];
    const list = Array.from({ length: 3000 }, () =>
      Array.from({ length: 1 + (seed % 5) }, () => pick('aAbBéE019_- ')).join(''),
    ).concat(['', '', 'S2', 'S10', 'S010']);
    for (const dir of [1, -1])
      expect(by(list, dir)).toEqual(
        [...list].sort((a, b) => a.localeCompare(b, undefined, { numeric: true }) * dir),
      );
  });
});
