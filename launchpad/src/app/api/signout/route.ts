import { getToken } from 'next-auth/jwt';
import { NextResponse, type NextRequest } from 'next/server';
import { endKeycloakLogin } from '@/lib/keycloakToken';
import { SESSION_TOKEN } from '@/lib/sessionCookie';
import { launchpadOrigin } from '@/lib/signout/page';

// Step 2 of Sign out (docs/internal/authentication.md): ends the Keycloak login with the
// session's refresh token, deletes the launchpad's login cookies, and hands the shell the
// end address. A tab loaded before the sign-out frames still sends this POST without a body
// (after next-auth's own signOut), so the answer keeps `redirectUrl`.
//
// Deliberately NOT under /api/auth: a route there shadows next-auth's own
// /api/auth/signout (App Router static segments beat the [...nextauth] catch-all).

// Every name next-auth 4 gives these cookies: with and without the secure prefix.
const LOGIN_COOKIES = [
  'next-auth.session-token',
  '__Secure-next-auth.session-token',
  'next-auth.csrf-token',
  '__Host-next-auth.csrf-token',
  'next-auth.callback-url',
  '__Secure-next-auth.callback-url',
  'AWSELBAuthSessionCookie-0',
  'AWSELBAuthSessionCookie-1',
  'AWSELBAuthSessionCookie-2',
  'AWSELBAuthSessionCookie-3',
];

function sameOriginRequest(req: NextRequest): boolean {
  const site = req.headers.get('sec-fetch-site');
  if (site !== null) return site === 'same-origin';
  return req.headers.get('origin') === launchpadOrigin();
}

export async function POST(req: NextRequest) {
  if (!sameOriginRequest(req)) {
    return new NextResponse(null, { status: 403, headers: { 'Cache-Control': 'no-store' } });
  }
  const token = await getToken({ req, secret: process.env.NEXTAUTH_SECRET });
  const keycloak = await endKeycloakLogin(token?.refreshToken);
  console.log(`signout keycloak=${keycloak.result} status=${keycloak.status ?? '-'}`);
  const res = NextResponse.json(
    { redirectUrl: process.env.OAUTH2_PROXY_SIGN_OUT_URL || null, keycloak: keycloak.result },
    { headers: { 'Cache-Control': 'no-store' } },
  );
  const chunks = req.cookies
    .getAll()
    .map((c) => c.name)
    .filter((name) => SESSION_TOKEN.test(name));
  for (const name of new Set([...LOGIN_COOKIES, ...chunks])) {
    res.headers.append('Set-Cookie', `${name}=; Path=/; Max-Age=0; HttpOnly; Secure; SameSite=Lax`);
  }
  return res;
}
