import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import {
  appCookies,
  clearHosts,
  cookieNames,
  expiredCookies,
  isClearableHost,
  jupyterCookieName,
  jupyterHubs,
  jupyterUserLabel,
  type JupyterHub,
} from './clearLogin';

const HOME = 'scout.test';
const HUB: JupyterHub = { host: 'jupyter.scout.test', basePath: '/', userHosts: true };
const REFRESH = { host: 'chat.scout.test', name: 'refresh_token', path: '/api/v1/auths' };

// Output of JupyterHub 5.5.5's subdomain_hook_idna and quote() for the same names.
const JUPYTERHUB_NAMES: [string, string, string][] = [
  ['usera', 'usera', 'usera'],
  ['a.b', 'u-ab--2e7336d', 'a.b'],
  ['first_last', 'u-firstlas--4e57291', 'first_last'],
  ['x@y.org', 'u-xyorg--1056e7d', 'x%40y.org'],
  ['123', 'u-123--a665a45', '123'],
  ['a--b', 'u-ab--90827a2', 'a--b'],
  ['-a', 'u-a--c274891', '-a'],
  ['a-', 'u-a--9baf440', 'a-'],
  ['jörg', 'xn--jrg-sna', 'j%C3%B6rg'],
  ["o'neil", 'u-oneil--eb1aed4', 'o%27neil'],
  ['a b', 'u-ab--c8687a0', 'a%20b'],
  ['ab*c(1)!', 'u-abc1--8aa85a1', 'ab%2Ac%281%29%21'],
  ['a'.repeat(64), 'u-aaaaaaaa--ffe054f', 'a'.repeat(64)],
  ['ß', 'xn--zca', '%C3%9F'],
  ['a~b', 'u-ab--941528e', 'a~b'],
  ['日本', 'xn--wgv71a', '%E6%97%A5%E6%9C%AC'],
  ['1a', '1a', '1a'],
  ['jörg.m', 'u-jrgm--2f26ff2', 'j%C3%B6rg.m'],
  ['é.é', 'u-x--e223e00', '%C3%A9.%C3%A9'],
  // From _strict_dns_safe_encode of JupyterHub 6.2.0.
  ['jö--rg', 'u-jrg--36c24b5', 'j%C3%B6--rg'],
  ['jö-', 'u-j--5046fe5', 'j%C3%B6-'],
  ['-jö', 'u-j--4b06d2f', '-j%C3%B6'],
];

describe('JupyterHub names', () => {
  for (const [name, label, quoted] of JUPYTERHUB_NAMES) {
    it(`matches JupyterHub for ${name.slice(0, 12)}`, () => {
      assert.strictEqual(jupyterUserLabel(name), label);
      assert.strictEqual(jupyterCookieName(name), `jupyterhub-user-${quoted}`);
    });
  }

  it('lower-cases the username as JupyterHub does', () => {
    assert.strictEqual(jupyterUserLabel('UserA'), 'usera');
    assert.strictEqual(jupyterCookieName('UserA'), 'jupyterhub-user-usera');
  });
});

describe('cookieNames', () => {
  it('lists each valid name once', () => {
    assert.deepStrictEqual(cookieNames('a=1; b=2; a=3; =x; bad name=1; c'), ['a', 'b', 'c']);
    assert.deepStrictEqual(cookieNames(null), []);
    assert.deepStrictEqual(cookieNames(''), []);
    assert.deepStrictEqual(cookieNames('a\r\nSet-Cookie: b=1; ü=1; ok=1'), ['ok']);
    const odd = ['auth[token]', 'sid:prod', 'a/b@c', '{"x"}', '(y)', '<z>', '?', '\\'];
    assert.deepStrictEqual(cookieNames(odd.map((name) => `${name}=1`).join('; ')), odd);
    assert.deepStrictEqual(cookieNames('a,b=1; c\td=1; e\x7f=1; \x00=1'), []);
  });
});

describe('isClearableHost', () => {
  it('accepts only subdomains of the launchpad that are not sign-in hosts', () => {
    const unframed = ['keycloak.scout.test'];
    assert.ok(isClearableHost('grafana.scout.test', HOME, unframed));
    assert.ok(isClearableHost('usera.jupyter.scout.test', HOME, unframed));
    for (const host of [
      'scout.test',
      'keycloak.scout.test',
      'evilscout.test',
      'x.example.org',
      'a b.scout.test',
      'grafana.scout.test.evil.com',
      'Grafana.scout.test',
      'grafana.scout.test:8443',
      '.scout.test',
      'a..b.scout.test',
      '',
    ])
      assert.ok(!isClearableHost(host, HOME, unframed), host);
  });
});

describe('expiredCookies', () => {
  it('expires every received cookie on the host alone, and the load balancer cookies', () => {
    const cookies = expiredCookies('grafana.scout.test', ['grafana_session'], []);
    assert.deepStrictEqual(cookies.slice(0, 2), [
      'grafana_session=; Path=/; Max-Age=0; Secure; HttpOnly',
      'grafana_session=; Path=/; Domain=grafana.scout.test; Max-Age=0; Secure; HttpOnly',
    ]);
    assert.deepStrictEqual(
      cookies.slice(2),
      [0, 1, 2, 3].map((i) => `AWSELBAuthSessionCookie-${i}=; Path=/; Max-Age=0; Secure; HttpOnly`),
    );
    assert.ok(!cookies.some((cookie) => cookie.includes('Domain=scout.test')));
  });

  it('expires the hub login on the hub host', () => {
    const cookies = expiredCookies(HUB.host, [], [HUB]);
    assert.ok(cookies.includes('jupyterhub-hub-login=; Path=/hub/; Max-Age=0; Secure; HttpOnly'));
    const planted =
      'jupyterhub-hub-login=; Path=/hub/; Domain=jupyter.scout.test; Max-Age=0; Secure; HttpOnly';
    assert.ok(cookies.includes(planted));
    assert.ok(cookies.includes('_xsrf=; Path=/hub/; Max-Age=0; Secure; HttpOnly'));
    assert.ok(
      cookies.includes(
        'jupyterhub-session-id=; Path=/; Domain=jupyter.scout.test; Max-Age=0; Secure; HttpOnly',
      ),
    );
  });

  it("expires a user's notebook login on the user's host only for that user", () => {
    const host = 'u-ab--2e7336d.jupyter.scout.test';
    const mine = expiredCookies(host, [], [HUB], 'a.b');
    assert.ok(mine.includes('jupyterhub-user-a.b=; Path=/user/a.b/; Max-Age=0; Secure; HttpOnly'));
    assert.ok(mine.includes('_xsrf=; Path=/user/a.b/; Max-Age=0; Secure; HttpOnly'));
    assert.strictEqual(expiredCookies(host, [], [HUB], 'usera').length, 4);
    assert.strictEqual(expiredCookies(host, [], [HUB]).length, 4);
  });

  it('puts a base path before every path, without a host per user', () => {
    const hub = { host: 'nb.scout.test', basePath: '/jupyterhub/', userHosts: false };
    const cookies = expiredCookies(hub.host, [], [hub], 'usera');
    assert.ok(
      cookies.some((cookie) => cookie.startsWith('jupyterhub-hub-login=; Path=/jupyterhub/hub/;')),
    );
    assert.ok(
      cookies.includes('jupyterhub-session-id=; Path=/jupyterhub/; Max-Age=0; Secure; HttpOnly'),
    );
    assert.ok(
      cookies.some((cookie) =>
        cookie.startsWith('jupyterhub-user-usera=; Path=/jupyterhub/user/usera/;'),
      ),
    );
  });

  it('gives each hub only its own cookies', () => {
    const other = { host: 'nb.scout.test', basePath: '/nb', userHosts: false };
    const cookies = expiredCookies(other.host, [], [HUB, other]).join();
    assert.ok(cookies.includes('Path=/nb/hub/') && !cookies.includes('Path=/hub/'));
  });

  it('never names a host above the requested one', () => {
    for (const host of [HUB.host, 'usera.jupyter.scout.test', 'grafana.scout.test'])
      for (const cookie of expiredCookies(host, ['_oauth2_proxy'], [HUB], 'usera'))
        assert.ok([undefined, host].includes(cookie.match(/Domain=([^;]*)/)?.[1]), cookie);
  });

  it('skips a user name that cannot be a cookie name', () => {
    const hub = { ...HUB, userHosts: false };
    const cookies = expiredCookies(hub.host, [], [hub], 'a/b');
    assert.ok(!cookies.some((cookie) => cookie.startsWith('jupyterhub-user-')));
  });
});

describe('appCookies', () => {
  it("removes a cookie on a path of its app, only on that app's host", () => {
    const wanted = 'refresh_token=; Path=/api/v1/auths; Max-Age=0; Secure; HttpOnly';
    assert.ok(expiredCookies(REFRESH.host, [], [], undefined, [REFRESH]).includes(wanted));
    assert.strictEqual(
      expiredCookies('grafana.scout.test', [], [], undefined, [REFRESH]).length,
      4,
    );
  });
});

describe('list settings', () => {
  const cookie = (change: object) => JSON.stringify([{ ...REFRESH, ...change }]);
  const badCookies = ['{', '{}', '[1]', cookie({ name: 'a b' }), cookie({ path: '/; Domain=x' })];
  const badHosts = ['a', '[1]', '["https://a.scout.test"]'];
  const settings: [string, (setting?: string) => unknown[], unknown[], string[]][] = [
    ['LAUNCHPAD_APP_COOKIES', appCookies, [REFRESH], badCookies],
    ['LAUNCHPAD_JUPYTER_HUBS', jupyterHubs, [HUB], ['{', '[{"host": 1}]']],
    ['LAUNCHPAD_CLEAR_HOSTS', clearHosts, ['a.scout.test'], badHosts],
  ];
  for (const [name, read, good, bad] of settings) {
    it(`${name}: reads a valid list and rejects anything else`, () => {
      assert.deepStrictEqual(read(JSON.stringify(good)), good);
      assert.deepStrictEqual(read(undefined), []);
      assert.deepStrictEqual(read(''), []);
      for (const value of bad) assert.throws(() => read(value), new RegExp(name), value);
    });
  }
});
