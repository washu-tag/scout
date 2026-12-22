import { inNextRequestScope, sessionCookieFor } from './routeTesting';
import assert from 'node:assert/strict';
import { afterEach, before, describe, it } from 'node:test';
import { NextRequest } from 'next/server';

const ORIGIN = 'https://launchpad.test';
const SIGN_OUT_URL =
  'https://auth.launchpad.test/oauth2/sign_out?rd=https%3A%2F%2Flaunchpad.test%2F';
const SESSION_TOKEN = '__Secure-next-auth.session-token';
const realFetch = globalThis.fetch;

let POST: (req: NextRequest) => Promise<Response>;

before(async () => {
  Object.assign(process.env, {
    NEXTAUTH_URL: ORIGIN,
    NEXTAUTH_SECRET: 'route-test-secret-route-test-secret',
    KEYCLOAK_CLIENT_ID: 'launchpad',
    KEYCLOAK_CLIENT_SECRET: 'unused',
    KEYCLOAK_ISSUER: 'https://keycloak.invalid/realms/scout',
    OAUTH2_PROXY_SIGN_OUT_URL: SIGN_OUT_URL,
  });
  POST = (await import('@/app/api/signout/route')).POST as (req: NextRequest) => Promise<Response>;
});

afterEach(() => {
  globalThis.fetch = realFetch;
});

function signOutRequest(headers: Record<string, string>) {
  return new NextRequest(`${ORIGIN}/api/signout`, { method: 'POST', headers });
}

// Keycloak's refresh-token logout answers 204 when it ended the session.
function keycloakAnswers(status: number) {
  const bodies: string[] = [];
  globalThis.fetch = (async (_url: string, init: RequestInit) => {
    bodies.push(String(init.body));
    return new Response(null, { status });
  }) as typeof fetch;
  return bodies;
}

function deleted(res: Response): string[] {
  return res.headers
    .getSetCookie()
    .filter((header) => /;\s*Max-Age=0/i.test(header))
    .map((header) => header.slice(0, header.indexOf('=')));
}

describe('sign-out route', () => {
  it('answers the sign-out request of a tab loaded before the upgrade (POST, no body, no Content-Type) with redirectUrl', async () => {
    const req = new NextRequest(`${ORIGIN}/api/signout`, {
      method: 'POST',
      headers: { 'sec-fetch-site': 'same-origin' },
    });
    const res = await inNextRequestScope(req, () => POST(req));
    assert.equal(res.status, 200);
    assert.equal((await res.json()).redirectUrl, SIGN_OUT_URL);
  });

  it('ends the Keycloak login with the session refresh token', async (t) => {
    const rows = [
      { id: 'Keycloak 204', status: 204, keycloak: 'ended' },
      { id: 'Keycloak 400', status: 400, keycloak: 'not-ended' },
    ];
    for (const row of rows) {
      await t.test(row.id, async () => {
        const bodies = keycloakAnswers(row.status);
        const session = await sessionCookieFor(SESSION_TOKEN, { refreshToken: 'refresh-7' });
        const req = signOutRequest({ 'sec-fetch-site': 'same-origin', cookie: session });
        const res = await inNextRequestScope(req, () => POST(req));
        assert.equal(res.status, 200);
        assert.deepEqual(await res.json(), { redirectUrl: SIGN_OUT_URL, keycloak: row.keycloak });
        assert.equal(bodies.length, 1);
        assert.match(bodies[0], /refresh_token=refresh-7/);
      });
    }
    await t.test('no session cookie: no-login and no Keycloak call', async () => {
      const bodies = keycloakAnswers(204);
      const req = signOutRequest({ 'sec-fetch-site': 'same-origin' });
      const res = await inNextRequestScope(req, () => POST(req));
      assert.deepEqual(await res.json(), { redirectUrl: SIGN_OUT_URL, keycloak: 'no-login' });
      assert.equal(bodies.length, 0);
    });
  });

  it('deletes the login cookies', async () => {
    keycloakAnswers(500);
    const req = signOutRequest({
      'sec-fetch-site': 'same-origin',
      cookie: `${SESSION_TOKEN}.0=a; ${SESSION_TOKEN}.1=b; ${SESSION_TOKEN}.2=c; other=keep`,
    });
    const res = await inNextRequestScope(req, () => POST(req));
    assert.equal(res.headers.get('cache-control'), 'no-store');
    const names = deleted(res);
    for (const name of [
      'next-auth.session-token',
      '__Secure-next-auth.session-token',
      `${SESSION_TOKEN}.0`,
      `${SESSION_TOKEN}.1`,
      `${SESSION_TOKEN}.2`,
      'next-auth.csrf-token',
      '__Host-next-auth.csrf-token',
      'next-auth.callback-url',
      '__Secure-next-auth.callback-url',
      'AWSELBAuthSessionCookie-0',
      'AWSELBAuthSessionCookie-1',
      'AWSELBAuthSessionCookie-2',
      'AWSELBAuthSessionCookie-3',
    ]) {
      assert.ok(names.includes(name), `deletes ${name}`);
    }
    assert.ok(!names.includes('other'));
    for (const header of res.headers.getSetCookie()) {
      assert.match(header, /Path=\//);
      assert.match(header, /Secure/);
      assert.doesNotMatch(header, /Domain=/i);
    }
  });

  it('refuses cross-site requests', async (t) => {
    const rows: { id: string; headers: Record<string, string>; status: number }[] = [
      { id: 'same-origin', headers: { 'sec-fetch-site': 'same-origin' }, status: 200 },
      { id: 'same-site', headers: { 'sec-fetch-site': 'same-site' }, status: 403 },
      { id: 'cross-site', headers: { 'sec-fetch-site': 'cross-site' }, status: 403 },
      { id: 'none', headers: { 'sec-fetch-site': 'none' }, status: 403 },
      { id: 'absent, launchpad Origin', headers: { origin: ORIGIN }, status: 200 },
      { id: 'absent, other Origin', headers: { origin: 'https://other.test' }, status: 403 },
      { id: 'absent, no Origin', headers: {}, status: 403 },
    ];
    for (const row of rows) {
      await t.test(row.id, async () => {
        const bodies = keycloakAnswers(204);
        const session = await sessionCookieFor(SESSION_TOKEN, { refreshToken: 'refresh-7' });
        const req = signOutRequest({ ...row.headers, cookie: session });
        const res = await inNextRequestScope(req, () => POST(req));
        assert.equal(res.status, row.status);
        if (row.status === 403) {
          assert.equal(bodies.length, 0);
          assert.deepEqual(res.headers.getSetCookie(), []);
        } else {
          // An accepted request ends the Keycloak login and answers its result.
          assert.equal(bodies.length, 1);
          assert.equal((await res.json()).keycloak, 'ended');
        }
      });
    }
  });

  it('logs the Keycloak result and status, never the token', async () => {
    keycloakAnswers(204);
    const lines: string[] = [];
    const realLog = console.log;
    console.log = (...args: unknown[]) => lines.push(args.join(' '));
    try {
      const session = await sessionCookieFor(SESSION_TOKEN, { refreshToken: 'refresh-secret' });
      const req = signOutRequest({ 'sec-fetch-site': 'same-origin', cookie: session });
      await inNextRequestScope(req, () => POST(req));
    } finally {
      console.log = realLog;
    }
    assert.deepEqual(lines, ['signout keycloak=ended status=204']);
  });
});
