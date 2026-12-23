import { sessionCookieFor } from '../routeTesting';
import assert from 'node:assert/strict';
import { afterEach, before, beforeEach, describe, it, mock } from 'node:test';
import { NextRequest } from 'next/server';
import { getServer, stopServer } from './service';

const ORIGIN = 'https://launchpad.test';
const SECRET = 'code-server-test-secret-code-server';
const ISSUER = 'https://keycloak.invalid/realms/scout';
const SERVICE = 'http://jupyter-server-lifetime.test:8080';
const SESSION_TOKEN = '__Secure-next-auth.session-token';

type Upstream = (url: string, init?: RequestInit) => Response | Promise<Response>;

let cookie: string;
let calls: { url: string; init?: RequestInit }[];

function fakeFetch(service: Upstream, token: Response = Response.json({ access_token: 'at-1' })) {
  calls = [];
  mock.method(globalThis, 'fetch', async (input: string, init?: RequestInit) => {
    const url = String(input);
    calls.push({ url, init });
    if (url.startsWith(ISSUER)) return token.clone();
    return service(url, init);
  });
}

function request(path: string, { session = true, json = true, method = 'GET' } = {}) {
  const headers: Record<string, string> = {};
  if (session) headers.cookie = cookie;
  if (json) headers['content-type'] = 'application/json';
  return new NextRequest(`${ORIGIN}${path}`, { method, headers });
}

const running = {
  state: 'running',
  startedAt: '2026-12-21T10:00:00Z',
  stopAt: '2026-12-23T10:00:00Z',
  stopAfter: '48h',
  profile: 'CPU Only',
  size: '4 CPU, 16 GiB',
  researchProjects: 3,
  zone: 'research',
  interface: 'terminal',
};

before(async () => {
  Object.assign(process.env, {
    NEXTAUTH_URL: ORIGIN,
    NEXTAUTH_SECRET: SECRET,
    KEYCLOAK_CLIENT_ID: 'launchpad',
    KEYCLOAK_CLIENT_SECRET: 'unused',
    KEYCLOAK_ISSUER: ISSUER,
  });
  cookie = await sessionCookieFor(SESSION_TOKEN, { username: 'ada', refreshToken: 'rt-1' }, SECRET);
});

beforeEach(() => {
  process.env.LAUNCHPAD_JUPYTER_SERVER_LIFETIME_URL = `${SERVICE}/`;
  mock.method(console, 'warn', () => {});
});

afterEach(() => mock.restoreAll());

describe('GET /api/code-server', () => {
  it('asks the service with an access token minted from the session', async () => {
    fakeFetch(() => Response.json(running));

    const res = await getServer(request('/api/code-server'));

    assert.equal(res.status, 200);
    assert.deepStrictEqual(await res.json(), running);
    const grant = new URLSearchParams(String(calls[0].init?.body));
    assert.equal(grant.get('grant_type'), 'refresh_token');
    assert.equal(grant.get('refresh_token'), 'rt-1');
    assert.equal(calls[1].url, `${SERVICE}/api/server`);
    assert.equal(new Headers(calls[1].init?.headers).get('authorization'), 'Bearer at-1');
  });

  it('fills fields the service leaves out with null', async () => {
    fakeFetch(() => Response.json({ state: 'stopped' }));

    const body = await (await getServer(request('/api/code-server'))).json();

    assert.equal(body.state, 'stopped');
    assert.equal(body.stopAt, null);
    assert.equal(body.researchProjects, null);
  });

  it('is not found when no service is configured', async () => {
    delete process.env.LAUNCHPAD_JUPYTER_SERVER_LIFETIME_URL;
    fakeFetch(() => Response.json(running));

    assert.equal((await getServer(request('/api/code-server'))).status, 404);
    assert.equal(calls.length, 0);
  });

  it('ignores the mock outside development', async () => {
    process.env.LAUNCHPAD_JUPYTER_SERVER_LIFETIME_URL = 'mock';

    assert.equal((await getServer(request('/api/code-server'))).status, 404);
  });

  it('asks to sign in again without a session, and never calls the service', async () => {
    fakeFetch(() => Response.json(running));

    const res = await getServer(request('/api/code-server', { session: false }));

    assert.equal(res.status, 440);
    assert.equal(calls.length, 0);
  });

  it('asks to sign in again when the refresh token is no longer good', async () => {
    fakeFetch(() => Response.json(running), Response.json({}, { status: 400 }));

    const res = await getServer(request('/api/code-server'));

    assert.equal(res.status, 440);
    assert.equal(calls.length, 1);
  });

  for (const [name, upstream, status] of [
    ['a refused token', () => Response.json({}, { status: 401 }), 502],
    ['a server error', () => new Response('boom', { status: 500 }), 502],
    ['a body of the wrong shape', () => Response.json({ state: 'exploded' }), 502],
    ['a body that is not JSON', () => new Response('<html>'), 502],
    [
      'an unreachable service',
      () => {
        throw new TypeError('fetch failed');
      },
      503,
    ],
  ] as [string, Upstream, number][]) {
    it(`answers status unknown for ${name}`, async () => {
      fakeFetch(upstream);

      const res = await getServer(request('/api/code-server'));

      assert.equal(res.status, status);
      assert.equal((await res.json()).state, 'unknown');
    });
  }

  it('answers status unknown when Keycloak is unreachable', async () => {
    calls = [];
    mock.method(globalThis, 'fetch', async () => {
      throw new TypeError('fetch failed');
    });

    const res = await getServer(request('/api/code-server'));

    assert.equal(res.status, 503);
    assert.equal((await res.json()).state, 'unknown');
  });
});

describe('POST /api/code-server/stop', () => {
  const stop = (options = {}) =>
    stopServer(request('/api/code-server/stop', { method: 'POST', ...options }));

  it('stops the caller’s server with their token', async () => {
    fakeFetch(() => Response.json({ state: 'stopping' }, { status: 202 }));

    const res = await stop();

    assert.equal(res.status, 202);
    assert.deepStrictEqual(await res.json(), { state: 'stopping' });
    assert.equal(calls[1].url, `${SERVICE}/api/server/stop`);
    assert.equal(calls[1].init?.method, 'POST');
    assert.equal(new Headers(calls[1].init?.headers).get('authorization'), 'Bearer at-1');
  });

  it('takes a server that is not running as stopped', async () => {
    fakeFetch(() => Response.json({}, { status: 404 }));

    const res = await stop();

    assert.equal(res.status, 200);
    assert.deepStrictEqual(await res.json(), { state: 'stopped' });
  });

  it('refuses a request that is not JSON, so a form on another origin cannot post it', async () => {
    fakeFetch(() => Response.json({ state: 'stopping' }, { status: 202 }));

    assert.equal((await stop({ json: false })).status, 415);
    assert.equal(calls.length, 0);
  });

  it('asks to sign in again without a session', async () => {
    fakeFetch(() => Response.json({ state: 'stopping' }, { status: 202 }));

    assert.equal((await stop({ session: false })).status, 440);
    assert.equal(calls.length, 0);
  });

  it('reports a failure when the service errs', async () => {
    fakeFetch(() => new Response('boom', { status: 500 }));

    assert.equal((await stop()).status, 502);
  });
});
