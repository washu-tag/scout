import { getToken } from 'next-auth/jwt';
import { NextRequest, NextResponse } from 'next/server';
import {
  clearsAppLogins,
  edgeIdentity,
  edgeUserDiffers,
  hasMarker,
  markerCookie,
  warnEdgeUserMissing,
} from '@/lib/clearMarker';
import { REAUTH_REQUIRED, ssoSessionActive } from '@/lib/keycloakToken';
import { USER_MISMATCH } from '@/lib/sessionRecovery';

export const dynamic = 'force-dynamic';

// The shell polls this to learn that Scout's sessions ended while an app was
// open in a frame. A 401 never comes from here: it means the ingress session is
// gone and oauth2-proxy answered instead. A 503, which the shell ignores, means
// Keycloak didn't answer, so nobody is sent to sign in while it restarts. A 409 means the
// edge let another user in than the one signed in here, so both sign-ins have to end.
export async function GET(req: NextRequest) {
  const response = new NextResponse(null, { status: await sessionStatus(req) });
  if (!clearsAppLogins() && hasMarker(req)) {
    response.headers.append('Set-Cookie', await markerCookie(null));
  }
  return response;
}

async function sessionStatus(req: NextRequest): Promise<number> {
  const jwt = await getToken({ req });
  if (clearsAppLogins() && !edgeIdentity(req)) warnEdgeUserMissing();
  if (edgeUserDiffers(req, jwt)) return USER_MISMATCH;
  const active = jwt ? await ssoSessionActive(jwt) : false;
  if (active === null) return 503;
  return active ? 204 : REAUTH_REQUIRED;
}
