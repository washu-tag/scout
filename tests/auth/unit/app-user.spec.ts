import { test, expect, type Page } from '@playwright/test';
import { appFrame, appUser, readUser } from '../helpers/app-user';

const HOST = 'scout.test';
const jwt = (claims: object) =>
  `header.${Buffer.from(JSON.stringify(claims)).toString('base64url')}.signature`;

interface Shown {
  url: string;
  status?: number;
  body?: unknown;
  text?: string;
  cookie?: string;
  storage?: Record<string, string>;
  cookies?: { name: string; value: string }[];
  cutOff?: boolean;
}

/** A page with one frame whose evaluate runs here, against fake browser globals. */
function pageWith(shown: Shown) {
  const asked: { url: string; headers: Record<string, string> }[] = [];
  const clicks: string[] = [];
  const frame = {
    url: () => shown.url,
    getByRole: (_role: string, { name }: { name: RegExp }) => ({
      click: async () => void clicks.push(String(name)),
    }),
    evaluate: async (read: (arg: unknown) => unknown, arg: unknown) => {
      if (shown.cutOff) throw new Error('Execution context was destroyed');
      const real = globalThis.fetch;
      Object.assign(globalThis, {
        document: { cookie: shown.cookie ?? '' },
        localStorage: { getItem: (key: string) => shown.storage?.[key] ?? null },
        fetch: async (url: string, init: { headers: Record<string, string> }) => {
          asked.push({ url, headers: init.headers });
          return new Response(shown.text ?? JSON.stringify(shown.body), {
            status: shown.status ?? 200,
          });
        },
      });
      try {
        return await read(arg);
      } finally {
        globalThis.fetch = real;
      }
    },
  };
  const page = {
    frames: () => [{ url: () => '' }, { url: () => `https://${HOST}/` }, frame],
    context: () => ({ cookies: async () => shown.cookies ?? [] }),
  } as unknown as Page;
  return { page, asked, clicks };
}

const answers = {
  superset: { path: '/superset/dashboard/scout/', body: { result: { username: 'ada' } } },
  grafana: { path: '/', body: { login: 'ada', name: 'Ada L' } },
  jupyter: { path: '/hub/home', body: { name: 'ada' } },
  chat: { path: '/', body: { email: 'ada@example.com', name: 'Ada L' } },
  'data-explorer': { path: '/', body: { username: 'ada', name: 'Ada L' } },
};

test.beforeAll(() => {
  process.env.SCOUT_HOSTNAME = HOST;
  process.env.KEYCLOAK_ADMIN_PASSWORD = 'unit';
});

for (const [app, { path, body }] of Object.entries(answers)) {
  test(`${app}: the username comes from the app's own answer`, async () => {
    const { page } = pageWith({ url: `https://${app}.${HOST}${path}`, body });
    expect(await readUser(page, app)).toEqual({ user: 'ada' });
    expect(await appUser(page, app)).toBe('ada');
  });
}

test('appUser waits until the app has signed its user in', async () => {
  const shown = { url: `https://grafana.${HOST}/login`, body: { login: 'ada' } };
  const { page, asked } = pageWith(shown);
  const user = appUser(page, 'grafana');
  await expect.poll(() => asked.length, { timeout: 300 }).toBe(0);
  shown.url = `https://grafana.${HOST}/`;
  expect(await user).toBe('ada');
});

test('temporal: the username is a claim of the token in the browser storage', async () => {
  const url = `https://temporal.${HOST}/`;
  const AuthUser = JSON.stringify({ accessToken: jwt({ preferred_username: 'ada' }) });
  expect(await readUser(pageWith({ url, storage: { AuthUser } }).page, 'temporal')).toEqual({
    user: 'ada',
  });
  expect(await readUser(pageWith({ url }).page, 'temporal')).toEqual({
    nobody: 'no AuthUser in the browser storage',
  });
  expect(await readUser(pageWith({ url, storage: { AuthUser: '{}' } }).page, 'temporal')).toEqual({
    nobody: 'the answer names no user',
  });
});

test('jupyter: the _xsrf cookie goes along as a header, other apps send none', async () => {
  const cookie = 'a=1; _xsrf=2|abc; b=3';
  const hub = pageWith({ url: `https://jupyter.${HOST}/hub/home`, cookie, body: { name: 'ada' } });
  await readUser(hub.page, 'jupyter');
  expect(hub.asked).toEqual([{ url: '/hub/api/user', headers: { 'X-XSRFToken': '2|abc' } }]);

  const grafana = pageWith({ url: `https://grafana.${HOST}/`, body: { login: 'ada' } });
  await readUser(grafana.page, 'grafana');
  expect(grafana.asked).toEqual([{ url: '/api/user', headers: {} }]);
});

test('grafana and superset: a login page is never asked, because a 401 ends the Scout session', async () => {
  for (const app of ['grafana', 'superset']) {
    const { page, asked } = pageWith({ url: `https://${app}.${HOST}/login/`, status: 401 });
    expect(await readUser(page, app)).toEqual({ nobody: 'on the login page' });
    expect(asked).toEqual([]);
  }
});

test('nobody carries the reason: no frame, a refusal, a cut-off evaluation, no name', async () => {
  const url = `https://chat.${HOST}/`;
  expect(await readUser(pageWith({ url }).page, 'grafana')).toEqual({ nobody: 'no frame' });
  expect(await readUser(pageWith({ url, status: 401 }).page, 'chat')).toEqual({
    nobody: 'HTTP 401 from /api/v1/auths/',
  });
  expect(await readUser(pageWith({ url, cutOff: true }).page, 'chat')).toEqual({
    nobody: 'cut off: Execution context was destroyed',
  });
  expect(await readUser(pageWith({ url, body: {} }).page, 'chat')).toEqual({
    nobody: 'the answer names no user',
  });
  const superset = pageWith({ url: `https://superset.${HOST}/`, body: {} });
  expect(await readUser(superset.page, 'superset')).toEqual({ nobody: 'the answer names no user' });
});

test('xnat: the login is plain text, and the login page that XNAT sends to a visitor is nobody', async () => {
  const url = `https://xnat.${HOST}/app/template/Index.vm`;
  const { page, asked } = pageWith({ url, text: 'ada\n' });
  expect(await readUser(page, 'xnat')).toEqual({ user: 'ada' });
  expect(asked.map((request) => request.url)).toEqual(['/xapi/users/username']);
  const visitor = pageWith({ url, text: '<!DOCTYPE html><title>XNAT Login</title>' });
  expect(await readUser(visitor.page, 'xnat')).toEqual({ nobody: 'the answer names no user' });
});

test('data-explorer: the answer to a browser without a login is nobody', async () => {
  const url = `https://data-explorer.${HOST}/`;
  const { page } = pageWith({ url, status: 440, body: { detail: 'Please sign in again.' } });
  expect(await readUser(page, 'data-explorer')).toEqual({ nobody: 'HTTP 440 from /api/me' });
});

test('an app without an entry is an error, not nobody', async () => {
  const { page } = pageWith({ url: `https://unknown.${HOST}/` });
  await expect(readUser(page, 'unknown')).rejects.toThrow('no app-user entry for unknown');
});

test('appFrame: only the frame on the app host counts', () => {
  const { page } = pageWith({ url: `https://chat.${HOST}/c/1` });
  expect(appFrame(page, 'chat')?.url()).toBe(`https://chat.${HOST}/c/1`);
  expect(appFrame(page, 'grafana')).toBeUndefined();
});

test.describe('minio', () => {
  const url = `https://minio.${HOST}/overview`;
  const cookies = [{ name: 'idp-refresh-token', value: jwt({ sub: 'id-1' }) }];
  let keycloakStatus: number;
  const realFetch = globalThis.fetch;

  test.beforeEach(() => {
    keycloakStatus = 200;
    globalThis.fetch = (async (input: string) => {
      if (input.endsWith('/openid-connect/token')) return Response.json({ access_token: 't' });
      expect(input).toBe(`https://keycloak.${HOST}/admin/realms/scout/users/id-1`);
      return Response.json({ id: 'id-1', username: 'ada' }, { status: keycloakStatus });
    }) as typeof fetch;
  });
  test.afterEach(() => {
    globalThis.fetch = realFetch;
  });

  test('the username is that of the Keycloak user in the refresh token', async () => {
    expect(await readUser(pageWith({ url, body: {}, cookies }).page, 'minio')).toEqual({
      user: 'ada',
    });
  });

  test('a refresh token without a console session names nobody', async () => {
    expect(await readUser(pageWith({ url, status: 401, cookies }).page, 'minio')).toEqual({
      nobody: 'HTTP 401 from /api/v1/session',
    });
  });

  test('a console session without a refresh token names nobody', async () => {
    expect(await readUser(pageWith({ url, body: {} }).page, 'minio')).toEqual({
      nobody: 'the answer names no user',
    });
  });

  test('a failed Keycloak lookup is an error, not nobody', async () => {
    keycloakStatus = 404;
    const { page } = pageWith({ url, body: {}, cookies });
    await expect(readUser(page, 'minio')).rejects.toThrow('Failed to look up user id-1 (404)');
  });

  test('its login page needs a click on the SSO button', async () => {
    const { page, clicks } = pageWith({ url: `https://minio.${HOST}/login` });
    expect(await readUser(page, 'minio')).toEqual({ nobody: 'on the login page' });
    expect(clicks).toEqual(['/SSO/']);
  });
});
