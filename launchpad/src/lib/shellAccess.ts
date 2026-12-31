import type { Origin } from './catalog/assemble';
import { serviceHost } from './catalog/shell';
import { hostAccess, type AppAccess, type HostAccess, type OpenResult } from './clearFlow';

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

// `host` is the one that the page in the app's frame moved to.
export function chipAccess(access: ShellAccess, href: string, host?: string): HostAccess {
  return typeof access === 'string' ? access : hostAccess(access, host ?? new URL(href).hostname);
}

// The page of a frame that reports from a Scout host that was not cleared for this user: the
// frame closes until that host is clean, then opens the page again.
export function unclearedPage(
  access: ShellAccess,
  launchpad: Origin,
  from: string,
  href: unknown,
): { host: string; href: string } | null {
  if (typeof access === 'string' || !URL.canParse(from)) return null;
  const sender = new URL(from);
  const scout =
    sender.protocol === `${launchpad.protocol}:` && serviceHost(sender.host, launchpad.host);
  if (!scout || hostAccess(access, sender.hostname) === 'open') return null;
  const page = typeof href === 'string' && URL.canParse(href) ? new URL(href) : sender;
  return { host: sender.hostname, href: page.origin === sender.origin ? page.href : sender.href };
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
