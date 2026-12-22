// The user's Code server as the server lifetime service reports it, and what the rail and the
// Code card show for it.

export type ServerState = 'stopped' | 'starting' | 'running' | 'stopping';

export interface CodeServer {
  state: ServerState | 'unknown';
  startedAt: string | null;
  stopAt: string | null;
  stopAfter: string | null;
  profile: string | null;
  size: string | null;
  researchProjects: number | null;
  zone: string | null;
  interface: string | null;
}

export const UNKNOWN: CodeServer = {
  state: 'unknown',
  startedAt: null,
  stopAt: null,
  stopAfter: null,
  profile: null,
  size: null,
  researchProjects: null,
  zone: null,
  interface: null,
};

export const SOON_MS = 2 * 60 * 60_000;

export const INTERFACES = ['vscode', 'jupyterlab', 'terminal'] as const;
export type Interface = (typeof INTERFACES)[number];

// The interface picked on the spawn page first, then the others; VS Code when it's unknown.
export function openOrder(picked: string | null): Interface[] {
  const first = INTERFACES.find((id) => id === picked) ?? 'vscode';
  return [first, ...INTERFACES.filter((id) => id !== first)];
}

const MINUTE = 60_000;
const HOUR = 60 * MINUTE;
const DAY = 24 * HOUR;

export type Phase = 'unknown' | 'stopped' | 'starting' | 'running' | 'soon' | 'stopping';

export interface ServerView {
  phase: Phase;
  // Shown beside the dot on the card and under Code in the phone drawer.
  status: string;
  // The panel's badge.
  badge: string;
  // Time left, when the server is running with a stop time.
  left: string | null;
  // The rail's pill, only under SOON_MS.
  pill: string | null;
  // Share of the server's lifetime still ahead, 0 to 1.
  remaining: number | null;
}

function time(value: string | null): number | null {
  if (!value) return null;
  const parsed = Date.parse(value);
  return Number.isNaN(parsed) ? null : parsed;
}

// "52m", "31h 12m", "4d 6h". Rounded up to the minute, so it never reads 0m while the server
// is still up.
export function formatLeft(ms: number): string {
  if (ms < MINUTE) return '<1m';
  const minutes = Math.ceil(ms / MINUTE);
  if (minutes < 60) return `${minutes}m`;
  if (ms < 3 * DAY) {
    const hours = Math.floor(minutes / 60);
    const rest = minutes % 60;
    return rest ? `${hours}h ${rest}m` : `${hours}h`;
  }
  const days = Math.floor(ms / DAY);
  const hours = Math.floor((ms % DAY) / HOUR);
  return hours ? `${days}d ${hours}h` : `${days}d`;
}

export function serverView(server: CodeServer, now: number): ServerView {
  const none = { left: null, pill: null, remaining: null };
  switch (server.state) {
    case 'stopped':
      return { phase: 'stopped', status: 'Not running', badge: 'Not running', ...none };
    case 'starting':
      return { phase: 'starting', status: 'Starting…', badge: 'Starting', ...none };
    case 'stopping':
      return { phase: 'stopping', status: 'Stopping…', badge: 'Stopping', ...none };
    case 'running':
      break;
    default:
      return { phase: 'unknown', status: 'Status unknown', badge: 'Unknown', ...none };
  }
  const stopAt = time(server.stopAt);
  if (stopAt === null) {
    return { phase: 'running', status: 'Running', badge: 'Running', ...none };
  }
  if (stopAt <= now) {
    return { phase: 'stopping', status: 'Stopping…', badge: 'Stopping', ...none };
  }
  const leftMs = stopAt - now;
  const left = formatLeft(leftMs);
  const startedAt = time(server.startedAt);
  const remaining =
    startedAt !== null && stopAt > startedAt
      ? Math.min(1, Math.max(0, leftMs / (stopAt - startedAt)))
      : null;
  if (leftMs < SOON_MS) {
    return {
      phase: 'soon',
      status: `Stops in ${left}`,
      badge: 'Stops soon',
      left,
      pill: left,
      remaining,
    };
  }
  return {
    phase: 'running',
    status: `Running · stops in ${left}`,
    badge: 'Running',
    left,
    pill: null,
    remaining,
  };
}

function startOfDay(ms: number): number {
  const date = new Date(ms);
  return new Date(date.getFullYear(), date.getMonth(), date.getDate()).getTime();
}

// "Stops today at 3:00 PM", "Stops tomorrow at …", "Stops Friday at …", then a date.
export function stopsAt(stopAt: string | null, now: number, locale?: string): string | null {
  const at = time(stopAt);
  if (at === null) return null;
  const clock = new Date(at).toLocaleTimeString(locale, { hour: 'numeric', minute: '2-digit' });
  const days = Math.round((startOfDay(at) - startOfDay(now)) / DAY);
  const day =
    days <= 0
      ? 'today'
      : days === 1
        ? 'tomorrow'
        : days < 7
          ? new Date(at).toLocaleDateString(locale, { weekday: 'long' })
          : new Date(at).toLocaleDateString(locale, { month: 'short', day: 'numeric' });
  return `Stops ${day} at ${clock}`;
}

const CHANGING_POLL_MS = 5_000;
export const FOLLOW_MS = 2 * MINUTE;

// Status is asked for on events only, since each ask mints a token and so resets the Keycloak
// session's idle timer. The one exception: while the server is starting or stopping within
// FOLLOW_MS of something the user did (Start, Stop, a page loading in the Code frame).
export function nextPoll(
  server: CodeServer | null,
  now: number,
  followUntil: number,
): number | null {
  if (now >= followUntil) return null;
  return server?.state === 'starting' || server?.state === 'stopping' ? CHANGING_POLL_MS : null;
}
