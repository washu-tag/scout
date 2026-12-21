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
const DELETION_TAIL = 'Path=/; HttpOnly; Secure; SameSite=Lax';

type RouteHandler = (
  req: NextRequest,
  context: { params: Promise<{ nextauth: string[] }> },
) => Promise<Response>;

let GET: RouteHandler;
let POST: RouteHandler;
let maxAge: number;

before(async () => {
  Object.assign(process.env, {
    NEXTAUTH_URL: ORIGIN,
    NEXTAUTH_SECRET: SECRET,
    KEYCLOAK_CLIENT_ID: 'launchpad',
    KEYCLOAK_CLIENT_SECRET: 'unused',
    KEYCLOAK_ISSUER: 'https://keycloak.invalid/realms/scout',
  });
  ({ GET, POST } = await import('@/app/api/auth/[...nextauth]/route'));
  maxAge = (await import('@/lib/auth')).authOptions.session!.maxAge!;
});

function setCookie(res: Response, name: string) {
  const headers = res.headers.getSetCookie().filter((h) => h.startsWith(`${name}=`));
  assert.equal(headers.length, 1, `one Set-Cookie for ${name}`);
  const [pair, ...attributes] = headers[0].split('; ');
  return { value: pair.slice(name.length + 1), attributes: new Set(attributes) };
}

async function call(path: string, cookie: string, form?: Record<string, string>) {
  const req = new NextRequest(`${ORIGIN}/api/auth/${path}`, {
    method: form ? 'POST' : 'GET',
    headers: form ? { cookie, 'content-type': 'application/x-www-form-urlencoded' } : { cookie },
    body: form ? new URLSearchParams(form).toString() : undefined,
  });
  const context = { params: Promise.resolve({ nextauth: path.split('/') }) };
  return inNextRequestScope(req, () => (form ? POST : GET)(req, context));
}

async function signOut(sessionCookies: string, form: Record<string, string> = {}) {
  const csrf = await call('csrf', '');
  const { csrfToken } = await csrf.json();
  const csrfCookie = csrf.headers.getSetCookie()[0].split('; ')[0];
  return call('signout', `${csrfCookie}; ${sessionCookies}`, { csrfToken, json: 'true', ...form });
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

  it('writes the session cookie without Expires or Max-Age on GET /api/auth/session', async () => {
    const res = await call('session', await sessionCookieFor(SESSION_TOKEN, USER));

    const { attributes } = setCookie(res, SESSION_TOKEN);
    assert.deepStrictEqual(attributes, new Set(COOKIE_ATTRIBUTES));
  });

  it('keeps the session maxAge expiry inside the token', async () => {
    const res = await call('session', await sessionCookieFor(SESSION_TOKEN, USER));

    const token = await decode({ token: setCookie(res, SESSION_TOKEN).value, secret: SECRET });
    const want = Date.now() / 1000 + maxAge;
    assert.ok(Math.abs((token!.exp as number) - want) < 5, `exp ${token!.exp}, want ${want}`);
  });

  it('writes every chunk of a large token without Expires', async () => {
    const large = { ...USER, filler: 'x'.repeat(5000) };

    const res = await call('session', await sessionCookieFor(SESSION_TOKEN, large));

    for (const chunk of [`${SESSION_TOKEN}.0`, `${SESSION_TOKEN}.1`]) {
      assert.deepStrictEqual(setCookie(res, chunk).attributes, new Set(COOKIE_ATTRIBUTES), chunk);
    }
    assert.ok(
      res.headers.getSetCookie().includes(`${SESSION_TOKEN}=; Max-Age=0; ${DELETION_TAIL}`),
      'deletion cookie of the unchunked name',
    );
  });

  it('passes the deletion cookies of POST /api/auth/signout unchanged', async () => {
    const res = await signOut(await sessionCookieFor(SESSION_TOKEN, USER));

    const deletions = res.headers.getSetCookie().filter((h) => h.startsWith(SESSION_TOKEN));
    assert.deepStrictEqual(deletions, [`${SESSION_TOKEN}=; Max-Age=0; ${DELETION_TAIL}`]);
  });

  it('passes the deletion cookies of every chunk on POST /api/auth/signout unchanged', async () => {
    const value = (await sessionCookieFor(SESSION_TOKEN, USER)).slice(SESSION_TOKEN.length + 1);
    const half = Math.ceil(value.length / 2);
    const chunks = `${SESSION_TOKEN}.0=${value.slice(0, half)}; ${SESSION_TOKEN}.1=${value.slice(half)}`;

    const res = await signOut(chunks);

    const deletions = res.headers.getSetCookie().filter((h) => h.startsWith(SESSION_TOKEN));
    assert.deepStrictEqual(deletions, [
      `${SESSION_TOKEN}.0=; Max-Age=0; ${DELETION_TAIL}`,
      `${SESSION_TOKEN}.1=; Max-Age=0; ${DELETION_TAIL}`,
    ]);
  });

  it('sends a foreign callbackUrl of sign-out back to the launchpad origin', async () => {
    const res = await signOut(await sessionCookieFor(SESSION_TOKEN, USER), {
      callbackUrl: 'https://evil.example/',
    });

    const { url } = await res.json();
    assert.equal(new URL(url).origin, ORIGIN);
  });
});
