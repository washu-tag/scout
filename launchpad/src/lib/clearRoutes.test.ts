import assert from 'node:assert/strict';
import { mkdtempSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { afterEach, beforeEach, describe, it, mock } from 'node:test';
import { NextRequest } from 'next/server';
import { encode } from 'next-auth/jwt';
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

const read = async (options: Parameters<typeof request>[1], signin = 0) => {
  const response = await GET(await request(`${HOME}/api/clear-state?signin=${signin}`, options));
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
const grafana = { host: 'grafana.scout.test', storage: true };
const extra = { host: 'extra.scout.test', storage: true };
const tool = { host: 'tool.scout.test', storage: true };
const full = { signin: true, full: true, cleared: [grafana, tool, extra], failed: [] };

describe('/api/clear-state', () => {
  it('names every service host of the catalog, whoever asks', async () => {
    const { body } = await read({ user: 'Bob', edge: 'bob' });
    assert.strictEqual(body?.state, 'needed');
    assert.deepStrictEqual(body?.targets, [grafana, tool, extra]);
    assert.ok(!JSON.stringify(body).includes('Monitor'));
  });

  it('follows two users of one browser', async () => {
    const alice = markerOf(await send(full, { edge: 'Alice' }));
    const signIn = await read({ user: 'carol', edge: 'alice', marker: alice }, 1);
    assert.strictEqual(signIn.body?.state, 'done');
    assert.strictEqual(markerOf(signIn.response), undefined, 'no name of an earlier session');
    const own = await read({ user: 'Alice', edge: 'alice', marker: alice });
    assert.strictEqual(own.body?.state, 'done');
    assert.deepStrictEqual(own.body?.clean, [grafana.host, tool.host, extra.host]);
    const named = markerOf(own.response);
    assert.ok(named, 'the marker learns the username');

    const again = await read({ user: 'alice', edge: 'alice', marker: named });
    assert.strictEqual(markerOf(again.response), undefined);

    const bob = await read({ edge: 'bob', marker: named }, 1);
    assert.strictEqual(bob.body?.state, 'needed');
    assert.ok(bob.body?.targets.every((target) => target.storage));
  });

  it('answers 503 and writes nothing when the edge names no user', async () => {
    const alice = markerOf(await send(full, { edge: 'alice' }));
    const unnamed = { user: 'alice', marker: alice };
    const cases = {
      'no header': unnamed,
      'an empty header': { ...unnamed, headers: { [HEADER]: '' } },
    };
    for (const [header, options] of Object.entries(cases)) {
      const answers = {
        'a read': (await read(options)).response,
        'a read at sign-in': (await read(options, 1)).response,
        'a report at sign-in': await send(full, options),
        'a later report': await send({ ...full, signin: false }, options),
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
    const response = await send(full, { edge: 'alice' });
    const cookie = response.headers.getSetCookie()[0];
    assert.match(
      cookie,
      /^__Host-scout-cleared=[^;]+; Path=\/; HttpOnly; Secure; SameSite=Lax; Max-Age=34560000$/,
    );
    assert.ok(!cookie.includes('alice'));
  });

  it('counts a marker from before the configured time as missing', async () => {
    const alice = markerOf(await send(full, { edge: 'alice' }));
    const options = { user: 'alice', edge: 'alice', marker: alice };
    process.env.LAUNCHPAD_CLEAR_MARKERS_SINCE = new Date(Date.now() - 60_000).toISOString();
    assert.strictEqual((await read(options)).body?.state, 'done');
    process.env.LAUNCHPAD_CLEAR_MARKERS_SINCE = new Date(Date.now() + 60_000).toISOString();
    const { body } = await read(options);
    assert.strictEqual(body?.state, 'needed');
    assert.ok(body?.targets.every((target) => target.storage));
  });

  it('also clears the hosts of the setting', async () => {
    process.env.LAUNCHPAD_CLEAR_HOSTS = '["reports.scout.test"]';
    const marker = markerOf(await send(full, { edge: 'alice' }));
    const { body } = await read({ user: 'alice', edge: 'alice', marker });
    assert.strictEqual(body?.state, 'partial');
    assert.deepStrictEqual(body?.targets, [{ host: 'reports.scout.test', storage: true }]);
  });

  it('names a host once, also when two tiles and the setting name it', async () => {
    process.env.LAUNCHPAD_CLEAR_HOSTS = '["grafana.scout.test"]';
    const marker = markerOf(await send({ ...full, cleared: [tool, extra] }, { edge: 'alice' }));
    const { body } = await read({ user: 'alice', edge: 'alice', marker });
    assert.deepStrictEqual(body?.targets, [grafana]);
  });

  it('takes its own host from its settings, not from the request', async () => {
    const headers = { host: 'evil.test', 'x-forwarded-host': 'evil.test' };
    const marker = markerOf(await send(full, { edge: 'alice', headers }));
    const { body } = await read({ user: 'alice', edge: 'alice', marker, headers });
    assert.strictEqual(body?.state, 'done');
  });

  it('refuses a marker that does not fit a cookie', async () => {
    const hosts = Array.from({ length: 200 }, (_, i) => `another-host-${i}.scout.test`);
    process.env.LAUNCHPAD_CLEAR_HOSTS = JSON.stringify(hosts);
    const cleared = hosts.map((host) => ({ host, storage: true }));
    const response = await send({ ...full, cleared }, { edge: 'alice' });
    assert.strictEqual(response.status, 507);
    assert.strictEqual(markerOf(response), undefined);
    assert.deepStrictEqual(errors, ['clear marker too large: no app opens']);
  });

  it('logs at most 20 hosts of a report', async () => {
    const failed = Array.from({ length: 22 }, (_, i) => ({ host: `h${i}.scout.test` }));
    await send({ ...full, cleared: [], failed }, { edge: 'alice' });
    assert.strictEqual(warnings.length, 1);
    assert.match(
      warnings[0],
      /^app logins not cleared: h0\.scout\.test, .*h19\.scout\.test and 2 more$/,
    );
  });

  it('answers 440 without a session and 409 for two different users', async () => {
    assert.strictEqual((await read({ edge: 'bob' })).response.status, 440);
    assert.strictEqual((await read({ user: 'alice', edge: 'bob' })).response.status, 409);
    const late = { ...full, signin: false };
    assert.strictEqual((await send(late, { edge: 'bob' })).status, 440);
    assert.strictEqual((await send(late, { user: 'alice', edge: 'bob' })).status, 409);
    const partial = { ...late, full: false };
    assert.strictEqual((await send(partial, { user: 'alice', edge: 'alice' })).status, 409);
  });

  it('treats an unreadable marker as missing', async () => {
    const other = await encode({ token: { v: 2 }, secret: SECRET, salt: 'scout-cleared' });
    const foreign = await encode({ token: { v: 1, user: 'alice' }, secret: SECRET });
    const markers = { junk: 'junk', 'another version': other, 'a session token': foreign };
    for (const [name, marker] of Object.entries(markers)) {
      const { body } = await read({ user: 'alice', edge: 'alice', marker });
      assert.strictEqual(body?.state, 'needed', name);
    }
  });

  it('accepts reports only from the launchpad, and only for hosts it may clear', async () => {
    assert.strictEqual((await send(full, { headers: { origin: 'https://x.test' } })).status, 403);
    for (const body of [{}, { ...full, cleared: 'x' }, { ...full, full: 1 }, '{'])
      assert.strictEqual((await send(body, { edge: 'bob' })).status, 400, JSON.stringify(body));
    const sneaky = {
      ...full,
      cleared: [null, grafana, { host: 'keycloak.scout.test', storage: true }],
      failed: [
        { host: 'bad\nhost', storage: true },
        { host: 'extra.scout.test', user: 'carol', storage: true },
      ],
    };
    const marker = markerOf(await send(sneaky, { edge: 'bob' }));
    assert.deepStrictEqual(warnings, ['app logins not cleared: extra.scout.test']);
    const { body } = await read({ user: 'bob', edge: 'bob', marker });
    assert.strictEqual(body?.state, 'partial');
    assert.deepStrictEqual(body?.clean, [grafana.host]);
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
  const call = async (host: string, query = '', headers: Record<string, string> = {}) =>
    clearLogin(
      await request(`http://launchpad:3000/.scout/clear-login${query}`, {
        body: {},
        headers: { host, cookie: 'grafana_session=secret', ...headers },
      }),
    );

  it("removes the host's cookies, and its storage when asked", async () => {
    const response = await call('grafana.scout.test');
    assert.deepStrictEqual(await response.json(), { cleared: true });
    assert.strictEqual(response.headers.get('access-control-allow-origin'), HOME);
    assert.strictEqual(response.headers.get('access-control-allow-credentials'), 'true');
    assert.strictEqual(response.headers.get('vary'), 'Origin');
    assert.strictEqual(response.headers.get('cache-control'), 'no-store');
    assert.strictEqual(response.headers.get('clear-site-data'), null);
    const cookies = response.headers.getSetCookie();
    assert.ok(cookies.some((cookie) => cookie.startsWith('grafana_session=;')));
    assert.ok(!cookies.join().includes('secret'));
    const storage = await call('grafana.scout.test', '?storage=1');
    assert.strictEqual(storage.headers.get('clear-site-data'), '"cache", "storage"');
    const odd = await call('grafana.scout.test', '', { cookie: 'auth[token]=secret' });
    assert.ok(
      odd.headers.getSetCookie().includes('auth[token]=; Path=/; Max-Age=0; Secure; HttpOnly'),
    );
  });

  const page = async (host: string, query = '') =>
    storagePage(
      await request(`http://launchpad:3000/.scout/clear-login${query}`, { headers: { host } }),
    );

  it('serves the storage page, its script and a probe on an app host only', async () => {
    const html = await page('temporal.scout.test');
    assert.ok((await html.text()).startsWith('<!doctype html>'));
    const policy = html.headers.get('content-security-policy');
    assert.ok(policy?.endsWith(`frame-ancestors ${HOME}`));
    const script = await page('temporal.scout.test', '?script=1');
    assert.match(script.headers.get('content-type')!, /^text\/javascript/);
    assert.strictEqual((await script.text()).split(HOME).length, 2);
    const probe = await page('temporal.scout.test', '?probe=1');
    assert.deepStrictEqual(await probe.json(), { clearRoute: true });
    assert.strictEqual(probe.headers.get('cache-control'), 'no-store');
    for (const name of ['clear-site-data', 'access-control-allow-origin'])
      assert.strictEqual(probe.headers.get(name), null, name);
    assert.deepStrictEqual(probe.headers.getSetCookie(), []);
    for (const query of ['', '?script=1', '?probe=1'])
      for (const host of ['keycloak.scout.test', 'scout.test', 'x.test'])
        assert.strictEqual((await page(host, query)).status, 404, host + query);
  });

  it('names only the requested host, whatever a proxy header says', async () => {
    const forwarded = { 'x-forwarded-host': 'keycloak.scout.test' };
    const response = await call('GRAFANA.scout.test:443', '', forwarded);
    assert.strictEqual(response.status, 200);
    const cookies = response.headers.getSetCookie().join();
    assert.ok(cookies.includes('Domain=grafana.scout.test;') && !cookies.includes('keycloak'));
    const launchpad = await call('scout.test', '', { 'x-forwarded-host': 'grafana.scout.test' });
    assert.strictEqual(launchpad.status, 404);
  });

  it('removes many cookies within the header limit of the server', async () => {
    const cookie = Array.from({ length: 60 }, (_, i) => `app_cookie_${i}=secret`).join('; ');
    const cookies = (await call('grafana.scout.test', '', { cookie })).headers.getSetCookie();
    assert.strictEqual(cookies.length, 2 * 60 + 4);
    assert.ok(cookies.join('').length + 14 * cookies.length < 16_384);
  });

  it("removes a notebook login only on that user's own host", async () => {
    process.env.LAUNCHPAD_JUPYTER_HUBS =
      '[{"host":"nb.scout.test","basePath":"/","userHosts":true}]';
    const cookies = async (host: string) =>
      (await call(host, '?user=alice')).headers.getSetCookie().join();
    assert.ok((await cookies('alice.nb.scout.test')).includes('jupyterhub-user-alice='));
    assert.ok(!(await cookies('bob.nb.scout.test')).includes('jupyterhub-user-'));
  });

  it('removes a cookie that the setting names on a path of its own', async () => {
    process.env.LAUNCHPAD_APP_COOKIES =
      '[{"host":"chat.scout.test","name":"refresh_token","path":"/api/v1/auths"}]';
    const cookies = (await call('chat.scout.test')).headers.getSetCookie();
    assert.ok(cookies.includes('refresh_token=; Path=/api/v1/auths; Max-Age=0; Secure; HttpOnly'));
  });

  it('counts a login as cleared only when its cookie no longer arrives', async () => {
    process.env.LAUNCHPAD_APP_COOKIES =
      '[{"host":"superset.scout.test","name":"session","path":"/"}]';
    const cases: [string, string, boolean][] = [
      ['superset.scout.test', 'a=1; session=x', false],
      ['superset.scout.test', '_oauth2_proxy=x; session_id=y', true],
      ['superset.scout.test', '', true],
      ['grafana.scout.test', 'session=x', true],
    ];
    for (const [host, cookie, cleared] of cases) {
      const response = await call(host, '', { cookie });
      const name = `${host} with "${cookie}"`;
      assert.deepStrictEqual(await response.json(), { cleared }, name);
      const expired = response.headers.getSetCookie().join().includes('session=; Path=/;');
      assert.ok(expired || !cookie.includes('session='), name);
    }
  });

  it('answers while the setting is off, so that the edge can be checked first', async () => {
    process.env.LAUNCHPAD_CLEAR_APP_LOGINS = 'false';
    const probe = await page('grafana.scout.test', '?probe=1');
    assert.deepStrictEqual(await probe.json(), { clearRoute: true });
    assert.deepStrictEqual(await (await call('grafana.scout.test')).json(), { cleared: true });
  });

  it('answers 404 on a launchpad without a URL', async () => {
    for (const url of [undefined, 'scout']) {
      setUrl(url);
      const name = `URL ${url}`;
      assert.strictEqual((await call('grafana.scout.test')).status, 404, name);
      for (const query of ['', '?script=1', '?probe=1'])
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
      const foreign = await call('grafana.scout.test', '', { origin });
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

  it("removes the load balancer's cookies at Sign out for the launchpad's own page", async () => {
    const cookies = async (headers?: Record<string, string>) => {
      const response = await signout(await request(`${HOME}/api/signout`, { body: {}, headers }));
      assert.strictEqual(
        (await response.json()).redirectUrl,
        process.env.OAUTH2_PROXY_SIGN_OUT_URL,
      );
      return response.headers.getSetCookie().length;
    };
    assert.strictEqual(await cookies(), 4);
    for (const origin of ['', 'null', 'https://grafana.scout.test'])
      assert.strictEqual(await cookies({ origin }), 0, origin);
    process.env.LAUNCHPAD_CLEAR_APP_LOGINS = 'false';
    assert.strictEqual(await cookies(), 0);
  });

  it('knows a user whose name is not ASCII, as Node reads the header of the edge', async () => {
    const edge = Buffer.from('jörg').toString('latin1');
    const statusFor = async (user: string) => (await poll({ user, edge })).status;
    // 440: the same user, whose made-up session has no Keycloak token. 409: another user.
    assert.strictEqual(await statusFor('jörg'), 440);
    assert.strictEqual(await statusFor('jorg'), 409);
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
    const context = { launchpadHost: 'scout.test', catalogHosts: [], hubs: [], now: Date.now() };
    const pending = Array.from({ length: 60 }, (_, i) => ({
      host: `${i}.nb.scout.test`,
      user: `user-${i}`,
      since: context.now,
    }));
    const report = { signin: true, full: true, cleared: [], failed: [] };
    const old = { v: 1 as const, user: 'a', clearedAt: 0, clean: [], pending };
    const marker = markerAfterClear(old, 'a', 'a', report, context);
    assert.ok(typeof marker === 'object' && JSON.stringify(marker).length > 2400);
    assert.ok((await markerCookie(marker)).length < 4096);
  });
});
