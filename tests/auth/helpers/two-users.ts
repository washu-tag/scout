import { expect, type BrowserContext, type Cookie, type Page } from '@playwright/test';
import { appHost, appUser, home, hostname, openInLaunchpad } from './app-user';
import type { KeycloakAdmin } from './keycloak-admin';
import { signInAtKeycloak, type TestUser } from './scout-auth';

export const CLEAR_ROUTE = '/.scout/clear-login';
/** Hosts of the smoke test's /etc/hosts name these users, for their notebook hosts. */
const USERS = { admin: 'app-login-admin', next: 'app-login-next', member: 'app-login-member' };
type Role = keyof typeof USERS;
export const appLoginUsernames = Object.values(USERS);

export function twoUsers(password: string): Record<Role, TestUser & { groups: string[] }> {
  const user = (username: string, ...groups: string[]) => ({ username, password, groups });
  return {
    admin: user(USERS.admin, 'scout-user', 'scout-admin'),
    next: user(USERS.next, 'scout-user', 'scout-admin'),
    member: user(USERS.member, 'scout-user'),
  };
}

/** Strip the password and groups of each user, also after one fails, then name the failures. */
export async function cleanUpUsers(
  keycloak: Pick<KeycloakAdmin, 'cleanupUser'>,
  usernames: string[],
): Promise<void> {
  const failed: string[] = [];
  for (const username of usernames) {
    await keycloak.cleanupUser(username).catch(() => failed.push(username));
  }
  if (failed.length) throw new Error(`Test users not cleaned up: ${failed.join(', ')}`);
}

/** The button of the sign-in page that the edge shows to a visitor without a Scout sign-in. */
export const edgeSignIn = (page: Page) =>
  page.locator('form[action*="/oauth2/start"] button').first();

/** Whether the launchpad shows, and its and the edge's sign-in are both this user's. */
async function signedInAs(page: Page, username: string): Promise<boolean> {
  if (new URL(page.url()).host !== hostname()) return false;
  return page
    .evaluate(async (username) => {
      const edge = await fetch('/api/session', { redirect: 'manual' });
      const session = await (await fetch('/api/auth/session')).json();
      const shows = document.querySelector('#scout-nav') !== null;
      return shows && edge.ok && session.user?.username === username;
    }, username)
    .catch(() => false);
}

/** Go to a Scout page and sign in there, however often Scout asks, until the launchpad shows. */
export async function signIn(page: Page, user: TestUser, url = home()): Promise<void> {
  // WebKit cancels this load when the launchpad reloads its page over an expired sign-in.
  await expect(async () => {
    await page.goto(url, { waitUntil: 'domcontentloaded' });
  }).toPass({ timeout: 60_000 });
  await followSignIn(page, user);
}

export async function followSignIn(page: Page, user: TestUser): Promise<void> {
  const start = edgeSignIn(page);
  const ended = page.getByRole('button', { name: 'Sign in again' });
  await expect
    .poll(
      async () => {
        try {
          if (await page.locator('#username').isVisible()) await signInAtKeycloak(page, user);
          else if (await start.isVisible()) await start.click({ timeout: 5_000 });
          else if (await ended.isVisible()) await ended.click({ timeout: 5_000 });
        } catch {
          // A redirect replaced the page; the next look sees the new one.
        }
        return signedInAs(page, user.username);
      },
      { timeout: 90_000, message: `Scout signs ${user.username} in` },
    )
    .toBe(true);
}

/** Sign out as a person does, from the launchpad's user menu. */
export async function signOut(page: Page): Promise<void> {
  const item = page.getByRole('button', { name: /sign out/i });
  await expect(async () => {
    if (!(await item.isVisible())) {
      await page.locator('#scout-nav button[title]').last().click({ timeout: 2_000 });
    }
    await item.click({ timeout: 2_000 });
  }).toPass({ timeout: 30_000 });
  await edgeSignIn(page).waitFor({ timeout: 30_000 });
}

/** What an expired sign-in leaves: the apps' logins and the clear marker, but no Scout session. */
export async function expireSignIn(context: BrowserContext): Promise<void> {
  await forgetKeycloak(context);
  await context.clearCookies({ name: /^(_oauth2_proxy|(__Secure-)?next-auth\.session-token)/ });
}

/** Keycloak must ask for a name again. */
async function forgetKeycloak(context: BrowserContext): Promise<void> {
  await context.clearCookies({ domain: `keycloak.${hostname()}` });
}

export async function appShows(page: Page, app: string, username: string): Promise<void> {
  await openInLaunchpad(page, app);
  expect(await appUser(page, app), `${app} shows`).toBe(username);
}

export async function cookiesOf(context: BrowserContext, app: string): Promise<Cookie[]> {
  const cookies = await context.cookies();
  return cookies.filter(
    ({ domain, value }) => value !== '' && domain.replace(/^\./, '').endsWith(appHost(app)),
  );
}

/** Every request that asks an app host to clear, as it leaves the browser. */
export function recordClears(context: BrowserContext): string[] {
  const hosts: string[] = [];
  context.on('request', (request) => {
    const url = new URL(request.url());
    if (request.method() === 'POST' && url.pathname === CLEAR_ROUTE) hosts.push(url.host);
  });
  return hosts;
}

/** Answer every clear as if it had worked, without removing anything. */
export async function fakeClears(context: BrowserContext, origin = '**'): Promise<void> {
  await context.route(`${origin}${CLEAR_ROUTE}**`, (route) => {
    if (route.request().method() === 'POST') {
      return route.fulfill({
        json: { cleared: true },
        headers: {
          'Access-Control-Allow-Origin': `https://${hostname()}`,
          'Access-Control-Allow-Credentials': 'true',
        },
      });
    }
    const answer = `onmessage = () => parent.postMessage({ type: 'scout:storage-cleared', ok: true }, '*')`;
    return route.fulfill({ contentType: 'text/html', body: `<script>${answer}</script>` });
  });
}

/** Refuse the POSTs to `url` until the returned function is called. */
export async function refusePosts(context: BrowserContext, url: string) {
  const refuse: Parameters<BrowserContext['route']>[1] = (route) =>
    route.request().method() === 'POST' ? route.fulfill({ status: 500 }) : route.fallback();
  await context.route(url, refuse);
  return () => context.unroute(url, refuse);
}

/** A page on the app's own host that the launchpad does not control, as an old tab is. */
export async function ownPage(context: BrowserContext, app: string): Promise<Page> {
  const url = `https://${appHost(app)}/old-tab`;
  await context.route(url, (route) => route.fulfill({ contentType: 'text/html', body: 'old' }));
  const page = await context.newPage();
  await page.goto(url);
  return page;
}
