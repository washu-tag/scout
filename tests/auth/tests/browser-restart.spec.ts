import {
  test,
  expect,
  type Browser,
  type BrowserContext,
  type Page,
  type TestInfo,
} from '@playwright/test';
import { appUser, openApp } from '../helpers/app-user';
import { framedApps, isFrameRefusal, restartState } from '../helpers/restart-state';
import { openInFrame, signInAtKeycloak, signInToScout, TestUser } from '../helpers/scout-auth';

const hostname = process.env.SCOUT_HOSTNAME!;
const home = `https://${hostname}/`;
const user: TestUser = {
  username: process.env.AUTHORIZED_USER_USERNAME!,
  password: process.env.TEST_USER_PASSWORD!,
};
const TIME_LIMIT = 540_000;

type StorageState = Awaited<ReturnType<BrowserContext['storageState']>>;

const appUrl = (app: string) => `https://${app}.${hostname}/`;

async function newPage(browser: Browser, testInfo: TestInfo, storageState?: StorageState) {
  const context = await browser.newContext({
    storageState,
    ignoreHTTPSErrors: testInfo.project.use.ignoreHTTPSErrors,
  });
  const refusals: string[] = [];
  context.on('console', (message) => {
    if (isFrameRefusal(message.type(), message.text(), hostname)) refusals.push(message.text());
  });
  const callbacks: string[] = [];
  context.on('request', (request) => {
    const url = new URL(request.url());
    if (url.searchParams.has('code') && url.searchParams.has('state')) callbacks.push(url.host);
  });
  return { page: await context.newPage(), refusals, callbacks };
}

async function openAndSignIn(page: Page, callbacks: string[], app: string) {
  await openApp(page, app);
  await expect
    .poll(() => callbacks.includes(`${app}.${hostname}`), {
      timeout: 60_000,
      message: `${app} frame receives the Keycloak callback`,
    })
    .toBe(true);
  expect(await appUser(page, app)).toBe(user.username);
}

test.describe.serial('Browser restart', () => {
  const apps = framedApps(process.env.AUTH_TEST_SUBDOMAINS ?? '');
  let control: StorageState;
  let restart: StorageState;

  test.beforeAll(async ({ browser }, testInfo) => {
    test.setTimeout(TIME_LIMIT);
    if (apps.length === 0) {
      throw new Error(`no framed app in AUTH_TEST_SUBDOMAINS=${process.env.AUTH_TEST_SUBDOMAINS}`);
    }
    const { page, callbacks } = await newPage(browser, testInfo);

    await test.step('sign in and open every framed app', async () => {
      await signInToScout(page, home, user);
      for (const app of apps) await openAndSignIn(page, callbacks, app);
    });

    await test.step('build the control and restart states', async () => {
      const state = await page.context().storageState();
      control = restartState(state, hostname, apps, { keepLaunchpadSession: true });
      restart = restartState(state, hostname, apps, { keepLaunchpadSession: false });
      await page.context().close();
    });
  });

  test('control: a kept launchpad session cookie leaves an app frame on the Keycloak page', async ({
    browser,
  }, testInfo) => {
    test.setTimeout(TIME_LIMIT);
    const { page, refusals } = await newPage(browser, testInfo, control);

    await test.step('open the framed apps', async () => {
      for (const app of apps) await openInFrame(page, appUrl(app));
    });

    await test.step('see Keycloak refused in a frame', async () => {
      await expect
        .poll(() => refusals.length, {
          timeout: 60_000,
          message: 'invalid setup: no frame refusal in the control context',
        })
        .toBeGreaterThanOrEqual(1);
    });
    await page.context().close();
  });

  test('restart: the launchpad signs in at the top level, then every app loads in its frame', async ({
    browser,
  }, testInfo) => {
    test.setTimeout(TIME_LIMIT);
    const { page, refusals, callbacks } = await newPage(browser, testInfo, restart);

    await test.step('reach the Keycloak login page at the top level', async () => {
      await page.goto(home, { waitUntil: 'domcontentloaded' });
      await page.locator('#username').waitFor({ timeout: 30_000 });
      expect(new URL(page.url()).host).toBe(`keycloak.${hostname}`);
      const appFrames = page
        .frames()
        .filter((f) => apps.some((app) => f.url().startsWith(appUrl(app))));
      expect(appFrames).toEqual([]);
    });

    await test.step('sign in at Keycloak', async () => {
      await signInAtKeycloak(page, user);
    });

    await test.step('open every framed app', async () => {
      for (const app of apps) {
        await openAndSignIn(page, callbacks, app);
        expect(refusals).toEqual([]);
      }
    });
    await page.context().close();
  });
});
