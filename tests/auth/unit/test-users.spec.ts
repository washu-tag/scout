import { test, expect } from '@playwright/test';
import { KeycloakAdmin } from '../helpers/keycloak-admin';
import { appLoginUsernames, cleanUpUsers } from '../helpers/two-users';
import globalSetup from '../setup/global-setup';
import globalTeardown from '../setup/global-teardown';

const HOST = 'scout.test';
const KEYCLOAK = `https://keycloak.${HOST}`;
const ADMINS = ['app-login-admin', 'app-login-next'];

interface FakeUser {
  credentials: string[];
  groups: string[];
}

/**
 * Keycloak's admin API as helpers/keycloak-admin.ts reads it: the token, a user or group
 * looked up by name as a list of `{ id }`, a user's credentials and groups as lists, 409 for
 * a user that exists, and the browser flow's executions. Ids are the names.
 */
function fakeKeycloak(users: Record<string, FakeUser>, refused: string[] = []) {
  const real = globalThis.fetch;
  const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });
  globalThis.fetch = (async (input: string, init: RequestInit = {}) => {
    const url = new URL(input);
    const method = init.method ?? 'GET';
    const [, user, part, id] =
      url.pathname.match(
        /^\/admin\/realms\/scout\/users(?:\/([^/]+)(?:\/([^/]+)(?:\/(.+))?)?)?$/,
      ) ?? [];
    if (url.pathname.endsWith('/token')) return json({ access_token: 'token' });
    if (url.pathname.endsWith('/executions')) {
      return json([{ id: 'idp', providerId: 'identity-provider-redirector', requirement: 'x' }]);
    }
    if (url.pathname.endsWith('/groups') && !user) {
      return json([{ id: url.searchParams.get('search'), name: url.searchParams.get('search') }]);
    }
    if (!user && method === 'POST') {
      const { username } = JSON.parse(String(init.body));
      if (users[username]) return json({}, 409);
      users[username] = { credentials: ['password'], groups: [] };
      return new Response(null, { status: 201, headers: { location: `${KEYCLOAK}/${username}` } });
    }
    if (!user) {
      const name = url.searchParams.get('username')!;
      return json(users[name] ? [{ id: name }] : []);
    }
    if (refused.includes(user)) return json({ error: 'unknown_error' }, 500);
    const found = users[user];
    if (part === 'reset-password') found.credentials = ['password'];
    else if (part === 'credentials' && method === 'DELETE') found.credentials = [];
    else if (part === 'credentials') return json(found.credentials.map((id) => ({ id })));
    else if (part === 'groups' && method === 'PUT') found.groups.push(id);
    else if (part === 'groups' && method === 'DELETE') {
      found.groups = found.groups.filter((group) => group !== id);
    } else if (part === 'groups') return json(found.groups.map((id) => ({ id, name: id })));
    return new Response(null, { status: 204 });
  }) as typeof fetch;
  return () => void (globalThis.fetch = real);
}

const leftEnabled = () =>
  Object.fromEntries(
    ADMINS.map((name) => [
      name,
      { credentials: ['password'], groups: ['scout-user', 'scout-admin'] },
    ]),
  );
const cleaned = { credentials: [], groups: [] };

test.beforeAll(() => {
  Object.assign(process.env, {
    SCOUT_HOSTNAME: HOST,
    KEYCLOAK_ADMIN_PASSWORD: 'unit',
    TEST_USER_PASSWORD: 'unit',
    UNAUTHORIZED_USER_USERNAME: 'unauthorized',
    AUTHORIZED_USER_USERNAME: 'authorized',
  });
});

test('the users of the two-user spec have fixed names', () => {
  expect(appLoginUsernames).toEqual([...ADMINS, 'app-login-member']);
});

test('the next run strips the administrators that a killed run left enabled', async () => {
  const users = leftEnabled();
  const restore = fakeKeycloak(users);
  await globalSetup().finally(restore);
  for (const name of ADMINS) expect(users[name]).toEqual(cleaned);
  expect(users.authorized).toEqual({ credentials: ['password'], groups: ['scout-user'] });
});

test('the end of a run strips the administrators whose spec did not clean up', async () => {
  const users = leftEnabled();
  const restore = fakeKeycloak(users);
  await globalTeardown().finally(restore);
  for (const name of ADMINS) expect(users[name]).toEqual(cleaned);
});

test('one user that cannot be cleaned does not keep the others enabled', async () => {
  const users = leftEnabled();
  const restore = fakeKeycloak(users, ['app-login-admin']);
  const result = cleanUpUsers(new KeycloakAdmin(), ADMINS).finally(restore);
  await expect(result).rejects.toThrow('Test users not cleaned up: app-login-admin');
  expect(users['app-login-next']).toEqual(cleaned);
});

test('cleaning every user reports nothing', async () => {
  const users = leftEnabled();
  const restore = fakeKeycloak(users);
  await cleanUpUsers(new KeycloakAdmin(), ADMINS).finally(restore);
  for (const name of ADMINS) expect(users[name]).toEqual(cleaned);
});
