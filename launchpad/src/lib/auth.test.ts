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
