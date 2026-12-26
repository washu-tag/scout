import { randomUUID } from 'crypto';
import { test, expect } from '@playwright/test';
import { appFrame, appUser } from '../helpers/app-user';
import { KeycloakAdmin } from '../helpers/keycloak-admin';
import { signInToScout } from '../helpers/scout-auth';

const hostname = process.env.SCOUT_HOSTNAME!;
const password = process.env.TEST_USER_PASSWORD!;

// UUID per run: the iframe-defaults Event function fires on user.created (first
// OAuth login for a given identity), so a static user would silently no-op.
test('new users get iframeSandbox settings enabled', async ({ page }) => {
  const username = `iframe-seed-${randomUUID()}`;

  const keycloak = new KeycloakAdmin();
  await keycloak.createUser({
    username,
    password,
    email: `${username}@scout.test`,
    firstName: 'IframeSeed',
    lastName: 'Test',
    groups: ['scout-user'],
  });

  await signInToScout(page, `https://chat.${hostname}/`, { username, password });

  // The edge opens chat inside the launchpad (ADR 0042). Open WebUI keeps its sign-in in that frame's
  // cookies, so the settings request is a same-origin fetch from the frame. A sign-in redirect can cut
  // an evaluation off; the poll tries again.
  expect(await appUser(page, 'chat')).toBe(username);

  await expect
    .poll(
      async () => {
        const frame = appFrame(page, 'chat');
        if (!frame) return null;
        return frame
          .evaluate(async () => {
            const resp = await fetch('/api/v1/users/user/settings');
            if (!resp.ok) return null;
            const body = (await resp.json()) as {
              ui?: { iframeSandboxAllowSameOrigin?: boolean; iframeSandboxAllowForms?: boolean };
            };
            return {
              sameOrigin: body?.ui?.iframeSandboxAllowSameOrigin ?? null,
              forms: body?.ui?.iframeSandboxAllowForms ?? null,
            };
          })
          .catch(() => null);
      },
      { timeout: 90000, intervals: [500, 1000, 2000, 3000] },
    )
    .toEqual({ sameOrigin: true, forms: true });
});
