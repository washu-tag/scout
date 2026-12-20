import { inNextRequestScope } from './routeTesting';
import assert from 'node:assert/strict';
import { before, describe, it } from 'node:test';
import { NextRequest } from 'next/server';

const ORIGIN = 'https://launchpad.test';
const SIGN_OUT_URL =
  'https://auth.launchpad.test/oauth2/sign_out?rd=https%3A%2F%2Flaunchpad.test%2F';

let POST: (req: NextRequest) => Promise<Response>;

before(async () => {
  Object.assign(process.env, {
    NEXTAUTH_URL: ORIGIN,
    NEXTAUTH_SECRET: 'route-test-secret-route-test-secret',
    KEYCLOAK_CLIENT_ID: 'launchpad',
    KEYCLOAK_CLIENT_SECRET: 'unused',
    KEYCLOAK_ISSUER: 'https://keycloak.invalid/realms/scout',
    OAUTH2_PROXY_SIGN_OUT_URL: SIGN_OUT_URL,
  });
  POST = (await import('@/app/api/signout/route')).POST as (req: NextRequest) => Promise<Response>;
});

describe('sign-out route', () => {
  it('answers the sign-out request of a tab loaded before the upgrade (POST, no body, no Content-Type) with redirectUrl', async () => {
    const req = new NextRequest(`${ORIGIN}/api/signout`, {
      method: 'POST',
      headers: { 'sec-fetch-site': 'same-origin' },
    });
    const res = await inNextRequestScope(req, () => POST(req));
    assert.equal(res.status, 200);
    assert.equal((await res.json()).redirectUrl, SIGN_OUT_URL);
  });
});
