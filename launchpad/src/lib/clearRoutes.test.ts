import assert from 'node:assert/strict';
import { mkdtempSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { afterEach, beforeEach, describe, it, mock } from 'node:test';
import { NextRequest } from 'next/server';
import { encode, type JWT } from 'next-auth/jwt';
import * as clearRoute from '../app/.scout/clear-login/route';
import { GET, POST } from '../app/api/clear-state/route';
import { GET as session } from '../app/api/session/route';
import { POST as signout } from '../app/api/signout/route';
import {
  catalogHosts,
  fromLaunchpad,
  launchpadOrigin,
  markerCookie,
  requestHost,
} from './clearMarker';
import { markerAfterClear, type ClearState } from './clearState';

const { GET: storagePage, POST: clearLogin } = clearRoute;

const SECRET = 'made-up';
const HOME = 'https://scout.test';
const HEADER = 'X-Auth-Request-Preferred-Username';
const catalog = mkdtempSync(path.join(tmpdir(), 'catalog-'));
writeFileSync(
  path.join(catalog, 'core.yaml'),
  `apiVersion: launchpad.scout.xnat.org/v1alpha1
kind: Catalog
groups:
  - {id: core, title: Apps, description: Apps, icon: cube, weight: 10, layout: cards, footerLink: {text: All, link: {subdomain: extra}}}
chips:
  - {id: monitor, title: Monitor, description: d, icon: cube, link: {subdomain: grafana}, group: core, weight: 10, audience: admin}
  - {id: kc, title: Keycloak, description: d, icon: cube, link: {subdomain: keycloak}, group: core, weight: 20}
  - {id: page, title: Users, description: d, icon: cube, link: {path: /admin/users}, group: core, weight: 30}
  - {id: out, title: Docs, description: d, icon: cube, link: {url: 'https://example.org'}, group: core, weight: 40}
  - {id: gone, title: Gone, description: d, icon: cube, link: {subdomain: gone}, group: core, weight: 50, enabled: false}
  - {id: again, title: Same host, description: d, icon: cube, link: {subdomain: grafana, path: /x}, group: core, weight: 60}
  - {id: tool, title: Tool, description: d, icon: cube, link: {url: 'https://tool.scout.test/x'}, group: core, weight: 70}
`,
);

const saved = { ...process.env };
// Every warning of the file: the missing edge user is warned of once for each process.
const logged: string[] = [];
let warnings: string[];
let errors: string[];
beforeEach(() => {
  Object.assign(process.env, {
    NEXTAUTH_URL: HOME,
    NEXTAUTH_SECRET: SECRET,
    KEYCLOAK_ISSUER: 'https://keycloak.scout.test/realms/scout',
    OAUTH2_PROXY_SIGN_OUT_URL: 'https://auth.scout.test/oauth2/sign_out',
    LAUNCHPAD_CATALOG_DIRS: catalog,
    LAUNCHPAD_CLEAR_APP_LOGINS: 'true',
    LAUNCHPAD_EDGE_USER_HEADER: HEADER,
    LAUNCHPAD_JUPYTER_HUBS: '[]',
  });
  warnings = [];
  errors = [];
  mock.method(console, 'warn', (line: string) => {
    warnings.push(line);
    logged.push(line);
  });
  mock.method(console, 'error', (line: string) => errors.push(line));
});
afterEach(() => {
  mock.restoreAll();
  process.env = { ...saved };
});

const token = (username: string, sub = `sub-${username}`) =>
  encode({ token: { username, sub }, secret: SECRET });

async function request(
  url: string,
  options: {
    user?: string;
    edge?: string;
    marker?: string;
    body?: unknown;
    headers?: Record<string, string>;
  } = {},
) {
  const { user, edge, marker, body, headers = {} } = options;
  const cookies = [
    user && `__Secure-next-auth.session-token=${await token(user)}`,
    marker && `__Host-scout-cleared=${marker}`,
  ].filter(Boolean);
  return new NextRequest(url, {
    method: body === undefined ? 'GET' : 'POST',
    headers: {
      origin: HOME,
      cookie: cookies.join('; '),
      ...(edge ? { [HEADER]: edge } : {}),
      ...headers,
    },
    ...(body === undefined ? {} : { body: typeof body === 'string' ? body : JSON.stringify(body) }),
  });
}

const markerOf = (response: Response) =>
  response.headers
    .getSetCookie()
    .find((cookie) => cookie.startsWith('__Host-scout-cleared='))
    ?.match(/^[^=]+=([^;]*)/)?.[1];

const read = async (options: Parameters<typeof request>[1]) => {
  const response = await GET(await request(`${HOME}/api/clear-state`, options));
  return {
    response,
    body: response.status === 200 ? ((await response.json()) as ClearState) : null,
  };
};
const send = async (body: object | string, options: Parameters<typeof request>[1] = {}) =>
  POST(await request(`${HOME}/api/clear-state`, { ...options, body }));
const poll = async (options: Parameters<typeof request>[1]) =>
  session(await request(HOME, options));
const setUrl = (url?: string) => {
  if (url === undefined) delete process.env.NEXTAUTH_URL;
  else process.env.NEXTAUTH_URL = url;
};
const grafana = 'grafana.scout.test';
const extra = 'extra.scout.test';
const tool = 'tool.scout.test';
const full = { full: true, cleared: [grafana, tool, extra] };
const alice = { user: 'alice', edge: 'alice' };

describe('/api/clear-state', () => {
  it('names every service host of the catalog, whoever asks', async () => {
    const { body } = await read({ user: 'Bob', edge: 'bob' });
    assert.strictEqual(body?.state, 'clear');
    assert.strictEqual(body?.full, true);
    assert.deepStrictEqual(body?.targets, [grafana, tool, extra]);
    assert.ok(!JSON.stringify(body).includes('Monitor'));
  });

  it('names a listed host that has no tile', async () => {
    process.env.LAUNCHPAD_CLEAR_HOSTS = '["report-viewer.scout.test"]';
    const { body } = await read(alice);
    assert.deepStrictEqual(body?.targets, [grafana, tool, extra, 'report-viewer.scout.test']);
    assert.strictEqual((await send(full, alice)).status, 409, 'a report without it');
  });

  it('follows two users of one browser, with the notebook hosts of both', async () => {
    process.env.LAUNCHPAD_JUPYTER_HUBS = '[{"host":"nb.scout.test","userHosts":true}]';
    const notebook = (user: string) => `${user}.nb.scout.test`;
    const first = (await read({ user: 'Alice', edge: 'alice' })).body!;
    assert.deepStrictEqual(first.targets.slice(3), ['nb.scout.test', notebook('alice')]);
    const marker = markerOf(await send({ full: true, cleared: first.targets }, alice));
    const own = await read({ user: 'Alice', edge: 'alice', marker });
    assert.strictEqual(own.body?.state, 'done');
    assert.deepStrictEqual(own.body?.clean, first.targets);
    assert.strictEqual(markerOf(own.response), undefined, 'a read writes no marker');

    const bob = (await read({ user: 'bob', edge: 'bob', marker })).body!;
    assert.strictEqual(bob.full, true);
    assert.deepStrictEqual(bob.clean, []);
    assert.deepStrictEqual(bob.targets.slice(4), [notebook('alice'), notebook('bob')]);
  });

  it('writes no marker for an incomplete full report', async () => {
    const response = await send({ ...full, cleared: [grafana, tool] }, alice);
    assert.strictEqual(response.status, 409);
    assert.strictEqual(markerOf(response), undefined);
  });

  it('clears only the host of a new hub or tile for the same user', async () => {
    const marker = markerOf(await send(full, alice));
    process.env.LAUNCHPAD_JUPYTER_HUBS = '[{"host":"nb.scout.test","userHosts":true}]';
    const hub = 'nb.scout.test';
    const { body } = await read({ ...alice, marker });
    assert.deepStrictEqual([body?.state, body?.full, body?.targets], ['clear', false, [hub]]);
    const next = markerOf(await send({ full: false, cleared: [hub] }, { ...alice, marker }));
    assert.strictEqual((await read({ ...alice, marker: next })).body?.state, 'done');
  });

  it('answers 503 and writes nothing when the edge names no user', async () => {
    const unnamed = { user: 'alice', marker: markerOf(await send(full, alice)) };
    const cases = {
      'no header': unnamed,
      'an empty header': { ...unnamed, headers: { [HEADER]: '' } },
    };
    for (const [header, options] of Object.entries(cases)) {
      const answers = {
        'a read': (await read(options)).response,
        'a report': await send(full, options),
        'a later report': await send({ ...full, full: false }, options),
      };
      for (const [kind, answer] of Object.entries(answers)) {
        const name = `${header}, ${kind}`;
        assert.strictEqual(answer.status, 503, name);
        assert.strictEqual(markerOf(answer), undefined, name);
        assert.strictEqual(await answer.text(), '', name);
      }
    }
    await poll(unnamed);
    const edge = logged.filter((line) => line.includes('the edge names no user'));
    assert.deepStrictEqual(edge, ['clearing app logins: the edge names no user']);
  });

  it('opens nothing while no edge header is configured', async () => {
    delete process.env.LAUNCHPAD_EDGE_USER_HEADER;
    assert.strictEqual((await read({ user: 'alice', edge: 'alice' })).response.status, 503);
  });

  it('writes a marker that only this launchpad reads, for 400 days', async () => {
    const response = await send(full, alice);
    const cookie = response.headers.getSetCookie()[0];
    assert.match(
      cookie,
      /^__Host-scout-cleared=[^;]+; Path=\/; HttpOnly; Secure; SameSite=Lax; Max-Age=34560000$/,
    );
    assert.ok(!cookie.includes('alice'));
  });

  it('counts a marker from before the configured time as missing, and every marker while the setting is no time', async () => {
    const options = { ...alice, marker: markerOf(await send(full, alice)) };
    process.env.LAUNCHPAD_CLEAR_MARKERS_SINCE = new Date(Date.now() - 60_000).toISOString();
    assert.strictEqual((await read(options)).body?.state, 'done');
    for (const since of [new Date(Date.now() + 60_000).toISOString(), 'not a time']) {
      process.env.LAUNCHPAD_CLEAR_MARKERS_SINCE = since;
      const { body } = await read(options);
      assert.deepStrictEqual([body?.state, body?.full], ['clear', true], since);
    }
  });

  it('takes its own host from its settings, not from the request', async () => {
    const headers = { host: 'evil.test', 'x-forwarded-host': 'evil.test' };
    const marker = markerOf(await send(full, { ...alice, headers }));
    const { body } = await read({ ...alice, marker, headers });
    assert.strictEqual(body?.state, 'done');
  });

  it('refuses a marker that does not fit a cookie', async () => {
    const hosts = Array.from({ length: 200 }, (_, i) => `another-host-${i}.scout.test`);
    process.env.LAUNCHPAD_JUPYTER_HUBS = JSON.stringify(
      hosts.map((host) => ({ host, userHosts: false })),
    );
    const response = await send({ ...full, cleared: [...full.cleared, ...hosts] }, alice);
    assert.strictEqual(response.status, 507);
    assert.strictEqual(markerOf(response), undefined);
    assert.deepStrictEqual(errors, ['clear marker too large: no app opens']);
  });

  it('answers 440 without a session, and refuses a report for another user', async () => {
    assert.strictEqual((await read({ edge: 'bob' })).response.status, 440);
    assert.strictEqual((await read({ user: 'alice', edge: 'bob' })).response.status, 409);
    const marker = markerOf(await send(full, alice));
    const refused: [string, object, Parameters<typeof request>[1], number][] = [
      ['no session', full, { edge: 'bob' }, 440],
      ['another user at the edge', full, { user: 'alice', edge: 'bob', marker }, 409],
      [
        'one host, for the marker of another user',
        { ...full, full: false },
        { user: 'bob', edge: 'bob', marker },
        409,
      ],
      ['one host, without a marker', { ...full, full: false }, alice, 409],
    ];
    for (const [name, body, options, status] of refused) {
      const response = await send(body, options);
      assert.strictEqual(response.status, status, name);
      assert.strictEqual(markerOf(response), undefined, name);
    }
  });

  it('treats an unreadable marker as missing', async () => {
    const other = await encode({ token: { v: 2 }, secret: SECRET, salt: 'scout-cleared' });
    const foreign = await encode({ token: { v: 1, user: 'alice' }, secret: SECRET });
    const markers = { junk: 'junk', 'another version': other, 'a session token': foreign };
    for (const [name, marker] of Object.entries(markers)) {
      const { body } = await read({ ...alice, marker });
      assert.deepStrictEqual([body?.state, body?.full], ['clear', true], name);
    }
  });

  it('accepts reports only from the launchpad, and only for hosts it may clear', async () => {
    assert.strictEqual((await send(full, { headers: { origin: 'https://x.test' } })).status, 403);
    for (const body of [{}, { ...full, cleared: 'x' }, { ...full, full: 1 }, '{'])
      assert.strictEqual((await send(body, { edge: 'bob' })).status, 400, JSON.stringify(body));
    const sneaky = [null, 'keycloak.scout.test', 'bad\nhost', 1];
    const bob = { user: 'bob', edge: 'bob' };
    const marker = markerOf(await send({ ...full, cleared: [...sneaky, ...full.cleared] }, bob));
    const { body } = await read({ ...bob, marker });
    assert.strictEqual(body?.state, 'done');
    assert.deepStrictEqual(body?.clean, [grafana, tool, extra]);
  });

  it('compares the subject behind an AWS load balancer', async () => {
    for (const name of ['x-amzn-oidc-identity', 'X-Amzn-Oidc-Identity']) {
      process.env.LAUNCHPAD_EDGE_USER_HEADER = name;
      const status = async (subject: string) =>
        (await read({ user: 'alice', headers: { [name]: subject } })).response.status;
      assert.strictEqual(await status('sub-alice'), 200, name);
      assert.strictEqual(await status('Sub-alice'), 409, name);
    }
  });

  it('says so and takes no report while the setting is off', async () => {
    process.env.LAUNCHPAD_CLEAR_APP_LOGINS = 'false';
    const { response, body } = await read({ user: 'alice', edge: 'bob' });
    assert.strictEqual(body?.state, 'off');
    assert.strictEqual(markerOf(response), undefined);
    assert.strictEqual((await send(full)).status, 404);
  });
});

describe('/.scout/clear-login', () => {
  const call = async (host: string, headers: Record<string, string> = {}) =>
    clearLogin(
      await request('http://launchpad:3000/.scout/clear-login', {
        body: {},
        headers: { host, cookie: 'grafana_session=secret', ...headers },
      }),
    );

  it("removes the host's cookies and its storage", async () => {
    const response = await call('grafana.scout.test');
    assert.deepStrictEqual(await response.json(), { cleared: true });
    assert.strictEqual(response.headers.get('access-control-allow-origin'), HOME);
    assert.strictEqual(response.headers.get('access-control-allow-credentials'), 'true');
    assert.strictEqual(response.headers.get('clear-site-data'), '"cache", "storage"');
    const cookies = response.headers.getSetCookie();
    assert.ok(cookies.some((cookie) => cookie.startsWith('grafana_session=;')));
    assert.ok(!cookies.join().includes('secret'));
    const odd = await call('grafana.scout.test', { cookie: 'auth[token]=secret' });
    assert.ok(odd.headers.getSetCookie().includes('auth[token]=; Path=/; Max-Age=0; Secure'));
  });

  const page = async (host: string, query = '') =>
    storagePage(
      await request(`http://launchpad:3000/.scout/clear-login${query}`, { headers: { host } }),
    );

  it('serves the storage page and its script on an app host only', async () => {
    const html = await page('temporal.scout.test');
    assert.ok((await html.text()).startsWith('<!doctype html>'));
    const policy = html.headers.get('content-security-policy');
    assert.ok(policy?.endsWith(`frame-ancestors ${HOME}`));
    const script = await page('temporal.scout.test', '?script=1');
    assert.match(script.headers.get('content-type')!, /^text\/javascript/);
    assert.strictEqual((await script.text()).split(HOME).length, 2);
    for (const query of ['', '?script=1'])
      for (const host of ['keycloak.scout.test', 'scout.test', 'x.test'])
        assert.strictEqual((await page(host, query)).status, 404, host + query);
  });

  it('names only the requested host, whatever a proxy header says', async () => {
    const forwarded = { 'x-forwarded-host': 'keycloak.scout.test' };
    const response = await call('GRAFANA.scout.test:443', forwarded);
    assert.strictEqual(response.status, 200);
    const cookies = response.headers.getSetCookie().join();
    assert.ok(cookies.includes('Domain=grafana.scout.test;') && !cookies.includes('keycloak'));
    const launchpad = await call('scout.test', { 'x-forwarded-host': 'grafana.scout.test' });
    assert.strictEqual(launchpad.status, 404);
  });

  it('removes many cookies within the header limit of the server', async () => {
    const cookie = Array.from({ length: 60 }, (_, i) => `app_cookie_${i}=secret`).join('; ');
    const cookies = (await call('grafana.scout.test', { cookie })).headers.getSetCookie();
    assert.strictEqual(cookies.length, 2 * 60 + 4);
    assert.ok(cookies.join('').length + 14 * cookies.length < 16_384);
  });

  it('removes a cookie that the setting names on a path of its own', async () => {
    process.env.LAUNCHPAD_APP_COOKIES =
      '[{"host":"chat.scout.test","name":"refresh_token","path":"/api/v1/auths"}]';
    const cookies = (await call('chat.scout.test')).headers.getSetCookie();
    assert.ok(cookies.includes('refresh_token=; Path=/api/v1/auths; Max-Age=0; Secure'));
  });

  it('answers while the setting is off, so that the edge can be checked first', async () => {
    process.env.LAUNCHPAD_CLEAR_APP_LOGINS = 'false';
    assert.deepStrictEqual(await (await call('grafana.scout.test')).json(), { cleared: true });
  });

  it('answers 404 on a launchpad without a URL', async () => {
    for (const url of [undefined, 'scout']) {
      setUrl(url);
      const name = `URL ${url}`;
      assert.strictEqual((await call('grafana.scout.test')).status, 404, name);
      for (const query of ['', '?script=1'])
        assert.strictEqual((await page('grafana.scout.test', query)).status, 404, name + query);
      assert.strictEqual((await read({ user: 'alice', edge: 'alice' })).response.status, 404, name);
      assert.strictEqual((await send(full, { edge: 'alice' })).status, 404, name);
    }
  });

  it('exports no handler for a preflight or another method', () => {
    assert.deepStrictEqual(Object.keys(clearRoute).sort(), ['GET', 'POST', 'dynamic']);
  });

  it('refuses another origin and a host that is not an app', async () => {
    for (const origin of [
      '',
      'null',
      'https://grafana.scout.test',
      'http://scout.test',
      'https://scout.test:8443',
    ]) {
      const foreign = await call('grafana.scout.test', { origin });
      assert.strictEqual(foreign.status, 403, origin);
      assert.deepStrictEqual(foreign.headers.getSetCookie(), [], origin);
      assert.strictEqual(foreign.headers.get('access-control-allow-origin'), null, origin);
    }
    for (const host of ['keycloak.scout.test', 'auth.scout.test', 'scout.test', 'x.test'])
      assert.strictEqual((await call(host)).status, 404, host);
  });
});

describe('sessions', () => {
  it('reports another user at the edge only while the setting is on', async () => {
    const mismatch = { user: 'alice', edge: 'bob' };
    assert.strictEqual((await poll(mismatch)).status, 409);
    process.env.LAUNCHPAD_CLEAR_APP_LOGINS = 'false';
    assert.strictEqual((await poll(mismatch)).status, 440);
  });

  it("follows Keycloak's session for one user", async () => {
    const jwt = { username: 'alice', sub: 'a', refreshToken: 'made-up' };
    const cookie = `__Secure-next-auth.session-token=${await encode({ token: jwt, secret: SECRET })}`;
    const cases: [string, () => Response, number][] = [
      ['an active session', () => Response.json({ active: true }), 204],
      ['an ended session', () => Response.json({ active: false }), 440],
      ['an error from Keycloak', () => new Response(null, { status: 500 }), 503],
    ];
    for (const [name, answer, status] of cases) {
      mock.method(globalThis, 'fetch', async () => answer());
      const req = await request(HOME, { edge: 'alice', headers: { cookie } });
      assert.strictEqual((await session(req)).status, status, name);
    }
  });

  it('signs nobody out when the edge names no user', async () => {
    for (let i = 0; i < 2; i++) assert.strictEqual((await poll({ user: 'alice' })).status, 440);
    assert.ok(warnings.length <= 1, 'one warning for each process at most');
  });

  it('removes the marker only while the setting is off', async () => {
    const marked = { edge: 'alice', marker: 'x' };
    assert.strictEqual(markerOf(await poll(marked)), undefined);
    process.env.LAUNCHPAD_CLEAR_APP_LOGINS = 'false';
    const response = await poll(marked);
    assert.strictEqual(response.status, 440);
    assert.strictEqual(markerOf(response), '');
    assert.match(response.headers.getSetCookie()[0], /; Max-Age=0$/);
    assert.strictEqual(markerOf(await poll({ edge: 'alice' })), undefined);
  });

  it('knows a user whose name is not ASCII, as Node reads the header of the edge', async () => {
    const edge = Buffer.from('jörg').toString('latin1');
    const statusFor = async (user: string) => (await poll({ user, edge })).status;
    // 440: the same user, whose made-up session has no Keycloak token. 409: another user.
    assert.strictEqual(await statusFor('jörg'), 440);
    assert.strictEqual(await statusFor('jorg'), 409);
  });
});

describe('/api/signout', () => {
  const jwt = { username: 'alice', sub: 'a', refreshToken: 'made-up' };
  const keycloak = (answer: () => Promise<Response>) => mock.method(globalThis, 'fetch', answer);
  const call = async (token: JWT | null, headers: Record<string, string> = {}) => {
    const cookie = token
      ? `__Secure-next-auth.session-token=${await encode({ token, secret: SECRET })}`
      : '';
    const req = await request(`${HOME}/api/signout`, { body: {}, headers: { cookie, ...headers } });
    return signout(req);
  };
  const ended = async (response: Response, redirectUrl: string | null, ended = true) => {
    assert.strictEqual(response.status, 200);
    assert.deepStrictEqual(await response.json(), { redirectUrl, ended });
    const cookies = response.headers.getSetCookie();
    assert.strictEqual(cookies.filter((cookie) => cookie.startsWith('AWSELBAuth')).length, 4);
  };

  const signOutPage = 'https://keycloak.scout.test/logout';
  const edges: [string, string, string, string | null][] = [
    ['the load balancer let another user in', 'x-amzn-oidc-identity', 'sub-b', null],
    ['the load balancer let the same user in', 'x-amzn-oidc-identity', 'a', signOutPage],
    ['oauth2-proxy let another user in', HEADER, 'bob', signOutPage],
  ];
  for (const [name, header, value, address] of edges) {
    it(`goes ${address ? "to the edge's sign-out" : 'back to Scout'} when ${name}`, async () => {
      keycloak(async () => new Response(null, { status: 204 }));
      process.env.LAUNCHPAD_EDGE_USER_HEADER = header;
      process.env.OAUTH2_PROXY_SIGN_OUT_URL = signOutPage;
      await ended(await call(jwt, { [header]: value }), address);
    });
  }

  // The load balancer refuses every later request, next-auth's sign-out too.
  it("removes every part of the launchpad's session in its own answer", async () => {
    keycloak(async () => new Response(null, { status: 204 }));
    const names = ['__Secure-next-auth.session-token.0', '__Secure-next-auth.session-token.1'];
    const cookie = [...names, '__Host-scout-cleared', 'theme']
      .map((name) => `${name}=x`)
      .join('; ');
    const removed = (await call(null, { cookie })).headers.getSetCookie().slice(4);
    assert.deepStrictEqual(
      removed,
      names.map((name) => `${name}=; Path=/; Max-Age=0; Secure`),
    );
  });

  it("ends Keycloak's session with the refresh token of the session", async () => {
    const fetched = keycloak(async () => new Response(null, { status: 204 }));
    await ended(await call(jwt), process.env.OAUTH2_PROXY_SIGN_OUT_URL!);
    const [url, init] = fetched.mock.calls[0].arguments as unknown as [string, RequestInit];
    assert.strictEqual(url, `${process.env.KEYCLOAK_ISSUER}/protocol/openid-connect/logout`);
    assert.strictEqual((init.body as URLSearchParams).get('refresh_token'), 'made-up');
    assert.ok(init.signal instanceof AbortSignal);
    assert.deepStrictEqual(warnings, []);
  });

  const silent: [string, () => Promise<Response>, string[]][] = [
    [
      'does not answer',
      () => Promise.reject(new TypeError('fetch failed')),
      ['Keycloak did not end the session: no answer'],
    ],
    [
      'has an error',
      async () => new Response(null, { status: 502 }),
      ['Keycloak did not end the session: 502'],
    ],
    [
      'refuses the client',
      async () => new Response(null, { status: 401 }),
      ['Keycloak did not end the session: 401'],
    ],
  ];
  for (const [name, answer, warned] of silent) {
    it(`still answers when Keycloak ${name}`, async () => {
      keycloak(answer);
      await ended(await call(jwt), process.env.OAUTH2_PROXY_SIGN_OUT_URL!, false);
      assert.deepStrictEqual(warnings, warned);
    });
  }

  it("ends nothing without the launchpad's Origin", async () => {
    const fetched = keycloak(async () => new Response(null, { status: 204 }));
    for (const origin of ['', 'null', 'https://grafana.scout.test']) {
      const response = await call(jwt, { origin });
      assert.strictEqual(response.status, 403, origin);
      assert.strictEqual(await response.text(), '', origin);
      assert.deepStrictEqual(response.headers.getSetCookie(), [], origin);
    }
    assert.strictEqual(fetched.mock.callCount(), 0);
  });

  it("removes the load balancer's cookies without a session, and with the setting off", async () => {
    const fetched = keycloak(async () => new Response(null, { status: 204 }));
    await ended(await call(null), process.env.OAUTH2_PROXY_SIGN_OUT_URL!, false);
    await ended(
      await call({ username: 'alice', sub: 'a' }),
      process.env.OAUTH2_PROXY_SIGN_OUT_URL!,
      false,
    );
    process.env.LAUNCHPAD_CLEAR_APP_LOGINS = 'false';
    delete process.env.OAUTH2_PROXY_SIGN_OUT_URL;
    await ended(await call(null), null, false);
    assert.strictEqual(fetched.mock.callCount(), 0);
  });
});

describe('clearMarker', () => {
  it('has no origin without a launchpad URL', async () => {
    const own = await request(HOME, {});
    assert.ok(fromLaunchpad(own));
    for (const url of [undefined, 'scout']) {
      setUrl(url);
      assert.strictEqual(launchpadOrigin(), null, `URL ${url}`);
      assert.ok(!fromLaunchpad(own), `URL ${url}`);
    }
    assert.ok(!fromLaunchpad(new NextRequest(HOME)));
  });

  it('reads the host from the Host header only', () => {
    const host = (headers: Record<string, string>) =>
      requestHost(new NextRequest(HOME, { headers }));
    assert.strictEqual(host({ host: 'A.scout.test:8443' }), 'a.scout.test');
    assert.strictEqual(host({ 'x-forwarded-host': 'a.scout.test' }), '');
  });

  it('leaves out the sign-in hosts of the catalog', () => {
    const chip = (subdomain: string) => ({ enabled: true, link: { subdomain } });
    const model = { chips: [chip('keycloak'), chip('grafana')], groups: [{}] };
    assert.deepStrictEqual(catalogHosts(model as never, new URL(HOME), ['keycloak.scout.test']), [
      'grafana.scout.test',
    ]);
  });

  it('fits the largest marker into a cookie', async () => {
    const context = { launchpadHost: 'scout.test', appHosts: [], hubs: [], now: Date.now() };
    const clean = Array.from({ length: 20 }, (_, i) => `${i}`.padStart(118, 'x'));
    const old = { v: 1 as const, user: 'a', clearedAt: 0, clean };
    const marker = markerAfterClear(old, 'a', 'a', { full: false, cleared: [] }, context);
    assert.ok(typeof marker === 'object' && JSON.stringify(marker).length > 2400);
    assert.ok((await markerCookie(marker)).length < 4096);
  });
});
