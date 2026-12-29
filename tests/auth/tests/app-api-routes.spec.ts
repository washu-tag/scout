import { test, expect } from '@playwright/test';
import { signInToScout, TestUser } from '../helpers/scout-auth';

const hostname = process.env.SCOUT_HOSTNAME!;
const user: TestUser = {
  username: process.env.AUTHORIZED_USER_USERNAME!,
  password: process.env.TEST_USER_PASSWORD!,
};
const deployed = process.env.AUTH_TEST_SUBDOMAINS?.split(',').map((sub) => sub.trim());

// Background requests that each app answers with 401 while its user has no app login.
const backgroundRequests = [
  { app: 'grafana', method: 'GET', path: '/api/user' },
  { app: 'grafana', method: 'GET', path: '/apis/dashboard.grafana.app/v1beta1/namespaces/default' },
  { app: 'superset', method: 'GET', path: '/api/v1/me/' },
  { app: 'superset', method: 'POST', path: '/superset/explore_json/' },
  { app: 'superset', method: 'GET', path: '/tabstateview/1' },
  { app: 'superset', method: 'GET', path: '/datasource/get/table/1/' },
  { app: 'temporal', method: 'GET', path: '/api/v1/namespaces' },
  { app: 'temporal', method: 'GET', path: '/auth/refresh' },
];

for (const { app, method, path } of backgroundRequests) {
  test(`${app} ${method} ${path}: a 401 of the app keeps the Scout sign-in`, async ({ page }) => {
    test.skip(!!deployed && !deployed.includes(app), 'not deployed');
    await signInToScout(page, `https://${hostname}/`, user);
    const scoutSignIn = async () =>
      (await page.request.get(`https://auth.${hostname}/oauth2/auth`)).status();
    expect(await scoutSignIn()).toBe(202);

    // page.request shares the browser's cookies, which hold no login of this app.
    const response = await page.request.fetch(`https://${app}.${hostname}${path}`, {
      method,
      maxRedirects: 0,
    });
    expect(response.status()).toBe(401);
    expect(await response.text()).not.toContain('/oauth2/start');
    expect(await scoutSignIn()).toBe(202);
  });
}
