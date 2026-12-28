import { expect, FrameLocator, Page } from '@playwright/test';

export interface TestUser {
  username: string;
  password: string;
}

/**
 * Perform the full Scout sign-in flow on the given page.
 *
 * Navigates to `targetUrl`, which triggers the OAuth2 Proxy → Keycloak
 * redirect chain. The identity-provider-redirector is disabled in global
 * setup so Keycloak shows the username/password form directly.
 *
 * After this function returns, the page is on the final post-login page
 * (either "Access Pending" 403 or the actual service page) and the
 * `_oauth2_proxy` cookie is set in the page's browser context.
 */
export async function signInToScout(page: Page, targetUrl: string, user: TestUser): Promise<void> {
  // Navigate to target — OAuth2 Proxy serves the sign-in page as 401
  const signInResponse = await page.goto(targetUrl, { waitUntil: 'domcontentloaded' });
  if (signInResponse?.status() !== 401) {
    throw new Error(`Expected 401 sign-in page at ${targetUrl}, got ${signInResponse?.status()}`);
  }

  // Click "Sign In" — submits form to OAuth2 Proxy, which redirects to Keycloak
  await page.locator('button.btn').click();

  await signInAtKeycloak(page, user);
}

/** Fill Keycloak's login form, which the page shows or is about to show, and accept the terms. */
export async function signInAtKeycloak(page: Page, user: TestUser): Promise<void> {
  const { username, password } = user;

  // Wait for Keycloak login form
  await page.waitForSelector('#username', { timeout: 30000 });

  // Fill credentials and submit
  await page.fill('#username', username);
  await page.fill('#password', password);
  await page.click('#kc-login');

  // Wait for navigation to settle after the redirect chain completes
  await page.waitForLoadState('domcontentloaded', { timeout: 30000 });

  await acceptScoutTermsIfPresent(page);
}

async function acceptScoutTermsIfPresent(page: Page): Promise<void> {
  const heading = page.getByRole('heading', { name: /Terms of Use$/ });
  if (!(await heading.isVisible({ timeout: 3000 }).catch(() => false))) {
    return;
  }
  await page.getByRole('button', { name: 'Continue', exact: true }).click();
  await page.waitForLoadState('domcontentloaded', { timeout: 30000 });
}

/** Whether the launchpad has cleared this browser's app logins: off, clear or done (ADR 0051). */
export function clearState(page: Page): Promise<string | undefined> {
  return page
    .evaluate(async () => (await (await fetch('/api/clear-state')).json()).state)
    .catch(() => undefined);
}

/**
 * Load a service page in a frame on the launchpad's home page.
 *
 * A top-level load of a service URL opens in the launchpad (ADR 0042), which frames only
 * chips the user's audience allows, so a non-admin never reaches an admin service that
 * way. A frame load reaches the service directly. The home page is loaded first so that
 * no redirect still under way replaces the page and its frame. The frame waits for the
 * launchpad's clear after a change of user, which would remove the login the frame stores.
 */
export async function openInFrame(page: Page, url: string): Promise<FrameLocator> {
  const home = `https://${process.env.SCOUT_HOSTNAME}/`;
  await page.goto(home, { waitUntil: 'domcontentloaded' });
  await page.waitForURL(home, { timeout: 60000 });
  await page.locator('#scout-nav').waitFor({ timeout: 60000 });
  await expect.poll(() => clearState(page), { timeout: 60000 }).toMatch(/^(done|off)$/);
  await page.evaluate((src) => {
    const frame = document.createElement('iframe');
    frame.id = 'service-under-test';
    frame.style.cssText = 'position:fixed;inset:0;width:100%;height:100%;z-index:100;border:0';
    frame.src = src;
    document.body.append(frame);
  }, url);
  return page.frameLocator('#service-under-test');
}
