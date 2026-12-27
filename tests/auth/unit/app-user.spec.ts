import { test, expect, type Page } from '@playwright/test';
import { appFrame, appUser, readUser } from '../helpers/app-user';

const HOST = 'scout.test';
const jwt = (claims: object) =>
  `header.${Buffer.from(JSON.stringify(claims)).toString('base64url')}.signature`;
const at = (app: string, path = '/') => `https://${app}.${HOST}${path}`;
const NO_NAME = 'the answer names no user';
const cookies = [{ name: 'idp-refresh-token', value: jwt({ sub: 'id-1' }) }];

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

const AuthUser = JSON.stringify({ accessToken: jwt({ preferred_username: 'ada' }) });
const answers = {
  superset: { path: '/superset/dashboard/scout/', body: { result: { username: 'ada' } } },
  grafana: { path: '/', body: { login: 'ada', name: 'Ada L' } },
  jupyter: { path: '/hub/home', body: { name: 'ada' } },
  chat: { path: '/', body: { email: 'lovelace@scout.example', name: 'Ada L' } },
  'data-explorer': { path: '/', body: { username: 'ada', name: 'Ada L' } },
  temporal: { path: '/', storage: { AuthUser } },
};

const KEYCLOAK_USERS = at('keycloak', '/admin/realms/scout/users');
const realFetch = globalThis.fetch;
let keycloakStatus: number;

test.beforeAll(() => {
  process.env.SCOUT_HOSTNAME = HOST;
  process.env.KEYCLOAK_ADMIN_PASSWORD = 'unit';
});
test.beforeEach(() => {
  keycloakStatus = 200;
  globalThis.fetch = (async (input: string) => {
    if (input.endsWith('/openid-connect/token')) return Response.json({ access_token: 't' });
    const ada = { id: 'id-1', username: 'ada' };
    const byEmail = input.startsWith(`${KEYCLOAK_USERS}?email=`);
    if (!byEmail) expect(input).toBe(`${KEYCLOAK_USERS}/id-1`);
    const found = input.endsWith('?email=lovelace%40scout.example&exact=true') ? [ada] : [];
    return Response.json(byEmail ? found : ada, { status: keycloakStatus });
  }) as typeof fetch;
});
test.afterEach(() => {
  globalThis.fetch = realFetch;
});

for (const [app, { path, ...shown }] of Object.entries(answers)) {
  test(`${app}: the username comes from the app's own answer`, async () => {
    const { page } = pageWith({ url: at(app, path), ...shown });
    expect(await readUser(page, app)).toEqual({ user: 'ada' });
    expect(await appUser(page, app)).toBe('ada');
  });
}

test('appUser waits until the app has signed its user in', async () => {
  const shown = { url: at('grafana', '/login'), body: { login: 'ada' } };
  const { page, asked } = pageWith(shown);
  const user = appUser(page, 'grafana');
  await expect.poll(() => asked.length, { timeout: 300 }).toBe(0);
  shown.url = at('grafana');
  expect(await user).toBe('ada');
});

test('jupyter: the _xsrf cookie goes along as a header, other apps send none', async () => {
  const cookie = 'a=1; _xsrf=2|abc; b=3';
  const hub = pageWith({ url: at('jupyter', '/hub/home'), cookie, body: { name: 'ada' } });
  await readUser(hub.page, 'jupyter');
  expect(hub.asked).toEqual([{ url: '/hub/api/user', headers: { 'X-XSRFToken': '2|abc' } }]);

  const grafana = pageWith({ url: at('grafana'), body: { login: 'ada' } });
  await readUser(grafana.page, 'grafana');
  expect(grafana.asked).toEqual([{ url: '/api/user', headers: {} }]);
});

test('temporal: its login page after a refusal still names the user', async () => {
  const { page } = pageWith({ url: at('temporal', '/login?error=x'), storage: { AuthUser } });
  expect(await readUser(page, 'temporal')).toEqual({ user: 'ada' });
});

const failedLookups: Record<string, [status: number, shown: Partial<Shown>, error: string]> = {
  chat: [500, { body: { email: 'lovelace@scout.example' } }, 'the user of an email (500)'],
  minio: [404, { body: {}, cookies }, 'Failed to look up user id-1 (404)'],
};
for (const [app, [status, shown, error]] of Object.entries(failedLookups)) {
  test(`${app}: a failed Keycloak lookup is an error, not nobody`, async () => {
    keycloakStatus = status;
    const { page } = pageWith({ url: at(app), ...shown });
    await expect(readUser(page, app)).rejects.toThrow(error);
  });
}

test('grafana and superset: a login page is never asked', async () => {
  for (const app of ['grafana', 'superset']) {
    const { page, asked } = pageWith({ url: at(app, '/login/'), status: 401 });
    expect(await readUser(page, app)).toEqual({ nobody: 'on the login page' });
    expect(asked).toEqual([]);
  }
});

const XNAT_PAGE = at('xnat', '/app/template/Index.vm');
const XNAT_LOGIN = '<!DOCTYPE html><title>XNAT Login</title>';
const signInAgain = { status: 440, body: { detail: 'Please sign in again.' } };
// What the frame shows, on the app's own host unless a url is given, and the reason.
const nobody: Record<string, [app: string, shown: Partial<Shown>, reason: string]> = {
  'no frame of the app': ['grafana', { url: at('chat') }, 'no frame'],
  'a refusal': ['chat', { status: 401 }, 'HTTP 401 from /api/v1/auths/'],
  'a cut-off evaluation': ['chat', { cutOff: true }, 'cut off: Execution context was destroyed'],
  'chat names no user': ['chat', { body: {} }, NO_NAME],
  'chat names an email of no Keycloak user': ['chat', { body: { email: 'eve@x.test' } }, NO_NAME],
  'superset names no user': ['superset', { body: {} }, NO_NAME],
  'temporal has no token': ['temporal', {}, 'no AuthUser in the browser storage'],
  'temporal has an empty token': ['temporal', { storage: { AuthUser: '{}' } }, NO_NAME],
  'XNAT sends a visitor its login page': ['xnat', { url: XNAT_PAGE, text: XNAT_LOGIN }, NO_NAME],
  'data-explorer without a login': ['data-explorer', signInAgain, 'HTTP 440 from /api/me'],
  'a minio token alone': ['minio', { status: 401, cookies }, 'HTTP 401 from /api/v1/session'],
  'minio without a token': ['minio', { body: {} }, NO_NAME],
};
for (const [id, [app, shown, reason]] of Object.entries(nobody)) {
  test(`nobody: ${id}`, async () => {
    const { page } = pageWith({ url: at(app), ...shown });
    expect(await readUser(page, app)).toEqual({ nobody: reason });
  });
}

test('xnat: the login is plain text', async () => {
  const { page, asked } = pageWith({ url: XNAT_PAGE, text: 'ada\n' });
  expect(await readUser(page, 'xnat')).toEqual({ user: 'ada' });
  expect(asked.map((request) => request.url)).toEqual(['/xapi/users/username']);
});

test('an app without an entry is an error, not nobody', async () => {
  const { page } = pageWith({ url: at('unknown') });
  await expect(readUser(page, 'unknown')).rejects.toThrow('no app-user entry for unknown');
});

test('appFrame: only the frame on the app host counts', () => {
  const { page } = pageWith({ url: at('chat', '/c/1') });
  expect(appFrame(page, 'chat')?.url()).toBe(at('chat', '/c/1'));
  expect(appFrame(page, 'grafana')).toBeUndefined();
});

test('minio: the username is that of the Keycloak user in the refresh token', async () => {
  const { page } = pageWith({ url: at('minio', '/overview'), body: {}, cookies });
  expect(await readUser(page, 'minio')).toEqual({ user: 'ada' });
});

test('minio: its login page needs a click on the SSO button', async () => {
  const { page, clicks } = pageWith({ url: at('minio', '/login') });
  expect(await readUser(page, 'minio')).toEqual({ nobody: 'on the login page' });
  expect(clicks).toEqual(['/SSO/']);
});
