import { inNextRequestScope, sessionCookieFor } from './routeTesting';
import assert from 'node:assert/strict';
import { before, describe, it } from 'node:test';
import { decode } from 'next-auth/jwt';
import { NextRequest } from 'next/server';

const ORIGIN = 'https://launchpad.test';
const SECRET = 'route-test-secret-route-test-secret';
const SESSION_TOKEN = '__Secure-next-auth.session-token';
const USER = { name: 'Ada Lovelace', email: 'ada@example.test', username: 'ada', isAdmin: false };
const COOKIE_ATTRIBUTES = ['HttpOnly', 'Path=/', 'SameSite=Lax', 'Secure'];

type RouteHandler = (
  req: NextRequest,
  context: { params: Promise<{ nextauth: string[] }> },
) => Promise<Response>;

let GET: RouteHandler;

before(async () => {
  Object.assign(process.env, {
    NEXTAUTH_URL: ORIGIN,
    NEXTAUTH_SECRET: SECRET,
    KEYCLOAK_CLIENT_ID: 'launchpad',
    KEYCLOAK_CLIENT_SECRET: 'unused',
    KEYCLOAK_ISSUER: 'https://keycloak.invalid/realms/scout',
  });
  ({ GET } = await import('@/app/api/auth/[...nextauth]/route'));
});

function setCookie(res: Response, name: string) {
  const headers = res.headers.getSetCookie().filter((h) => h.startsWith(`${name}=`));
  assert.equal(headers.length, 1, `one Set-Cookie for ${name}`);
  const [pair, ...attributes] = headers[0].split('; ');
  return { value: pair.slice(name.length + 1), attributes: new Set(attributes) };
}

async function call(path: string, cookie: string) {
  const req = new NextRequest(`${ORIGIN}/api/auth/${path}`, { headers: { cookie } });
  const context = { params: Promise.resolve({ nextauth: path.split('/') }) };
  return inNextRequestScope(req, () => GET(req, context));
}

describe('auth route', () => {
  it('answers GET /api/auth/session with the session body and the CSRF and callback-url cookies', async () => {
    const res = await call('session', await sessionCookieFor(SESSION_TOKEN, USER));

    assert.equal(res.status, 200);
    const body = await res.json();
    assert.deepStrictEqual(body.user, { ...USER, roles: [] });

    for (const name of ['__Host-next-auth.csrf-token', '__Secure-next-auth.callback-url']) {
      assert.deepStrictEqual(setCookie(res, name).attributes, new Set(COOKIE_ATTRIBUTES), name);
    }

    const session = setCookie(res, SESSION_TOKEN);
    for (const attribute of COOKIE_ATTRIBUTES) {
      assert.ok(session.attributes.has(attribute), attribute);
    }
    assert.partialDeepStrictEqual(await decode({ token: session.value, secret: SECRET }), USER);
  });
});
