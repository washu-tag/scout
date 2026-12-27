import assert from 'node:assert/strict';
import { afterEach, describe, it, mock } from 'node:test';
import lists from './clearSettings.fixture.json';
import { badClearSetting, exitOnBadClearSetting, markersSince } from './clearSettings';

const NOW = Date.parse('2027-01-20T00:00:00Z');
const good = {
  LAUNCHPAD_CLEAR_APP_LOGINS: 'true',
  LAUNCHPAD_EDGE_USER_HEADER: 'X-User',
  LAUNCHPAD_JUPYTER_HUBS: JSON.stringify(lists.jupyterHubs),
  LAUNCHPAD_APP_COOKIES: JSON.stringify(lists.appCookies),
  LAUNCHPAD_CLEAR_HOSTS: JSON.stringify(lists.clearHosts),
  LAUNCHPAD_CLEAR_MARKERS_SINCE: '2027-01-15T14:30:00Z',
  NEXTAUTH_URL: 'https://scout.test',
};
const check = (change: Record<string, string | undefined> = {}) =>
  badClearSetting({ ...good, ...change }, NOW);

describe('badClearSetting', () => {
  it('accepts valid settings, and none at all while the switch is off', () => {
    assert.strictEqual(check(), null);
    assert.strictEqual(check({ LAUNCHPAD_CLEAR_APP_LOGINS: 'false' }), null);
    assert.strictEqual(badClearSetting({}, NOW), null);
  });

  it('names a bad list or time, whether the switch is on or off', () => {
    const bad: [string, string][] = [
      ['LAUNCHPAD_JUPYTER_HUBS', '{'],
      ['LAUNCHPAD_JUPYTER_HUBS', '[{"host":"a/b","basePath":"/","userHosts":true}]'],
      ['LAUNCHPAD_JUPYTER_HUBS', '[{"host":"a","basePath":"x","userHosts":true}]'],
      [
        'LAUNCHPAD_JUPYTER_HUBS',
        '[{"host":"jupyter.elsewhere.test","basePath":"/","userHosts":true}]',
      ],
      ['LAUNCHPAD_APP_COOKIES', '[{"host":"a","name":"b;c","path":"/"}]'],
      ['LAUNCHPAD_APP_COOKIES', '[{"host":"chat.elsewhere.test","name":"b","path":"/"}]'],
      ['LAUNCHPAD_CLEAR_HOSTS', '["reports.elsewhere.test"]'],
      ['LAUNCHPAD_CLEAR_HOSTS', '["scout.test"]'],
      ['LAUNCHPAD_CLEAR_MARKERS_SINCE', 'yesterday'],
      ['LAUNCHPAD_CLEAR_MARKERS_SINCE', '2027-01-15T14:30:00'],
      ['LAUNCHPAD_CLEAR_MARKERS_SINCE', '2027-13-15T14:30:00Z'],
      ['LAUNCHPAD_CLEAR_MARKERS_SINCE', '2027-01-20T00:00:01Z'],
    ];
    for (const [name, value] of bad)
      for (const LAUNCHPAD_CLEAR_APP_LOGINS of ['true', 'false'])
        assert.strictEqual(check({ [name]: value, LAUNCHPAD_CLEAR_APP_LOGINS }), name, value);
  });

  it('refuses the sign-in hosts as extra hosts', () => {
    const KEYCLOAK_ISSUER = 'https://keycloak.scout.test/realms/scout';
    process.env.KEYCLOAK_ISSUER = KEYCLOAK_ISSUER;
    assert.strictEqual(
      check({ LAUNCHPAD_CLEAR_HOSTS: '["keycloak.scout.test"]' }),
      'LAUNCHPAD_CLEAR_HOSTS',
    );
    delete process.env.KEYCLOAK_ISSUER;
  });

  it('needs the launchpad URL and the edge header only while the switch is on', () => {
    for (const NEXTAUTH_URL of [undefined, 'scout', 'scout.test:443', 'http://scout.test'])
      assert.strictEqual(check({ NEXTAUTH_URL }), 'NEXTAUTH_URL', String(NEXTAUTH_URL));
    for (const LAUNCHPAD_EDGE_USER_HEADER of ['', 'X-User:', 'X User'])
      assert.strictEqual(check({ LAUNCHPAD_EDGE_USER_HEADER }), 'LAUNCHPAD_EDGE_USER_HEADER');
    const off = { LAUNCHPAD_CLEAR_APP_LOGINS: 'false', NEXTAUTH_URL: undefined };
    assert.strictEqual(check({ ...off, LAUNCHPAD_EDGE_USER_HEADER: '' }), null);
  });
});

describe('markersSince', () => {
  it('has no limit when empty, and reads a time with its zone', () => {
    assert.strictEqual(markersSince(undefined), 0);
    assert.strictEqual(markersSince(''), 0);
    assert.strictEqual(
      markersSince('2027-01-15T16:30:00+02:00'),
      Date.parse(good.LAUNCHPAD_CLEAR_MARKERS_SINCE),
    );
  });
});

describe('exitOnBadClearSetting', () => {
  afterEach(() => mock.restoreAll());

  it('stops the server with the name of the setting, never its value', () => {
    const lines: string[] = [];
    const exits: unknown[] = [];
    mock.method(console, 'error', (line: string) => lines.push(line));
    mock.method(process, 'exit', (code: number) => exits.push(code));
    exitOnBadClearSetting({ LAUNCHPAD_APP_COOKIES: 'made-up' });
    assert.deepStrictEqual(lines, ['LAUNCHPAD_APP_COOKIES is missing or not valid']);
    assert.deepStrictEqual(exits, [1]);
    exitOnBadClearSetting({ ...good, LAUNCHPAD_CLEAR_MARKERS_SINCE: '' });
    assert.strictEqual(exits.length, 1);
  });
});
