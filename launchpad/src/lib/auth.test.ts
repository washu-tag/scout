import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { realmRoles } from './auth';

const token = (payload: unknown) =>
  `e30.${Buffer.from(JSON.stringify(payload)).toString('base64url')}.sig`;

describe('realmRoles', () => {
  it('reads the realm roles from an access token', () => {
    assert.deepStrictEqual(realmRoles(token({ realm_access: { roles: ['legacy-xnat'] } })), [
      'legacy-xnat',
    ]);
  });

  it('is empty without a token, without realm roles, or for a token it cannot read', () => {
    assert.deepStrictEqual(realmRoles(undefined), []);
    assert.deepStrictEqual(realmRoles(token({ sub: 'u' })), []);
    assert.deepStrictEqual(realmRoles(token({ realm_access: { roles: 'legacy-xnat' } })), []);
    assert.deepStrictEqual(realmRoles(token({ realm_access: { roles: ['a', 7] } })), ['a']);
    assert.deepStrictEqual(realmRoles('not-a-jwt'), []);
  });
});

describe('authOptions.events', () => {
  it('events.signOut ends the Keycloak login', async () => {
    const { authOptions } = await import('./auth');
    const realFetch = globalThis.fetch;
    const bodies: string[] = [];
    process.env.KEYCLOAK_ISSUER = 'https://keycloak.invalid/realms/scout';
    globalThis.fetch = (async (url: string, init: RequestInit) => {
      assert.equal(url, 'https://keycloak.invalid/realms/scout/protocol/openid-connect/logout');
      assert.ok(init.signal, 'the call has a time limit');
      bodies.push(String(init.body));
      return new Response(null, { status: 204 });
    }) as typeof fetch;
    try {
      await authOptions.events!.signOut!({
        token: { refreshToken: 'refresh-9' },
        session: {},
      } as never);
      await authOptions.events!.signOut!({ token: {}, session: {} } as never);
    } finally {
      globalThis.fetch = realFetch;
    }
    assert.equal(bodies.length, 1);
    assert.match(bodies[0], /refresh_token=refresh-9/);
  });
});
