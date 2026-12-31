import type { ClearReport, ClearState } from './clearState';
import { REAUTH_REQUIRED } from './keycloakToken';
import { edgeSessionGone, MARKER_TOO_LARGE, USER_MISMATCH } from './sessionRecovery';

const LOCK = 'scout-clear';
const CHANNEL = 'scout-session';
const CLEARING = 'clearing';
const LOCK_WAIT_MS = 40_000;
const SIGN_OUT_LIMIT_MS = 5_000;
const REQUEST_TIMEOUT_MS = 3_000;
// For every try at a host: Chrome empties a large cache one host after another before it answers.
const CLEAR_LIMIT_MS = 20_000;
const RETRY_AFTER_MS = [0, 1_000, 3_000];
// Time for every tab to close its app frames: an answer to a frame could bring a login back.
const CLOSE_FRAMES_MS = 250;

export interface AppAccess {
  all: boolean;
  clean: string[];
  // Hosts outside the catalog whose clear failed.
  targets: string[];
  phase?: 'clearing' | 'failed';
}

export const EVERY_APP: AppAccess = { all: true, clean: [], targets: [] };

export type HostAccess = 'open' | 'blocked' | 'unknown' | 'pending' | 'failed';

export function hostAccess(access: AppAccess, host: string): HostAccess {
  if (access.all) return 'open';
  if (access.targets.includes(host)) return access.phase === 'clearing' ? 'pending' : 'blocked';
  if (access.clean.includes(host)) return 'open';
  return access.phase === 'failed' ? 'failed' : 'unknown';
}

export type OpenResult = AppAccess | 'failed' | 'session';

// Gets the hosts of a failed clear, then again with whether the sign-out that follows worked.
export type SignInEnded = (hosts: string[], signedOut?: boolean) => void;

export interface FlowDeps {
  fetch: typeof fetch;
  sleep: (ms: number) => Promise<void>;
  locks?: Pick<LockManager, 'request'>;
  // Empties the storage of an app host, and says whether nothing is left.
  clearStorage: (host: string, timeoutMs: number) => Promise<boolean>;
  // Tells this tab and the others to close their app frames.
  clearing: () => void;
  // Ends the launchpad's own session.
  signOut: () => Promise<unknown>;
}

// Tells this tab and the others that a clear starts. A browser without BroadcastChannel tells
// this tab only.
export function createClearing(Channel: typeof BroadcastChannel | undefined) {
  const listeners = new Set<() => void>();
  const channel = Channel && new Channel(CHANNEL);
  return {
    send() {
      listeners.forEach((listener) => listener());
      channel?.postMessage({ type: CLEARING });
    },
    listen(ownTab: () => void, otherTab: () => void): () => void {
      const onMessage = (event: MessageEvent) => {
        if (event.data?.type === CLEARING) otherTab();
      };
      listeners.add(ownTab);
      channel?.addEventListener('message', onMessage);
      return () => {
        listeners.delete(ownTab);
        channel?.removeEventListener('message', onMessage);
      };
    },
  };
}

export function createClearFlow(deps: FlowDeps) {
  const { fetch, sleep, locks, clearStorage, clearing } = deps;
  async function withLock<T>(waitMs: number, run: () => Promise<T>, busy: () => Promise<T>) {
    if (!locks) return run();
    let started = false;
    try {
      return await locks.request(LOCK, { signal: AbortSignal.timeout(waitMs) }, () => {
        started = true;
        return run();
      });
    } catch (error) {
      if (started) throw error;
      return busy();
    }
  }

  async function attempt<T>(run: () => Promise<T | null>): Promise<T | null> {
    for (const wait of RETRY_AFTER_MS) {
      if (wait > 0) await sleep(wait);
      try {
        const result = await run();
        if (result !== null) return result;
      } catch {
        // The next try, or the caller, reports it.
      }
    }
    return null;
  }

  // The last answer, or null when none came.
  async function stateRequest(path: string, init: RequestInit = {}): Promise<Response | null> {
    let last: Response | null = null;
    await attempt(async () => {
      last = null;
      last = await fetch(path, {
        ...init,
        cache: 'no-store',
        redirect: 'manual',
        signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS),
      });
      const { status } = last;
      const retry = status >= 500 && status !== MARKER_TOO_LARGE;
      return retry ? null : last;
    });
    return last;
  }

  async function readState(): Promise<ClearState | 'failed' | 'session'> {
    const response = await stateRequest('/api/clear-state');
    if (!response) return 'failed';
    if (edgeSessionGone(response) || [REAUTH_REQUIRED, USER_MISMATCH].includes(response.status)) {
      return 'session';
    }
    if (!response.ok) return 'failed';
    return (response.json() as Promise<ClearState>).catch(() => 'failed' as const);
  }

  const accessOf = ({ clean, targets }: ClearState): AppAccess => ({
    all: false,
    clean,
    targets,
  });

  async function closeFrames(): Promise<void> {
    clearing();
    await sleep(CLOSE_FRAMES_MS);
  }

  async function clearOne(host: string): Promise<boolean> {
    const signal = AbortSignal.timeout(CLEAR_LIMIT_MS);
    const cleared = await attempt(async () => {
      const response = await fetch(`https://${host}/.scout/clear-login`, {
        method: 'POST',
        credentials: 'include',
        signal,
      });
      const answer = response.ok
        ? ((await response.json()) as { cleared?: unknown }).cleared
        : null;
      if (answer !== true) return null;
      if (!(await clearStorage(host, REQUEST_TIMEOUT_MS))) return null;
      return true;
    });
    return cleared !== null;
  }

  async function clearAll(targets: string[]) {
    const results = await Promise.all(targets.map(clearOne));
    return {
      cleared: targets.filter((_, i) => results[i]),
      failed: targets.filter((_, i) => !results[i]),
    };
  }

  async function report(body: ClearReport): Promise<boolean> {
    const response = await stateRequest('/api/clear-state', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    return response !== null && [204, USER_MISMATCH].includes(response.status);
  }

  // Ends the Scout sign-in: Keycloak's session and the load balancer's at the server, which
  // needs the launchpad's session, then that one. Gives the sign-out address of the edge, and
  // whether Keycloak's session ended.
  async function endSession(): Promise<{ edge: string | null; ok: boolean }> {
    try {
      clearing();
    } catch {
      // The sign-out goes on without the other tabs.
    }
    const result = await fetch('/api/signout', {
      method: 'POST',
      signal: AbortSignal.timeout(SIGN_OUT_LIMIT_MS),
    })
      .then(async (response) => {
        const { redirectUrl, ended } = await response.json();
        return { edge: typeof redirectUrl === 'string' ? redirectUrl : null, ok: ended === true };
      })
      .catch(() => ({ edge: null, ok: false }));
    // The sign-out of the edge comes next, whatever happens to the launchpad's own.
    await Promise.race([deps.signOut().catch(() => {}), sleep(SIGN_OUT_LIMIT_MS)]);
    return result;
  }

  function openApps(ended: SignInEnded): Promise<OpenResult> {
    return openAppsIn(true, ended);
  }

  // The same after another tab announced a full clear. Clearing in full here too would make the
  // two tabs restart each other for as long as the marker cannot be saved.
  function followApps(ended: SignInEnded): Promise<OpenResult> {
    return openAppsIn(false, ended);
  }

  // A host that cannot be cleared may hold another user's login, so the sign-in ends. `ended`
  // gets those hosts first: the page stays, and the edge's session ends through a request.
  function openAppsIn(inFull: boolean, ended: SignInEnded): Promise<OpenResult> {
    return withLock<OpenResult>(
      LOCK_WAIT_MS,
      async () => {
        for (let cleared = false; ; cleared = true) {
          const state = await readState();
          if (typeof state === 'string') return state;
          if (state.state === 'off') return EVERY_APP;
          if (state.state === 'done') return accessOf(state);
          if (cleared || (state.full && !inFull)) return 'failed';
          if (state.full) await closeFrames();
          const { failed } = await clearAll(state.targets);
          if (failed.length > 0) {
            ended(failed);
            const { edge, ok } = await endSession();
            if (edge) {
              await fetch(edge, {
                mode: 'no-cors',
                credentials: 'include',
                signal: AbortSignal.timeout(SIGN_OUT_LIMIT_MS),
              }).catch(() => {});
            }
            ended(failed, ok);
            return 'session';
          }
          if (!(await report({ full: state.full, cleared: state.targets }))) return 'failed';
        }
      },
      async () => 'failed',
    );
  }

  function openHost(host: string): Promise<OpenResult> {
    return withLock<OpenResult>(
      LOCK_WAIT_MS,
      async () => {
        const before = await readState();
        if (typeof before === 'string') return before;
        if (before.state === 'off') return EVERY_APP;
        if (before.full) return 'failed';
        const targets = new Set([...before.targets, host]);
        before.clean.forEach((clean) => targets.delete(clean));
        if (targets.size > 0) {
          const result = await clearAll([...targets]);
          if (!(await report({ full: false, cleared: result.cleared }))) return 'failed';
        }
        const after = await readState();
        if (typeof after === 'string') return after;
        if (after.state === 'off') return EVERY_APP;
        const access = accessOf(after);
        return after.clean.includes(host)
          ? access
          : { ...access, targets: [...access.targets, host] };
      },
      async () => 'failed',
    );
  }

  // Sign out clears nothing: the next sign-in of another user does.
  function signOut(): Promise<string | null> {
    return withLock(SIGN_OUT_LIMIT_MS, endSession, endSession).then(({ edge }) => edge);
  }

  return { openApps, followApps, openHost, signOut };
}
