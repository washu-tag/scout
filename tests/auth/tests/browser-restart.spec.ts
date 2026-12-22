import {
  test,
  expect,
  type Browser,
  type BrowserContext,
  type Frame,
  type Page,
  type TestInfo,
} from '@playwright/test';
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

async function openAndWaitForCallback(page: Page, callbacks: string[], app: string) {
  await openInFrame(page, appUrl(app));
  await expect
    .poll(() => callbacks.includes(`${app}.${hostname}`), {
      timeout: 60_000,
      message: `${app} frame receives the Keycloak callback`,
    })
    .toBe(true);
}

async function openChatAndWaitForToken(page: Page) {
  await openInFrame(page, appUrl('chat'));
  const isChat = (f: Frame) => new URL(f.url() || 'about:blank').host === `chat.${hostname}`;
  await expect.poll(() => page.frames().some(isChat), { timeout: 30_000 }).toBe(true);
  // waitForFunction retries an evaluation the sign-in redirect cut off and throws on real errors.
  await page
    .frames()
    .find(isChat)!
    .waitForFunction(() => localStorage.getItem('token'), undefined, {
      timeout: 30_000,
    });
}

test.describe.serial('Browser restart', () => {
  const apps = framedApps(process.env.AUTH_TEST_SUBDOMAINS ?? '');
  const appsBesideChat = apps.filter((app) => app !== 'chat');
  let control: StorageState;
  let restart: StorageState;

  test.beforeAll(async ({ browser }, testInfo) => {
    test.setTimeout(TIME_LIMIT);
    if (appsBesideChat.length === 0) {
      throw new Error(
        `no framed app besides Chat in AUTH_TEST_SUBDOMAINS=${process.env.AUTH_TEST_SUBDOMAINS}`,
      );
    }
    const { page, callbacks } = await newPage(browser, testInfo);

    await test.step('sign in and open every framed app', async () => {
      await signInToScout(page, home, user);
      for (const app of appsBesideChat) await openAndWaitForCallback(page, callbacks, app);
      if (apps.includes('chat')) await openChatAndWaitForToken(page);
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
      for (const app of appsBesideChat) await openInFrame(page, appUrl(app));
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

    // Chat signs in from the token in its localStorage, which a restart keeps, so it shows no frame sign-in here.
    await test.step('open every framed app that signs in through Keycloak', async () => {
      for (const app of appsBesideChat) {
        await openAndWaitForCallback(page, callbacks, app);
        expect(refusals).toEqual([]);
      }
    });
    await page.context().close();
  });
});
