import type { ProjectRole, Session, Tone } from './types';

const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

export function parseDate(d: string | null | undefined): Date | null {
  if (!d) return null;
  const m = String(d).match(/^(\d{4})-(\d{2})-(\d{2})(?:[ T](\d{2}):(\d{2}))?/);
  return m ? new Date(+m[1], +m[2] - 1, +m[3], +(m[4] || 0), +(m[5] || 0)) : null;
}

export const iso = (t: Date) =>
  `${t.getFullYear()}-${String(t.getMonth() + 1).padStart(2, '0')}-${String(t.getDate()).padStart(2, '0')}`;

/** Compares text as people read it, with numbers by value: S2 before S10. */
export const collator = new Intl.Collator(undefined, { numeric: true });

/** A copy of the list sorted by a text key, ascending for dir 1 and descending for -1, keeping the
    list's order among equal keys. Each distinct key is collated once. */
export function sortedBy<T>(list: readonly T[], key: (x: T) => string, dir: number): T[] {
  const keys = list.map(key);
  const distinct = [...new Set(keys)].sort(collator.compare);
  const rank = new Map<string, number>();
  distinct.forEach((k, i) =>
    rank.set(k, i && !collator.compare(distinct[i - 1], k) ? rank.get(distinct[i - 1])! : i),
  );
  const at = keys.map((k) => rank.get(k)!);
  return list
    .map((_, i) => i)
    .sort((a, b) => (at[a] - at[b]) * dir)
    .map((i) => list[i]);
}

export const fmt = {
  date(d: string | null | undefined) {
    const t = parseDate(d);
    return t ? `${MONTHS[t.getMonth()]} ${t.getDate()}, ${t.getFullYear()}` : '—';
  },
  ym(d: string | null | undefined) {
    const t = parseDate(d);
    return t ? `${MONTHS[t.getMonth()]} ${t.getFullYear()}` : '—';
  },
  year(d: string | null | undefined) {
    const t = parseDate(d);
    return t ? t.getFullYear() : '—';
  },
  rel(d: string | null | undefined) {
    const t = parseDate(d);
    if (!t) return '—';
    const days = Math.floor((Date.now() - t.getTime()) / 864e5);
    if (days < 1) return 'today';
    if (days < 2) return 'yesterday';
    if (days < 30) return `${days} days ago`;
    if (days < 365) {
      const m = Math.round(days / 30);
      return m === 1 ? 'a month ago' : `${m} months ago`;
    }
    const y = Math.round(days / 365);
    return y === 1 ? 'a year ago' : `${y} years ago`;
  },
  bytes(value: number | null | undefined) {
    if (value == null || isNaN(value)) return '—';
    const u = ['B', 'KB', 'MB', 'GB', 'TB'];
    let i = 0;
    let n = +value;
    while (n >= 1000 && i < u.length - 1) {
      n /= 1000;
      i++;
    }
    return `${n >= 100 || i === 0 ? Math.round(n) : n.toFixed(1)} ${u[i]}`;
  },
  num(n: number | null | undefined) {
    return n == null ? '—' : Number(n).toLocaleString('en-US');
  },
  plural(n: number | null | undefined, one: string, many?: string) {
    return `${fmt.num(n)} ${n === 1 ? one : many || one + 's'}`;
  },
  /** The time between two dates, in the unit a reader would use: days, weeks, months or years. */
  gap(a: string | null | undefined, b: string | null | undefined) {
    const x = parseDate(a);
    const y = parseDate(b);
    if (!x || !y) return '';
    const days = Math.round(Math.abs(y.getTime() - x.getTime()) / 864e5);
    if (days < 1) return 'same day';
    if (days < 14) return fmt.plural(days, 'day');
    if (days < 60) return fmt.plural(Math.round(days / 7), 'week');
    if (days < 730) return fmt.plural(Math.round(days / 30.44), 'month');
    return `${(days / 365.25).toFixed(1).replace(/\.0$/, '')} years`;
  },
};

/** ``text`` without a leading section label such as "IMPRESSION:". */
export function stripLabel(text: string | null | undefined, label: string) {
  const start = (text || '').trimStart();
  if (start.slice(0, label.length).toLowerCase() !== label.toLowerCase()) return text || '';
  const rest = start.slice(label.length).trimStart();
  return rest.startsWith(':') ? rest.slice(1).trimStart() : text || '';
}

/** A report's non-empty lines, rejoined where the source wrapped one sentence across lines. */
export function reflow(text: string | null | undefined): string[] {
  const out: string[] = [];
  let gap = false;
  for (const raw of (text || '').split('\n')) {
    const line = raw.trim();
    if (!line) {
      gap = true;
      continue;
    }
    const prev = out[out.length - 1];
    if (prev !== undefined && !gap && !/[.:;!?]$/.test(prev) && /^[a-z(]/.test(line))
      out[out.length - 1] = `${prev} ${line}`;
    else out.push(line);
    gap = false;
  }
  return out;
}

export const MOD_TONE: Record<string, Tone> = {
  CT: 'cyan',
  MR: 'violet',
  PT: 'amber',
  US: 'emerald',
  XA: 'rose',
  CR: 'slate',
  DX: 'slate',
};

export const ROLE: Record<ProjectRole, { label: string; tone: Tone; can: string }> = {
  owner: {
    label: 'Owner',
    tone: 'indigo',
    can: 'Read, add, edit and delete data, and manage people and settings.',
  },
  member: { label: 'Member', tone: 'emerald', can: 'Read, add and edit data. Cannot delete it.' },
  collaborator: { label: 'Collaborator', tone: 'slate', can: 'Read and download data only.' },
  viewer: { label: 'Can view', tone: 'slate', can: 'Readable to you through site access.' },
  none: {
    label: 'No access',
    tone: 'amber',
    can: 'Only the description is visible. Ask an owner for access.',
  },
};

/** A project's counts, recent activity by month and modalities, from its sessions. */
export function summarize(sessions: Session[], subjectCount: number) {
  const now = new Date();
  const months: number[] = new Array(12).fill(0);
  let last = '';
  const mods: Record<string, number> = {};
  for (const s of sessions) {
    if (s.inserted > last) last = s.inserted;
    mods[s.modality || '—'] = (mods[s.modality || '—'] || 0) + 1;
    const t = parseDate(s.inserted);
    if (t) {
      const k = (now.getFullYear() - t.getFullYear()) * 12 + now.getMonth() - t.getMonth();
      if (k >= 0 && k < 12) months[11 - k]++;
    }
  }
  return {
    subjects: subjectCount,
    sessions: sessions.length,
    lastAdded: last,
    months,
    modalities: Object.keys(mods)
      .filter((m) => m !== '—')
      .sort((a, b) => mods[b] - mods[a]),
  };
}
