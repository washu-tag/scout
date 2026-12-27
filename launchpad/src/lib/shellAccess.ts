import { hostAccess, type AppAccess, type HostAccess, type OpenResult } from './clearFlow';
import type { SessionGate } from './sessionRecovery';

type Flow = () => Promise<OpenResult>;

// Whether apps may open: `pending` while a flow runs, `failed` when it could not tell.
export type ShellAccess = AppAccess | 'pending' | 'failed';

// Runs one flow at a time and hands over its result.
export function flowQueue(settled: (result: OpenResult) => void) {
  let running = false;
  let next: Flow | undefined;
  async function run(flow: Flow): Promise<void> {
    if (running) return;
    running = true;
    let current: Flow | undefined = flow;
    let result: OpenResult = 'failed';
    while (current) {
      result = await current().catch(() => 'failed' as const);
      current = next;
      next = undefined;
    }
    running = false;
    settled(result);
  }
  return {
    run,
    // The result of a running flow is out of date: `flow` runs after it, once.
    restart(flow: Flow): void {
      if (running) next = flow;
      else run(flow);
    },
  };
}

// Whether a tab reads the state again after a clear of its own. Only a sign-in from a page in
// the shell needs that, when it does not leave the page. Before the shell shows, that would
// start a second sign-in; without the lock it would run before the clear.
export function followsOwnClear(gate: SessionGate, locks: unknown): boolean {
  return Boolean(locks) && (gate === 'shell' || gate === 'verify');
}

// The access after a flow. Apps that are open stay open when it only failed; a session that is gone
// or another user's closes them.
export function accessAfter(access: ShellAccess, result: OpenResult): ShellAccess {
  if (typeof result !== 'string') return result;
  if (result === 'session' || typeof access === 'string') return 'failed';
  return { ...access, phase: 'failed' };
}

export function accessOnRetry(access: ShellAccess): ShellAccess {
  return typeof access === 'string' ? 'pending' : { ...access, phase: 'clearing' };
}

export function chipAccess(access: ShellAccess, href: string): HostAccess {
  return typeof access === 'string' ? access : hostAccess(access, new URL(href).hostname);
}

// Another tab signed another user in, so this page and its apps are the earlier user's.
export function userChanged(loadedFor: string | undefined, username: string | undefined): boolean {
  return Boolean(loadedFor && username && loadedFor !== username);
}

// One automatic step per tab in a while, in case it does not help. Without storage there is
// none.
export function claimOnce(
  storage: () => Pick<Storage, 'getItem' | 'setItem'>,
  key: string,
  windowMs: number,
  now: number,
): boolean {
  try {
    const last = Number(storage().getItem(key) ?? 0);
    if (now - last < windowMs) return false;
    storage().setItem(key, String(now));
    return true;
  } catch {
    return false;
  }
}

// A sign-in or Sign out: with a clear before it, or directly while the setting is off.
export async function throughClear<T>(
  clearsAppLogins: boolean,
  step: () => Promise<unknown>,
  afterClear: (step: () => Promise<unknown>) => Promise<T>,
): Promise<T | true> {
  if (clearsAppLogins) return afterClear(step);
  await step();
  return true;
}
