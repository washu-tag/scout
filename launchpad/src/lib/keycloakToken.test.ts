import assert from 'node:assert/strict';
import { afterEach, before, describe, it } from 'node:test';
import { endKeycloakLogin, REAUTH_REQUIRED } from './keycloakToken';

const ISSUER = 'https://keycloak.invalid/realms/scout';
const realFetch = globalThis.fetch;

// The stub answers as Keycloak's refresh-token logout does: 204 when the session ended,
// 400 for a token it no longer knows.
function stubFetch(answer: (signal: AbortSignal) => Promise<Response>) {
  const calls: { url: string; body: string }[] = [];
  globalThis.fetch = (async (url: string, init: RequestInit) => {
    calls.push({ url, body: String(init.body) });
    return answer(init.signal!);
  }) as typeof fetch;
  return calls;
}

describe('endKeycloakLogin', () => {
  before(() => {
    Object.assign(process.env, {
      KEYCLOAK_ISSUER: ISSUER,
      KEYCLOAK_CLIENT_ID: 'launchpad',
      KEYCLOAK_CLIENT_SECRET: 'secret',
    });
  });
  afterEach(() => {
    globalThis.fetch = realFetch;
  });

  it('Keycloak logout results and limit', async (t) => {
    const rows = [
      {
        id: '204 ended',
        answer: async () => new Response(null, { status: 204 }),
        result: 'ended',
        status: 204,
      },
      {
        id: '400 not-ended',
        answer: async () => new Response('{}', { status: 400 }),
        result: 'not-ended',
        status: 400,
      },
      {
        id: '500 not-ended',
        answer: async () => new Response('', { status: 500 }),
        result: 'not-ended',
        status: 500,
      },
      {
        id: 'network error not-ended',
        answer: async () => {
          throw new TypeError('fetch failed');
        },
        result: 'not-ended',
        status: undefined,
      },
    ] as const;
    for (const row of rows) {
      await t.test(row.id, async () => {
        const calls = stubFetch(row.answer);
        assert.deepEqual(await endKeycloakLogin('refresh-1'), {
          result: row.result,
          status: row.status,
        });
        assert.equal(calls.length, 1);
        assert.equal(calls[0].url, `${ISSUER}/protocol/openid-connect/logout`);
        assert.equal(
          calls[0].body,
          'client_id=launchpad&client_secret=secret&refresh_token=refresh-1',
        );
      });
    }
    await t.test('time-out not-ended', async () => {
      stubFetch(
        (signal) =>
          new Promise((_, reject) => signal.addEventListener('abort', () => reject(signal.reason))),
      );
      const started = Date.now();
      assert.deepEqual(await endKeycloakLogin('refresh-1', 50), {
        result: 'not-ended',
        status: undefined,
      });
      assert.ok(Date.now() - started < 1000);
    });
    await t.test('no refresh token: no call, no-login', async () => {
      const calls = stubFetch(async () => new Response(null, { status: 204 }));
      assert.deepEqual(await endKeycloakLogin(undefined), {
        result: 'no-login',
        status: undefined,
      });
      assert.equal(calls.length, 0);
    });
  });
});

describe('freshAccessToken and ssoSessionActive', () => {
  afterEach(() => {
    globalThis.fetch = realFetch;
  });

  it('mint an access token and read the SSO session from the refresh token', async () => {
    const { freshAccessToken, ssoSessionActive } = await import('./keycloakToken');
    const realWarn = console.warn;
    console.warn = () => {};
    try {
      assert.equal(await freshAccessToken({}), null);
      stubFetch(async () => Response.json({ access_token: 'access-1' }));
      assert.equal(await freshAccessToken({ refreshToken: 'r' }), 'access-1');
      stubFetch(async () => Response.json({}));
      assert.equal(await freshAccessToken({ refreshToken: 'r' }), null);
      stubFetch(async () => new Response('', { status: 400 }));
      assert.equal(await freshAccessToken({ refreshToken: 'r' }), null);

      assert.equal(await ssoSessionActive({}), false);
      stubFetch(async () => Response.json({ active: true }));
      assert.equal(await ssoSessionActive({ refreshToken: 'r' }), true);
      stubFetch(async () => Response.json({ active: false }));
      assert.equal(await ssoSessionActive({ refreshToken: 'r' }), false);
      stubFetch(async () => new Response('', { status: 503 }));
      assert.equal(await ssoSessionActive({ refreshToken: 'r' }), null);
      stubFetch(async () => {
        throw new TypeError('fetch failed');
      });
      assert.equal(await ssoSessionActive({ refreshToken: 'r' }), null);
    } finally {
      console.warn = realWarn;
    }
  });

  it('sends empty client settings when they are unset', async () => {
    assert.equal(REAUTH_REQUIRED, 440);
    const saved = {
      id: process.env.KEYCLOAK_CLIENT_ID,
      secret: process.env.KEYCLOAK_CLIENT_SECRET,
    };
    delete process.env.KEYCLOAK_CLIENT_ID;
    delete process.env.KEYCLOAK_CLIENT_SECRET;
    try {
      const calls = stubFetch(async () => new Response(null, { status: 204 }));
      await endKeycloakLogin('refresh-1');
      assert.equal(calls[0].body, 'client_id=&client_secret=&refresh_token=refresh-1');
    } finally {
      process.env.KEYCLOAK_CLIENT_ID = saved.id;
      process.env.KEYCLOAK_CLIENT_SECRET = saved.secret;
    }
  });
});
