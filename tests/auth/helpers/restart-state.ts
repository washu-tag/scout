import type { BrowserContext } from '@playwright/test';

type StorageState = Awaited<ReturnType<BrowserContext['storageState']>>;

const FRAMED_APPS = ['superset', 'chat', 'jupyter', 'grafana'];
const LAUNCHPAD_SESSION = /^(__Secure-)?next-auth\.session-token(\.\d+)?$/;
const KEPT_SESSION_SECONDS = 8 * 60 * 60;

/** The framed apps among a comma-separated AUTH_TEST_SUBDOMAINS value, in its order. */
export function framedApps(subdomains: string): string[] {
  return subdomains
    .split(',')
    .map((sub) => sub.trim())
    .filter((sub) => FRAMED_APPS.includes(sub));
}

/**
 * The storage state a browser keeps over a restart: cookies without an expiry are gone, and so
 * is every cookie of a framed app's own host, so the app must sign in at Keycloak again. With
 * keepLaunchpadSession, the launchpad session cookies stay with an expiry, as `main` writes them.
 */
export function restartState(
  state: StorageState,
  host: string,
  apps: string[],
  { keepLaunchpadSession }: { keepLaunchpadSession: boolean },
): StorageState {
  const appHosts = apps.map((app) => `${app}.${host}`);
  const expires = Date.now() / 1000 + KEPT_SESSION_SECONDS;
  const cookies = state.cookies.flatMap((cookie) => {
    if (appHosts.includes(cookie.domain)) return [];
    if (cookie.expires !== -1) return [cookie];
    if (keepLaunchpadSession && LAUNCHPAD_SESSION.test(cookie.name))
      return [{ ...cookie, expires }];
    return [];
  });
  return { ...state, cookies };
}

/** Chromium's console error for a Keycloak page that frame-ancestors blocks in a frame. */
export function isFrameRefusal(type: string, text: string, host: string): boolean {
  return type === 'error' && text.includes('frame-ancestors') && text.includes(`keycloak.${host}`);
}
