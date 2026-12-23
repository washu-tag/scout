import { UNKNOWN, type CodeServer } from './status';

// Canned servers for `npm run dev` with LAUNCHPAD_JUPYTER_SERVER_LIFETIME_URL=mock or mock:<phase>.
// GET /api/code-server?mock=<phase> switches phase; a stop goes through stopping to stopped.
const PHASES = ['stopped', 'starting', 'running', 'soon', 'stopping', 'unknown'] as const;
type MockPhase = (typeof PHASES)[number];

const HOUR = 60 * 60_000;
const LIFETIME = 48 * HOUR;
const STOPPING_MS = 4_000;

const store = globalThis as typeof globalThis & {
  codeServerMock?: { phase: MockPhase; since: number };
};

function isPhase(value: string | null | undefined): value is MockPhase {
  return (PHASES as readonly string[]).includes(value ?? '');
}

function current(setting: string, requested: string | null) {
  if (isPhase(requested)) store.codeServerMock = { phase: requested, since: Date.now() };
  if (!store.codeServerMock) {
    const initial = setting.split(':')[1];
    store.codeServerMock = { phase: isPhase(initial) ? initial : 'running', since: Date.now() };
  }
  const mock = store.codeServerMock;
  if (mock.phase === 'stopping' && Date.now() - mock.since > STOPPING_MS) {
    store.codeServerMock = { phase: 'stopped', since: Date.now() };
  }
  return store.codeServerMock;
}

export function mockServer(setting: string, requested: string | null): CodeServer {
  const { phase, since } = current(setting, requested);
  if (phase === 'unknown') return UNKNOWN;
  const details = {
    stopAfter: null,
    profile: null,
    size: null,
    researchProjects: null,
    zone: null,
    interface: null,
    startedAt: null,
    stopAt: null,
  };
  if (phase === 'stopped') return { ...details, state: 'stopped' };
  const running = {
    ...details,
    stopAfter: '48h',
    profile: 'CPU Only',
    size: 'Large (4 CPU, 16 GiB)',
    researchProjects: 12,
    zone: 'research',
    interface: 'vscode',
  };
  if (phase === 'starting') return { ...running, state: 'starting' };
  const stopAt = phase === 'soon' ? since + 52 * 60_000 : since + 31 * HOUR + 12 * 60_000;
  return {
    ...running,
    state: phase === 'stopping' ? 'stopping' : 'running',
    startedAt: new Date(stopAt - LIFETIME).toISOString(),
    stopAt: new Date(stopAt).toISOString(),
  };
}

export function mockStop(): { state: 'stopping' } {
  store.codeServerMock = { phase: 'stopping', since: Date.now() };
  return { state: 'stopping' };
}
