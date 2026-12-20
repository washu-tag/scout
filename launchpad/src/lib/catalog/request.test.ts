import assert from 'node:assert/strict';
import { afterEach, describe, it } from 'node:test';
import { unframedHosts } from './request';

const saved = {
  KEYCLOAK_ISSUER: process.env.KEYCLOAK_ISSUER,
  OAUTH2_PROXY_SIGN_OUT_URL: process.env.OAUTH2_PROXY_SIGN_OUT_URL,
};

describe('unframedHosts', () => {
  afterEach(() => {
    for (const [key, value] of Object.entries(saved)) {
      if (value === undefined) delete process.env[key];
      else process.env[key] = value;
    }
  });

  it('the oauth2-proxy host stays unframed with the Keycloak end address', async (t) => {
    const rows = [
      {
        id: 'on-prem Keycloak end address',
        signOut:
          'https://keycloak.scout.test/realms/scout/protocol/openid-connect/logout?client_id=launchpad&post_logout_redirect_uri=https%3A%2F%2Fauth.scout.test%2Foauth2%2Fsign_out',
        hosts: ['keycloak.scout.test', 'keycloak.scout.test', 'auth.scout.test'],
      },
      {
        id: 'aws Keycloak end address',
        signOut:
          'https://keycloak.scout.test/realms/scout/protocol/openid-connect/logout?client_id=oauth2-proxy',
        hosts: ['keycloak.scout.test', 'keycloak.scout.test'],
      },
      {
        id: 'oauth2-proxy end address',
        signOut: 'https://Auth.scout.test/oauth2/sign_out?rd=https%3A%2F%2Fscout.test',
        hosts: ['keycloak.scout.test', 'auth.scout.test'],
      },
      {
        id: 'a post-logout address that is not a URL',
        signOut: 'https://keycloak.scout.test/logout?post_logout_redirect_uri=not-a-url',
        hosts: ['keycloak.scout.test', 'keycloak.scout.test'],
      },
    ];
    for (const row of rows) {
      await t.test(row.id, () => {
        process.env.KEYCLOAK_ISSUER = 'https://keycloak.scout.test/realms/scout';
        process.env.OAUTH2_PROXY_SIGN_OUT_URL = row.signOut;
        assert.deepEqual(unframedHosts(), row.hosts);
      });
    }
  });
});
