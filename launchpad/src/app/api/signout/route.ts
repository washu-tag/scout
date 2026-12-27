import { NextRequest, NextResponse } from 'next/server';
import { expiredAlbCookies } from '@/lib/clearLogin';
import { clearsAppLogins, fromLaunchpad } from '@/lib/clearMarker';

// Not under /api/auth: a route there shadows next-auth's own signout, the only handler that can
// expire the HttpOnly session cookie.
export async function POST(req: NextRequest) {
  const response = NextResponse.json({
    redirectUrl: process.env.OAUTH2_PROXY_SIGN_OUT_URL || null,
  });
  if (clearsAppLogins() && fromLaunchpad(req)) {
    for (const cookie of expiredAlbCookies()) response.headers.append('Set-Cookie', cookie);
  }
  return response;
}
