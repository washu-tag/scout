import { randomUUID } from 'node:crypto';
import { test, expect, type Cookie, type Page } from '@playwright/test';
import {
  appFrame,
  appHost,
  appNames,
  appUser,
  home,
  hostname,
  openInLaunchpad,
  TEMPORAL_LOGIN,
} from '../helpers/app-user';
import { KeycloakAdmin } from '../helpers/keycloak-admin';
import { restartState } from '../helpers/restart-state';
import { clearState, signInToScout } from '../helpers/scout-auth';
import {
  appLoginUsernames,
  appShows,
  cleanUpUsers,
  CLEAR_ROUTE,
  cookiesOf,
  edgeSignIn,
  expireSignIn,
  fakeClears,
  followSignIn,
  ownPage,
  recordClears,
  refusePosts,
  signIn,
  signOut,
  twoUsers,
} from '../helpers/two-users';

// ADR 0051: in one browser, an app never opens as the user who was there before.
// A password of this run only: a killed run leaves administrators nobody can sign in as.
const { admin, next, member } = twoUsers(randomUUID());
const deployed = (process.env.AUTH_TEST_SUBDOMAINS ?? '').split(',').map((sub) => sub.trim());
const side = (...apps: string[]) => apps.filter((app) => deployed.includes(app));
const apps = side(...appNames);
// One app for the cases that do not depend on the app.
const [app] = side('grafana', 'superset', 'jupyter', 'chat', 'data-explorer', 'xnat');

const alert = (page: Page) => page.getByRole('alert').filter({ hasText: /couldn't prepare/ });
const signedOut = (page: Page) => page.getByRole('alert').filter({ hasText: /signed out/ });
const keycloakForm = (page: Page) => page.locator('#username');
const retry = (page: Page) => page.getByRole('button', { name: 'Retry' });
const appFrames = (page: Page) => apps.flatMap((name) => appFrame(page, name) ?? []);
// Temporal keeps its login in its host's storage; a page there that is not Temporal's sees it
// without a new sign-in.
const temporalLogin = (tab: Page) =>
  tab.evaluate((key) => localStorage.getItem(key) !== null, TEMPORAL_LOGIN);
// JupyterHub's request token, on the path /hub/: it signs nobody in, and the Hub replaces one
// that is not the user's.
const isLogin = ({ name }: Cookie) => name !== '_xsrf';

test.describe('App logins follow the Scout sign-in', () => {
  // One worker: every test signs in as the same users, whom the hooks create and clean up.
  test.describe.configure({ mode: 'default' });
  test.setTimeout(300_000);

  test.beforeAll(async () => {
    if (!app) throw new Error('AUTH_TEST_SUBDOMAINS names no app');
    const keycloak = new KeycloakAdmin();
    for (const user of [admin, next, member]) {
      const email = `${user.username}@${hostname()}`;
      await keycloak.createUser({ ...user, firstName: 'App', lastName: 'Login', email });
    }
  });

  test.afterAll(async () => {
    await cleanUpUsers(new KeycloakAdmin(), appLoginUsernames);
  });

  test('control: an app shows the earlier user when nothing is cleared', async ({ page }) => {
    await signIn(page, admin);
    await appShows(page, app, admin.username);
    await fakeClears(page.context());
    await expireSignIn(page.context());
    await signIn(page, next);
    await appShows(page, app, admin.username);
  });

  for (const [how, end] of [
    ['Sign out', signOut],
    ['an expired sign-in', (page: Page) => expireSignIn(page.context())],
  ] as const) {
    test(`after ${how}, every app shows the next user`, async ({ page }) => {
      await signIn(page, admin);
      for (const name of apps) await appShows(page, name, admin.username);
      await end(page);
      await signIn(page, next);
      for (const name of apps) await appShows(page, name, next.username);
    });
  }

  test('Sign out ends the Keycloak session', async ({ page }) => {
    await signIn(page, admin);
    await signOut(page);
    await edgeSignIn(page).click();
    await expect(keycloakForm(page)).toBeVisible({ timeout: 30_000 });
  });

  test('after a browser restart, an app with a lasting login shows the next user', async ({
    page,
    browser,
  }, testInfo) => {
    const lasting = side('grafana', 'chat');
    test.skip(lasting.length === 0, 'neither Grafana nor Chat is deployed');
    await signIn(page, admin);
    for (const name of lasting) await appShows(page, name, admin.username);
    const before = await page.context().storageState();
    const context = await browser.newContext({
      storageState: restartState(before, hostname(), [], { keepLaunchpadSession: false }),
      ignoreHTTPSErrors: testInfo.project.use.ignoreHTTPSErrors,
    });
    for (const name of lasting) {
      expect(await cookiesOf(context, name), `${name} login after the restart`).not.toEqual([]);
    }
    const restarted = await context.newPage();
    await signIn(restarted, next);
    for (const name of lasting) await appShows(restarted, name, next.username);
    await context.close();
  });

  test('a deep link into an app opens as the next user', async ({ page }) => {
    await signIn(page, admin);
    await appShows(page, app, admin.username);
    await expireSignIn(page.context());
    await signIn(page, next, `https://${appHost(app)}/`);
    expect(await appUser(page, app)).toBe(next.username);
    expect(new URL(page.url()).host).toBe(hostname());
  });

  test('the logins of apps that the next user never opens are gone', async ({ page }) => {
    await signIn(page, admin);
    const values: Record<string, string[]> = {};
    for (const name of apps) {
      await appShows(page, name, admin.username);
      const cookies = (await cookiesOf(page.context(), name)).filter(isLogin);
      expect(cookies, `${name} has a login`).not.toEqual([]);
      values[name] = cookies.map((cookie) => cookie.value);
    }
    const tab = apps.includes('temporal') ? await ownPage(page.context(), 'temporal') : null;
    if (tab) expect(await temporalLogin(tab), 'temporal has a stored login').toBe(true);
    await expireSignIn(page.context());
    // Not an administrator: has no tile for Grafana or MinIO.
    await signIn(page, member);
    for (const name of apps) {
      const left = async () =>
        (await cookiesOf(page.context(), name))
          .filter((cookie) => values[name].includes(cookie.value))
          .map((cookie) => cookie.name);
      const gone = { timeout: 30_000, message: `${name} cookies of the earlier user` };
      await expect.poll(left, gone).toEqual([]);
    }
    const earlier = { message: 'temporal login of the earlier user' };
    if (tab) await expect.poll(() => temporalLogin(tab), earlier).toBe(false);
  });

  test('Sign out and a new sign-in of the same user clear nothing', async ({ page, context }) => {
    await signIn(page, admin);
    await appShows(page, app, admin.username);
    await appFrame(page, app)!.evaluate(() => localStorage.setItem('draft', 'kept'));
    const cleared = recordClears(context);
    await signOut(page);
    await signIn(page, admin);
    await appShows(page, app, admin.username);
    const draft = appFrame(page, app)!.evaluate(() => localStorage.getItem('draft'));
    expect(await draft).toBe('kept');
    expect(cleared).toEqual([]);
  });

  test('two tabs that sign in together clear once', async ({ page, context }) => {
    await signIn(page, admin);
    await appShows(page, app, admin.username);
    const earlier = await cookiesOf(context, app);
    await expireSignIn(context);
    await signIn(page, next);
    await expect.poll(() => clearState(page), { timeout: 30_000 }).toBe('done');
    // The edge has the next user; the launchpad must sign in, over the earlier user's app login.
    await context.clearCookies({ name: /next-auth\.session-token|scout-cleared/ });
    await context.addCookies(earlier);
    const full: string[] = [];
    context.on('request', (request) => {
      if (request.method() !== 'POST' || !request.url().includes('/api/clear-state')) return;
      if (request.postDataJSON().full) full.push(request.url());
    });
    const second = await context.newPage();
    await Promise.all([page, second].map((tab) => signIn(tab, next)));
    await appShows(page, app, next.username);
    await appShows(second, app, next.username);
    expect(full).toHaveLength(1);
  });

  test('an app that cannot be cleared ends the sign-in of the next user', async ({
    page,
    context,
  }) => {
    await signIn(page, admin);
    await appShows(page, app, admin.username);
    await refusePosts(context, `https://${appHost(app)}${CLEAR_ROUTE}**`);
    await expireSignIn(context);
    await signInToScout(page, home(), next);
    await expect(signedOut(page)).toContainText(
      `from ${appHost(app)}. Close every other tab that shows one of these apps`,
      { timeout: 60_000 },
    );
    await expect(page.locator('iframe')).toHaveCount(0);
    const edge = async () =>
      (await page.request.get(`https://auth.${hostname()}/oauth2/auth`)).status();
    await expect.poll(edge, { timeout: 30_000, message: 'the sign-in at the edge' }).toBe(401);
    await page.getByRole('button', { name: 'Try again' }).click();
    await edgeSignIn(page).click({ timeout: 30_000 });
    await expect(keycloakForm(page)).toBeVisible({ timeout: 30_000 });
  });

  test('no app opens until the launchpad can save what it cleared', async ({ page, context }) => {
    await signIn(page, admin);
    await appShows(page, app, admin.username);
    const allow = await refusePosts(context, '**/api/clear-state*');
    await expireSignIn(context);
    await signIn(page, next);
    await openInLaunchpad(page, app);
    await expect(alert(page)).toContainText('your apps', { timeout: 60_000 });
    expect(appFrames(page)).toEqual([]);
    await allow();
    await retry(page).click();
    expect(await appUser(page, app)).toBe(next.username);
  });

  for (const [how, go] of [
    ['a frame that moves there', (page: Page, url: string) => appFrame(page, app)!.goto(url)],
    ['a deep link', (page: Page, url: string) => page.goto(`${home()}open/${new URL(url).host}/`)],
  ] as const) {
    test(`a host without a tile opens only after its clear: ${how}`, async ({ page, context }) => {
      const other = `https://other.${hostname()}`;
      const frame = () => page.frames().find((frame) => frame.url().startsWith(other));
      // As the launchpad's apps do, the page tells the launchpad where its frame is.
      const body = `<script>parent.postMessage({ type: 'scout:location', href: location.href }, '*')</script>`;
      await context.route(`${other}/`, (route) =>
        route.fulfill({ contentType: 'text/html', body }),
      );
      await fakeClears(context, other);
      const allow = await refusePosts(context, `${other}${CLEAR_ROUTE}**`);
      await signIn(page, admin);
      await appShows(page, app, admin.username);
      // The launchpad removes the frame while it still loads.
      await go(page, `${other}/`).catch(() => undefined);
      await expect(alert(page)).toBeVisible({ timeout: 60_000 });
      expect(frame()).toBeUndefined();
      await allow();
      await retry(page).click();
      await expect.poll(() => Boolean(frame()), { timeout: 30_000 }).toBe(true);
      await expect(alert(page)).toBeHidden();
    });
  }

  test('another tab closes its app before the first clear', async ({ page, context }) => {
    await signIn(page, admin);
    await appShows(page, app, admin.username);
    const second = await context.newPage();
    const open: number[] = [];
    await context.route(`**${CLEAR_ROUTE}**`, async (route) => {
      if (route.request().method() === 'POST') open.push(appFrames(page).length);
      await route.fallback();
    });
    await expireSignIn(context);
    await signIn(second, next);
    await expect.poll(() => open[0], { timeout: 30_000 }).toBe(0);
  });

  test('a tab of the earlier user follows the next user', async ({ page, context }) => {
    const adminTools = page.getByRole('heading', { name: 'Admin Tools' });
    await signIn(page, admin);
    await expect(adminTools).toBeVisible();
    const second = await context.newPage();
    await second.goto(home());
    await signOut(second);
    // Not an administrator: the launchpad shows this user no Admin Tools.
    await signIn(second, member);
    await page.bringToFront();
    await followSignIn(page, member);
    await expect(adminTools).toBeHidden({ timeout: 30_000 });
    await expect(page.locator('#scout-nav')).toBeVisible();
  });

  test("the earlier user's old tab of an app keeps the next user signed in", async ({
    page,
    context,
  }) => {
    const [old] = side('grafana', 'superset');
    test.skip(!old, 'neither Grafana nor Superset is deployed');
    await signIn(page, admin);
    await appShows(page, old, admin.username);
    const tab = await ownPage(context, old);
    await expireSignIn(context);
    await signIn(page, next);
    await expect.poll(() => cookiesOf(context, old), { timeout: 30_000 }).toEqual([]);
    const path = old === 'grafana' ? '/api/user' : '/api/v1/me/';
    expect(await tab.evaluate(async (path) => (await fetch(path)).status, path)).toBe(401);
    expect(await page.evaluate(async () => (await fetch('/api/session')).status)).toBe(204);
  });

  test("the next user cannot open the earlier user's notebook server, which keeps running", async ({
    page,
    context,
  }) => {
    test.skip(!deployed.includes('jupyter'), 'JupyterHub is not deployed');
    // A pod that starts or stops on the browser's own machine cuts off the browser's open requests.
    const cutOff = (error: Error) => {
      if (!error.message.includes('Failed to fetch')) throw error;
      return 'cut off' as const;
    };
    const server = () =>
      appFrame(page, 'jupyter')!
        .evaluate(async () => {
          const xsrf = document.cookie.match(/(?:^|; )_xsrf=([^;]+)/)?.[1] ?? '';
          const answer = await fetch('/hub/api/user', { headers: { 'X-XSRFToken': xsrf } });
          return (await answer.json()).servers?.['']?.ready ?? false;
        })
        .catch(cutOff);
    const ownServer = (method: 'POST' | 'DELETE') =>
      appFrame(page, 'jupyter')!
        .evaluate(
          async ([method, username]) => {
            const xsrf = document.cookie.match(/(?:^|; )_xsrf=([^;]+)/)?.[1] ?? '';
            const url = `/hub/api/users/${username}/server`;
            return (await fetch(url, { method, headers: { 'X-XSRFToken': xsrf } })).status;
          },
          [method, admin.username],
        )
        .catch(cutOff);
    const openServer = () =>
      page.goto(`${home()}open/${admin.username}.${appHost('jupyter')}/user/${admin.username}/lab`);
    const serverLogins = async () =>
      (await cookiesOf(context, 'jupyter'))
        .map((cookie) => cookie.name)
        .filter((name) => name.endsWith(`jupyterhub-user-${admin.username}`));
    await signIn(page, admin);
    await appShows(page, 'jupyter', admin.username);
    expect([201, 202, 400, 'cut off']).toContain(await ownServer('POST'));
    await expect.poll(server, { timeout: 150_000, message: 'the server starts' }).toBe(true);
    await openServer();
    const login = { timeout: 60_000, message: "a login on the user's own notebook host" };
    await expect.poll(serverLogins, login).not.toEqual([]);

    await signOut(page);
    await signIn(page, member);
    const gone = { timeout: 30_000, message: 'the login of the earlier user' };
    await expect.poll(serverLogins, gone).toEqual([]);
    const answers: number[] = [];
    context.on('response', (response) => {
      const url = new URL(response.url());
      const own = url.pathname.includes(`/user/${admin.username}/`);
      if (own && response.frame() !== page.mainFrame()) answers.push(response.status());
    });
    await openServer();
    await expect
      .poll(() => answers.some((status) => [403, 404].includes(status)), { timeout: 60_000 })
      .toBe(true);
    expect(answers).not.toContain(200);

    await signOut(page);
    await signIn(page, admin);
    await appShows(page, 'jupyter', admin.username);
    expect(await server()).toBe(true);
    expect([202, 204, 'cut off']).toContain(await ownServer('DELETE'));
    await expect.poll(server, { timeout: 60_000, message: 'the server stops' }).toBe(false);
  });
});
