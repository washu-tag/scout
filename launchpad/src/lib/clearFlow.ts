import type { ClearReport, ClearState, ClearTarget, NotebookHost } from './clearState';
import { REAUTH_REQUIRED } from './keycloakToken';
import { edgeSessionGone, USER_MISMATCH } from './sessionRecovery';

const LOCK = 'scout-clear';
const CHANNEL = 'scout-session';
const CLEARING = 'clearing';
const LOCK_WAIT_MS = 40_000;
const SIGN_OUT_LIMIT_MS = 5_000;
const REQUEST_TIMEOUT_MS = 3_000;
const RETRY_AFTER_MS = [0, 1_000, 3_000];
const FULL_ROUNDS = 2;
// Time for every tab to close its app frames: an answer to a frame could bring a login back.
const CLOSE_FRAMES_MS = 250;
// A page that starts its sign-in keeps the lock until it unloads, or this long.
const NAVIGATION_MS = 10_000;
// Answers of /api/clear-state: a launchpad pod from before this route, no user at the edge, and
// a clear marker that does not fit into a cookie.
const NOT_FOUND = 404;
const NO_EDGE_USER = 503;
const MARKER_TOO_LARGE = 507;

// What the launchpad knows about the app hosts: `clean` hosts may open, `targets` still hold a
// login or storage that could be another user's.
export interface AppAccess {
  all: boolean;
  clean: string[];
  targets: ClearTarget[];
  notebooks: NotebookHost[];
  // `clearing` while the targets are being cleared, `failed` when the last flow could not tell.
  phase?: 'clearing' | 'failed';
}

export const EVERY_APP: AppAccess = { all: true, clean: [], targets: [], notebooks: [] };

export type HostAccess = 'open' | 'blocked' | 'unknown' | 'pending' | 'failed';

export function hostAccess(access: AppAccess, host: string): HostAccess {
  if (access.all) return 'open';
  if (otherUsersNotebook(access.notebooks, host)) return 'blocked';
  const blocked = access.targets.some(
    (target) =>
      target.host === host || target.host.endsWith(`.${host}`) || host.endsWith(`.${target.host}`),
  );
  if (blocked) return access.phase === 'clearing' ? 'pending' : 'blocked';
  if (access.clean.includes(host)) return 'open';
  return access.phase === 'failed' ? 'failed' : 'unknown';
}

function otherUsersNotebook(notebooks: NotebookHost[], host: string): boolean {
  return notebooks.some((own) => host.endsWith(`.${own.hub}`) && host !== own.host);
}

export type OpenResult = AppAccess | 'failed' | 'session';

export type SignInResult = boolean | 'session' | 'failed';

export interface FlowDeps {
  fetch: typeof fetch;
  sleep: (ms: number) => Promise<void>;
  locks?: Pick<LockManager, 'request'>;
  // Empties the storage of an app host, and says whether nothing is left.
  clearStorage: (host: string, timeoutMs: number) => Promise<boolean>;
  // Tells this tab and the others to close their app frames.
  clearing: () => void;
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

const keyOf = (target: ClearTarget) => `${target.host}|${target.user ?? ''}`;

export function createClearFlow({ fetch, sleep, locks, clearStorage, clearing }: FlowDeps) {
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

  async function attempt<T>(tries: number, run: () => Promise<T | null>): Promise<T | null> {
    for (const wait of RETRY_AFTER_MS.slice(0, tries)) {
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
    await attempt(3, async () => {
      last = null;
      last = await fetch(path, {
        ...init,
        cache: 'no-store',
        redirect: 'manual',
        signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS),
      });
      const { status } = last;
      const passing = status === NOT_FOUND || (status >= 500 && status !== MARKER_TOO_LARGE);
      return passing ? null : last;
    });
    return last;
  }

  async function readState(
    signin: boolean,
  ): Promise<ClearState | 'failed' | 'session' | 'no-edge-user'> {
    const response = await stateRequest(`/api/clear-state?signin=${signin ? 1 : 0}`);
    if (!response) return 'failed';
    if (edgeSessionGone(response) || [REAUTH_REQUIRED, USER_MISMATCH].includes(response.status)) {
      return 'session';
    }
    if (response.status === NO_EDGE_USER) return 'no-edge-user';
    return response.ok ? ((await response.json()) as ClearState) : 'failed';
  }

  // The state for a signed-in user; an app opens only when it is known.
  async function readAccess(): Promise<ClearState | 'failed' | 'session'> {
    const state = await readState(false);
    return state === 'no-edge-user' ? 'failed' : state;
  }

  const accessOf = ({ clean, targets, notebooks }: ClearState): AppAccess => ({
    all: false,
    clean,
    targets,
    notebooks,
  });

  async function closeFrames(): Promise<void> {
    clearing();
    await sleep(CLOSE_FRAMES_MS);
  }

  async function clearOne(target: ClearTarget, tries: number): Promise<boolean> {
    const query = new URLSearchParams();
    if (target.storage) query.set('storage', '1');
    if (target.user) query.set('user', target.user);
    const url = `https://${target.host}/.scout/clear-login?${query}`;
    const cleared = await attempt(tries, async () => {
      const response = await fetch(url, {
        method: 'POST',
        credentials: 'include',
        signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS),
      });
      const body = response.ok ? ((await response.json()) as { cleared?: unknown }) : null;
      if (body?.cleared !== true) return null;
      if (target.storage && !(await clearStorage(target.host, REQUEST_TIMEOUT_MS))) return null;
      return true;
    });
    return cleared === true;
  }

  async function clearAll(targets: ClearTarget[], tries = 3) {
    const results = await Promise.all(
      targets.map((target) => clearOne(target, target.once ? 1 : tries)),
    );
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
    return response !== null && (response.status === 204 || response.status === 409);
  }

  // Clears what an earlier sign-in may have left, then signs in. A clear that fails does not stop
  // the sign-in: openApps() checks again before any app opens. False when another tab holds the
  // lock too long, `session` when the edge has to sign the user in first, `failed` when the edge
  // names no user, so that no app could open after the sign-in.
  function signInAfterClear(signIn: () => Promise<unknown>): Promise<SignInResult> {
    return withLock<SignInResult>(
      LOCK_WAIT_MS,
      async () => {
        const state = await readState(true);
        if (state === 'session') return 'session';
        if (state === 'no-edge-user') return 'failed';
        if (state !== 'failed' && state.state === 'needed') {
          await closeFrames();
          const result = await clearAll(state.targets);
          await report({ signin: true, full: true, ...result });
        }
        await signIn();
        await sleep(NAVIGATION_MS);
        return true;
      },
      async () => false,
    );
  }

  // Which apps may open for the signed-in user, after clearing what is left. `early` gets the
  // hosts that may open while the others are still being cleared.
  function openApps(early: (access: AppAccess) => void): Promise<OpenResult> {
    return openAppsIn(FULL_ROUNDS, early);
  }

  // The same after another tab announced a full clear. Clearing in full here too would make the
  // two tabs restart each other for as long as the marker cannot be saved.
  function followApps(early: (access: AppAccess) => void): Promise<OpenResult> {
    return openAppsIn(0, early);
  }

  function openAppsIn(
    maxFullRounds: number,
    early: (access: AppAccess) => void,
  ): Promise<OpenResult> {
    return withLock<OpenResult>(
      LOCK_WAIT_MS,
      async () => {
        const tried = new Set<string>();
        let fullRounds = 0;
        for (;;) {
          const state = await readAccess();
          if (typeof state === 'string') return state;
          if (state.state === 'off') return EVERY_APP;
          const access = accessOf(state);
          const full = state.state === 'needed';
          if (full && ++fullRounds > maxFullRounds) return 'failed';
          const targets = full
            ? state.targets
            : state.targets.filter((target) => !tried.has(keyOf(target)));
          if (!full && targets.length === 0) return access;
          if (full) await closeFrames();
          else early({ ...access, phase: 'clearing' });
          for (const target of targets) tried.add(keyOf(target));
          const result = await clearAll(targets);
          if (!(await report({ signin: false, full, ...result }))) return 'failed';
        }
      },
      async () => 'failed',
    );
  }

  // Clears one host that is not in the catalog before its app opens for the first time.
  function openHost(host: string): Promise<OpenResult> {
    return withLock<OpenResult>(
      LOCK_WAIT_MS,
      async () => {
        const before = await readAccess();
        if (typeof before === 'string') return before;
        if (before.state === 'off') return EVERY_APP;
        if (before.state === 'needed') return 'failed';
        if (otherUsersNotebook(before.notebooks, host)) return accessOf(before);
        const user = before.notebooks.find((own) => own.host === host)?.user;
        const target: ClearTarget = { host, ...(user ? { user } : {}), storage: true };
        if (!before.clean.includes(host)) {
          const result = await clearAll([target]);
          if (!(await report({ signin: false, full: false, ...result }))) return 'failed';
        }
        const after = await readAccess();
        if (typeof after === 'string') return after;
        if (after.state === 'off') return EVERY_APP;
        const access = accessOf(after);
        return after.clean.includes(host)
          ? access
          : { ...access, targets: [...access.targets, target] };
      },
      async () => 'failed',
    );
  }

  // Sign out never waits long for the app logins: the next sign-in clears them again.
  function signOutAfterClear(signOut: () => Promise<unknown>): Promise<void> {
    const run = async () => {
      const clear = async () => {
        await closeFrames();
        const state = await readAccess();
        if (typeof state === 'string') return;
        await clearAll(
          state.all.map((target) => ({ ...target, storage: false })),
          1,
        );
      };
      await Promise.race([clear(), sleep(SIGN_OUT_LIMIT_MS)]);
      // The sign-out of the edge comes next, whatever happens to the launchpad's own.
      await Promise.race([signOut().catch(() => {}), sleep(SIGN_OUT_LIMIT_MS)]);
    };
    return withLock(SIGN_OUT_LIMIT_MS, run, run);
  }

  return { signInAfterClear, openApps, followApps, openHost, signOutAfterClear };
}
