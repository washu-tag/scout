import assert from 'node:assert/strict';
import { afterEach, beforeEach, describe, it, mock } from 'node:test';
import type { NextAuthOptions } from 'next-auth';
import type { NextRequest } from 'next/server';
import { browserSessionCookies, sessionTokenName, withBrowserSessionCookie } from './sessionCookie';

const NAME = '__Secure-next-auth.session-token';
const NOW = Date.parse('2026-12-18T12:00:00Z');
const IN_8H = new Date(NOW + 8 * 3600_000).toUTCString();
const PAST = new Date(NOW - 1000).toUTCString();
const TAIL = 'Path=/; HttpOnly; Secure; SameSite=Lax';
const DELETION = `=; Max-Age=0; ${TAIL}`;

beforeEach(() => mock.timers.enable({ apis: ['Date'], now: NOW }));
afterEach(() => mock.timers.reset());

function responseWith(cookies: string[], init: ResponseInit = {}, body: string | null = null) {
  const headers = new Headers(init.headers);
  for (const cookie of cookies) headers.append('Set-Cookie', cookie);
  return new Response(body, { ...init, headers });
}

describe('sessionTokenName', () => {
  const cases: { id: string; options: Partial<NextAuthOptions>; url?: string; want: string }[] = [
    {
      id: 'explicit name',
      options: { cookies: { sessionToken: { name: '__Host-x', options: {} } } },
      url: 'https://scout.test',
      want: '__Host-x',
    },
    {
      id: 'useSecureCookies true',
      options: { useSecureCookies: true },
      url: 'http://localhost:3000',
      want: NAME,
    },
    {
      id: 'useSecureCookies false',
      options: { useSecureCookies: false },
      url: 'https://scout.test',
      want: 'next-auth.session-token',
    },
    { id: 'https url', options: {}, url: 'https://scout.test/api/auth', want: NAME },
    { id: 'http url', options: {}, url: 'http://localhost:3000', want: 'next-auth.session-token' },
    { id: 'unset url', options: {}, url: undefined, want: 'next-auth.session-token' },
    { id: 'url without a scheme', options: {}, url: 'scout.example.org', want: NAME },
  ];

  it("follows next-auth's cookie-name rule", () => {
    for (const c of cases) {
      assert.equal(sessionTokenName(c.options as NextAuthOptions, c.url), c.want, c.id);
    }
  });
});

describe('browserSessionCookies', () => {
  const cases: { id: string; input: string[]; want: string[] }[] = [
    {
      id: 'drops Expires and Max-Age from the session cookie',
      input: [
        `${NAME}=abc; Path=/; Expires=${IN_8H}; HttpOnly; Secure; SameSite=Lax`,
        `${NAME}=def; Max-Age=28800; ${TAIL}`,
      ],
      want: [`${NAME}=abc; ${TAIL}`, `${NAME}=def; ${TAIL}`],
    },
    {
      id: 'drops Expires from every chunk of a two-chunk token',
      input: [
        `${NAME}.0=abc; Path=/; Expires=${IN_8H}; HttpOnly; Secure; SameSite=Lax`,
        `${NAME}.1=def; Path=/; Expires=${IN_8H}; HttpOnly; Secure; SameSite=Lax`,
      ],
      want: [`${NAME}.0=abc; ${TAIL}`, `${NAME}.1=def; ${TAIL}`],
    },
    {
      id: 'keeps a deletion cookie with Max-Age=0',
      input: [`${NAME}${DELETION}`, `${NAME}.0${DELETION}`, `${NAME}.1${DELETION}`],
      want: [`${NAME}${DELETION}`, `${NAME}.0${DELETION}`, `${NAME}.1${DELETION}`],
    },
    {
      id: 'keeps a deletion cookie with Max-Age=0 and an Expires in the past',
      input: [`${NAME}=; Max-Age=0; Expires=Thu, 01 Jan 1970 00:00:00 GMT; ${TAIL}`],
      want: [`${NAME}=; Max-Age=0; Expires=Thu, 01 Jan 1970 00:00:00 GMT; ${TAIL}`],
    },
    {
      id: 'keeps a deletion cookie with an Expires in the past',
      input: [`${NAME}=; Path=/; Expires=${PAST}; HttpOnly; Secure; SameSite=Lax`],
      want: [`${NAME}=; Path=/; Expires=${PAST}; HttpOnly; Secure; SameSite=Lax`],
    },
    {
      id: 'keeps a session cookie whose Expires it cannot read',
      input: [`${NAME}=abc; Path=/; Expires=garbage; HttpOnly; Secure; SameSite=Lax`],
      want: [`${NAME}=abc; Path=/; Expires=garbage; HttpOnly; Secure; SameSite=Lax`],
    },
    {
      id: 'keeps a session cookie whose Max-Age it cannot read',
      input: [`${NAME}=abc; Max-Age=soon; ${TAIL}`],
      want: [`${NAME}=abc; Max-Age=soon; ${TAIL}`],
    },
    {
      id: 'keeps the CSRF, callback-url, PKCE and state cookies',
      input: [
        `__Host-next-auth.csrf-token=t%7Ch; ${TAIL}`,
        `__Secure-next-auth.callback-url=https%3A%2F%2Fscout.test; ${TAIL}`,
        `__Secure-next-auth.pkce.code_verifier=v; Max-Age=900; Path=/; Expires=${IN_8H}; HttpOnly; Secure; SameSite=Lax`,
        `__Secure-next-auth.state=s; Max-Age=900; Path=/; Expires=${IN_8H}; HttpOnly; Secure; SameSite=Lax`,
      ],
      want: [
        `__Host-next-auth.csrf-token=t%7Ch; ${TAIL}`,
        `__Secure-next-auth.callback-url=https%3A%2F%2Fscout.test; ${TAIL}`,
        `__Secure-next-auth.pkce.code_verifier=v; Max-Age=900; Path=/; Expires=${IN_8H}; HttpOnly; Secure; SameSite=Lax`,
        `__Secure-next-auth.state=s; Max-Age=900; Path=/; Expires=${IN_8H}; HttpOnly; Secure; SameSite=Lax`,
      ],
    },
    {
      id: 'keeps a cookie whose name only starts with the session name',
      input: [
        `${NAME}-x=abc; Path=/; Expires=${IN_8H}; HttpOnly; Secure; SameSite=Lax`,
        `${NAME}.x=abc; Path=/; Expires=${IN_8H}; HttpOnly; Secure; SameSite=Lax`,
      ],
      want: [
        `${NAME}-x=abc; Path=/; Expires=${IN_8H}; HttpOnly; Secure; SameSite=Lax`,
        `${NAME}.x=abc; Path=/; Expires=${IN_8H}; HttpOnly; Secure; SameSite=Lax`,
      ],
    },
  ];

  for (const c of cases) {
    it(c.id, () => {
      const res = browserSessionCookies(responseWith(c.input), NAME);
      assert.deepStrictEqual(res.headers.getSetCookie(), c.want);
    });
  }

  it('writes no log line and keeps the cookie value byte for byte', () => {
    const logs = (['log', 'info', 'warn', 'error', 'debug'] as const).map((m) =>
      mock.method(console, m, () => {}),
    );
    const value = 'a=b,c%2Cd==';

    const res = browserSessionCookies(
      responseWith([`${NAME}=${value}; Path=/; Expires=${IN_8H}; HttpOnly; Secure; SameSite=Lax`]),
      NAME,
    );

    assert.deepStrictEqual(res.headers.getSetCookie(), [`${NAME}=${value}; ${TAIL}`]);
    for (const log of logs) assert.equal(log.mock.callCount(), 0);
    for (const log of logs) log.mock.restore();
  });

  it('keeps status, body, order and the other headers', async () => {
    const input = responseWith(
      [
        `__Host-next-auth.csrf-token=t; ${TAIL}`,
        `${NAME}=abc; Path=/; Expires=${IN_8H}; HttpOnly; Secure; SameSite=Lax`,
        `__Secure-next-auth.callback-url=u; ${TAIL}`,
      ],
      { status: 302, headers: { Location: 'https://scout.test/', 'Content-Type': 'text/plain' } },
      'moved',
    );

    const res = browserSessionCookies(input, NAME);

    assert.equal(res.status, 302);
    assert.equal(await res.text(), 'moved');
    assert.deepStrictEqual(
      [...res.headers],
      [
        ['content-type', 'text/plain'],
        ['location', 'https://scout.test/'],
        ['set-cookie', `__Host-next-auth.csrf-token=t; ${TAIL}`],
        ['set-cookie', `${NAME}=abc; ${TAIL}`],
        ['set-cookie', `__Secure-next-auth.callback-url=u; ${TAIL}`],
      ],
    );
  });

  it('passes a response without Set-Cookie unchanged', () => {
    const input = responseWith([], { headers: { 'Content-Type': 'application/json' } }, '{}');

    const res = browserSessionCookies(input, NAME);

    assert.equal(res, input);
    assert.deepStrictEqual([...res.headers], [['content-type', 'application/json']]);
  });
});

describe('withBrowserSessionCookie', () => {
  it('passes the request and the route context to the handler and sends no request of its own', async () => {
    const fetch = mock.method(globalThis, 'fetch');
    const req = new Request('https://scout.test/api/auth/session') as unknown as NextRequest;
    const context = { params: Promise.resolve({ nextauth: ['session'] }) };
    const calls: unknown[][] = [];
    const handler = withBrowserSessionCookie(
      async (...args: [NextRequest, typeof context]) => {
        calls.push(args);
        return responseWith([
          `${NAME}=abc; Path=/; Expires=${IN_8H}; HttpOnly; Secure; SameSite=Lax`,
        ]);
      },
      { useSecureCookies: true } as NextAuthOptions,
    );

    const res = await handler(req, context);

    assert.equal(calls.length, 1);
    assert.equal(calls[0][0], req);
    assert.equal(calls[0][1], context);
    assert.deepStrictEqual(res.headers.getSetCookie(), [`${NAME}=abc; ${TAIL}`]);
    assert.equal(fetch.mock.callCount(), 0);
    fetch.mock.restore();
  });
});
