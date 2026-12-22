import { inNextRequestScope } from '@/lib/routeTesting';
import assert from 'node:assert/strict';
import { afterEach, describe, it } from 'node:test';
import { NextRequest } from 'next/server';
import { requestModel, requestOrigin, unframedHosts } from './request';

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
        id: 'a Keycloak issuer that is not a URL',
        signOut: 'https://auth.scout.test/oauth2/sign_out',
        issuer: 'not a url',
        hosts: ['auth.scout.test'],
      },
      {
        id: 'a post-logout address that is not a URL',
        signOut: 'https://keycloak.scout.test/logout?post_logout_redirect_uri=not-a-url',
        hosts: ['keycloak.scout.test', 'keycloak.scout.test'],
      },
    ];
    for (const row of rows) {
      await t.test(row.id, () => {
        process.env.KEYCLOAK_ISSUER =
          (row as { issuer?: string }).issuer ?? 'https://keycloak.scout.test/realms/scout';
        process.env.OAUTH2_PROXY_SIGN_OUT_URL = row.signOut;
        assert.deepEqual(unframedHosts(), row.hosts);
      });
    }
  });
});

describe('requestOrigin and requestModel', () => {
  const inRequest = <T>(headers: Record<string, string>, run: () => Promise<T>) => {
    const req = new NextRequest('https://launchpad.test/', { headers });
    return inNextRequestScope(req, run);
  };

  it('take the origin from the forwarded host, else from NEXTAUTH_URL', async () => {
    const saved = process.env.NEXTAUTH_URL;
    try {
      assert.deepEqual(await inRequest({ 'x-forwarded-host': 'scout.test' }, requestOrigin), {
        protocol: 'https',
        host: 'scout.test',
      });
      assert.deepEqual(
        await inRequest({ host: 'scout.test', 'x-forwarded-proto': 'http' }, requestOrigin),
        { protocol: 'http', host: 'scout.test' },
      );
      process.env.NEXTAUTH_URL = 'http://fallback.test:3000';
      assert.deepEqual(await inRequest({}, requestOrigin), {
        protocol: 'http',
        host: 'fallback.test:3000',
      });
      process.env.NEXTAUTH_URL = 'not a url';
      assert.deepEqual(await inRequest({}, requestOrigin), {
        protocol: 'https',
        host: 'localhost:3000',
      });
    } finally {
      if (saved === undefined) delete process.env.NEXTAUTH_URL;
      else process.env.NEXTAUTH_URL = saved;
    }
  });

  it('assemble the catalog for a signed-out viewer', async () => {
    const saved = { dirs: process.env.LAUNCHPAD_CATALOG_DIRS, secret: process.env.NEXTAUTH_SECRET };
    delete process.env.LAUNCHPAD_CATALOG_DIRS;
    process.env.NEXTAUTH_SECRET = 'request-test-secret-request-test-secret';
    try {
      const model = await inRequest({ host: 'scout.test' }, () => requestModel());
      assert.ok(Array.isArray(model.diagnostics));
      assert.ok(Array.isArray(model.rows));
    } finally {
      for (const [key, value] of [
        ['LAUNCHPAD_CATALOG_DIRS', saved.dirs],
        ['NEXTAUTH_SECRET', saved.secret],
      ] as const) {
        if (value === undefined) delete process.env[key];
        else process.env[key] = value;
      }
    }
  });
});
