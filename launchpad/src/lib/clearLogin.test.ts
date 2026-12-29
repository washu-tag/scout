import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import {
  appCookies,
  cookieNames,
  expiredCookies,
  isClearableHost,
  clearHosts,
  jupyterHubs,
  jupyterUserLabel,
  type JupyterHub,
} from './clearLogin';

const HOME = 'scout.test';
const HUB: JupyterHub = { host: 'jupyter.scout.test', userHosts: true };
const REFRESH = { host: 'chat.scout.test', name: 'refresh_token', path: '/api/v1/auths' };

// Output of JupyterHub 5.5.5's subdomain_hook_idna for the same names.
const JUPYTERHUB_NAMES: [string, string][] = [
  ['usera', 'usera'],
  ['a.b', 'u-ab--2e7336d'],
  ['first_last', 'u-firstlas--4e57291'],
  ['x@y.org', 'u-xyorg--1056e7d'],
  ['123', 'u-123--a665a45'],
  ['a--b', 'u-ab--90827a2'],
  ['-a', 'u-a--c274891'],
  ['a-', 'u-a--9baf440'],
  ['jörg', 'xn--jrg-sna'],
  ["o'neil", 'u-oneil--eb1aed4'],
  ['a b', 'u-ab--c8687a0'],
  ['ab*c(1)!', 'u-abc1--8aa85a1'],
  ['a'.repeat(64), 'u-aaaaaaaa--ffe054f'],
  ['ß', 'xn--zca'],
  ['a~b', 'u-ab--941528e'],
  ['日本', 'xn--wgv71a'],
  ['1a', '1a'],
  ['jörg.m', 'u-jrgm--2f26ff2'],
  ['é.é', 'u-x--e223e00'],
  // From _strict_dns_safe_encode of JupyterHub 6.2.0.
  ['jö--rg', 'u-jrg--36c24b5'],
  ['jö-', 'u-j--5046fe5'],
  ['-jö', 'u-j--4b06d2f'],
];

describe('JupyterHub names', () => {
  for (const [name, label] of JUPYTERHUB_NAMES) {
    it(`matches JupyterHub for ${name.slice(0, 12)}`, () => {
      assert.strictEqual(jupyterUserLabel(name), label);
    });
  }

  it('lower-cases the username as JupyterHub does', () => {
    assert.strictEqual(jupyterUserLabel('UserA'), 'usera');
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
      'grafana_session=; Path=/; Max-Age=0; Secure',
      'grafana_session=; Path=/; Domain=grafana.scout.test; Max-Age=0; Secure',
    ]);
    assert.deepStrictEqual(
      cookies.slice(2),
      [0, 1, 2, 3].map((i) => `AWSELBAuthSessionCookie-${i}=; Path=/; Max-Age=0; Secure`),
    );
    assert.ok(!cookies.some((cookie) => cookie.includes('Domain=scout.test')));
  });
});

describe('appCookies', () => {
  it("removes a cookie on a path of its app, only on that app's host", () => {
    const wanted = 'refresh_token=; Path=/api/v1/auths; Max-Age=0; Secure';
    assert.ok(expiredCookies(REFRESH.host, [], [REFRESH]).includes(wanted));
    assert.strictEqual(expiredCookies('grafana.scout.test', [], [REFRESH]).length, 4);
  });
});

describe('list settings', () => {
  const cookie = (change: object) => JSON.stringify([{ ...REFRESH, ...change }]);
  const badCookies = ['{', '{}', '[1]', cookie({ name: 'a b' }), cookie({ path: '/; Domain=x' })];
  const settings: [string, (setting?: string) => unknown[], unknown[], string[]][] = [
    ['LAUNCHPAD_APP_COOKIES', appCookies, [REFRESH], badCookies],
    ['LAUNCHPAD_CLEAR_HOSTS', clearHosts, [HUB.host], ['{', '[1]', '["a b"]']],
    ['LAUNCHPAD_JUPYTER_HUBS', jupyterHubs, [HUB], ['{', '[{"host": 1}]']],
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
