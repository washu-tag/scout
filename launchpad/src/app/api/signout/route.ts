import { NextRequest, NextResponse } from 'next/server';
import { getToken } from 'next-auth/jwt';
import { cookieNames, expired, expiredAlbCookies } from '@/lib/clearLogin';
import { edgeUserDiffers, fromLaunchpad, usesAlbIdentity } from '@/lib/clearMarker';
import { endSsoSession } from '@/lib/keycloakToken';
import { SESSION_TOKEN } from '@/lib/sessionCookie';

// Not under /api/auth: a route there shadows next-auth's own signout. This answer
// removes the launchpad's session too: once the load balancer's cookies are gone, the load
// balancer refuses next-auth's signout.
export async function POST(req: NextRequest) {
  if (!fromLaunchpad(req)) return new NextResponse(null, { status: 403 });
  const jwt = await getToken({ req });
  const ended = jwt?.refreshToken ? await endSsoSession(jwt.refreshToken) : false;
  // Keycloak's logout page would ask the user whom the load balancer just let in to log out.
  const stays = usesAlbIdentity() && edgeUserDiffers(req, jwt);
  const response = NextResponse.json({
    redirectUrl: (!stays && process.env.OAUTH2_PROXY_SIGN_OUT_URL) || null,
    ended,
  });
  const session = cookieNames(req.headers.get('cookie')).filter((name) => SESSION_TOKEN.test(name));
  for (const cookie of [...expiredAlbCookies(), ...session.map((name) => expired(name, '/'))]) {
    response.headers.append('Set-Cookie', cookie);
  }
  return response;
}
