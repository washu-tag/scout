import assert from 'node:assert/strict';
import { afterEach, beforeEach, describe, it, mock } from 'node:test';
import type { BrowserContext } from '@playwright/test';
import { framedApps, isFrameRefusal, restartState } from './restart-state';

type State = Awaited<ReturnType<BrowserContext['storageState']>>;
type Cookie = State['cookies'][number];

const HOST = 'scout.test';
const NOW = Date.parse('2026-12-18T12:00:00Z');
const LATER = NOW / 1000 + 3600;
const SESSION = '__Secure-next-auth.session-token';
const REFUSAL =
  "Framing 'https://keycloak.scout.test/' violates the following Content Security Policy directive: \"frame-ancestors 'self'\". The request has been blocked.";

function cookie(name: string, domain: string, expires: number): Cookie {
  return {
    name,
    value: 'v',
    domain,
    path: '/',
    expires,
    httpOnly: true,
    secure: true,
    sameSite: 'Lax',
  };
}

function state(cookies: Cookie[], origins: State['origins'] = []): State {
  return { cookies, origins };
}

const names = (s: State) => s.cookies.map((c) => `${c.domain} ${c.name}`);

describe('framedApps', () => {
  it('framedApps keeps only framed apps, in input order', () => {
    assert.deepStrictEqual(framedApps('superset,chat,minio,temporal'), ['superset', 'chat']);
    assert.deepStrictEqual(framedApps('jupyter, grafana,minio'), ['jupyter', 'grafana']);
    assert.deepStrictEqual(framedApps(''), []);
  });
});

describe('restartState', () => {
  beforeEach(() => mock.timers.enable({ apis: ['Date'], now: NOW }));
  afterEach(() => mock.timers.reset());

  it('restartState drops browser-session cookies', () => {
    const recorded = state([
      cookie('a', HOST, -1),
      cookie('b', `.${HOST}`, -1),
      cookie('KEYCLOAK_SESSION', `keycloak.${HOST}`, -1),
    ]);

    for (const keepLaunchpadSession of [true, false]) {
      assert.deepStrictEqual(
        restartState(recorded, HOST, [], { keepLaunchpadSession }).cookies,
        [],
      );
    }
  });

  it("restartState drops every cookie of a framed app's exact host", () => {
    const recorded = state([
      cookie('session', `superset.${HOST}`, LATER),
      cookie('oauth_state', `chat.${HOST}`, LATER),
      cookie('_oauth2_proxy', `.${HOST}`, LATER),
      cookie('token', `minio.${HOST}`, LATER),
    ]);

    const restart = restartState(recorded, HOST, ['superset', 'chat'], {
      keepLaunchpadSession: false,
    });

    assert.deepStrictEqual(names(restart), [`.${HOST} _oauth2_proxy`, `minio.${HOST} token`]);
  });

  it('restartState keeps the launchpad session only when asked', () => {
    const recorded = state([
      cookie(SESSION, HOST, -1),
      cookie(`${SESSION}.0`, HOST, -1),
      cookie(`${SESSION}.1`, HOST, -1),
      cookie(`${SESSION}-x`, HOST, -1),
    ]);

    const control = restartState(recorded, HOST, [], { keepLaunchpadSession: true });
    const restart = restartState(recorded, HOST, [], { keepLaunchpadSession: false });

    assert.deepStrictEqual(
      control.cookies.map((c) => [c.name, c.expires]),
      [SESSION, `${SESSION}.0`, `${SESSION}.1`].map((n) => [n, NOW / 1000 + 8 * 3600]),
    );
    assert.deepStrictEqual(restart.cookies, []);
  });

  it('restartState keeps a persistent launchpad session cookie when not asked to keep the session', () => {
    const recorded = state([cookie(SESSION, HOST, LATER)]);

    const restart = restartState(recorded, HOST, ['superset'], { keepLaunchpadSession: false });

    assert.deepStrictEqual(restart.cookies, recorded.cookies);
  });

  it('restartState keeps `localStorage` origins', () => {
    const origins = [
      { origin: `https://chat.${HOST}`, localStorage: [{ name: 'token', value: 't' }] },
    ];

    const restart = restartState(state([], origins), HOST, ['chat'], {
      keepLaunchpadSession: false,
    });

    assert.deepStrictEqual(restart.origins, origins);
  });
});

describe('isFrameRefusal', () => {
  it("isFrameRefusal matches Chromium's frame-ancestors error for Keycloak", () => {
    assert.equal(isFrameRefusal('error', REFUSAL, HOST), true);
  });

  it('isFrameRefusal ignores other messages', () => {
    assert.equal(isFrameRefusal('warning', REFUSAL, HOST), false);
    assert.equal(
      isFrameRefusal('error', REFUSAL.replace('keycloak.scout.test', 'grafana.scout.test'), HOST),
      false,
    );
    assert.equal(
      isFrameRefusal('error', 'Refused to connect to https://keycloak.scout.test/', HOST),
      false,
    );
  });
});
