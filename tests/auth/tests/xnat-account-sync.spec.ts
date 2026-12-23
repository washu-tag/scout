import { test, expect } from '@playwright/test';
import { openInFrame, signInToScout, TestUser } from '../helpers/scout-auth';

// Run by tests/xnat/account-sync-e2e.sh, which makes the user and passes the XNAT login
// that the openid plugin derives from the username.
const user: TestUser = {
  username: process.env.XNAT_SYNC_USERNAME ?? '',
  password: process.env.XNAT_SYNC_PASSWORD ?? '',
};
const login = process.env.XNAT_SYNC_LOGIN ?? '';
const hostname = process.env.SCOUT_HOSTNAME!;
const xnat = `https://xnat.${hostname}`;

test.skip(!user.username, 'run by tests/xnat/account-sync-e2e.sh');

test('XNAT account sync: the user signs in to XNAT through Keycloak', async ({ page }) => {
  await signInToScout(page, `https://${hostname}/`, user);
  const frame = await openInFrame(page, `${xnat}/`);
  // An early API probe can replace the session carrying the OpenID callback.
  await frame.locator('a[href*="Logout"], a[href*="logout"]').first().waitFor({ timeout: 60000 });
  // page.request shares the browser's cookies and sends no Sec-Fetch headers, so the
  // edge answers it directly instead of opening the launchpad (ADR 0042).
  await expect
    .poll(
      async () => {
        const response = await page.request.get(`${xnat}/xapi/users/username`, {
          maxRedirects: 0,
        });
        return response.status() === 200 ? (await response.text()).trim() : '';
      },
      { timeout: 60000, message: 'XNAT signs the browser in as the derived XNAT login' },
    )
    .toBe(login);
});
