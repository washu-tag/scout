import { NextRequest, NextResponse } from 'next/server';
import { getToken } from 'next-auth/jwt';
import { expiredAlbCookies } from '@/lib/clearLogin';
import { fromLaunchpad } from '@/lib/clearMarker';
import { endSsoSession } from '@/lib/keycloakToken';

// Not under /api/auth: a route there shadows next-auth's own signout, the only handler that can
// expire the HttpOnly session cookie. The page asks here first: the refresh token is in that
// cookie.
export async function POST(req: NextRequest) {
  if (!fromLaunchpad(req)) return new NextResponse(null, { status: 403 });
  const jwt = await getToken({ req });
  if (jwt?.refreshToken) await endSsoSession(jwt.refreshToken);
  const response = NextResponse.json({
    redirectUrl: process.env.OAUTH2_PROXY_SIGN_OUT_URL || null,
  });
  for (const cookie of expiredAlbCookies()) response.headers.append('Set-Cookie', cookie);
  return response;
}
