import { NextRequest, NextResponse } from 'next/server';
import { unframedHosts } from '@/lib/catalog/request';
import { isClearableHost } from '@/lib/clearLogin';
import {
  clearContext,
  clearsAppLogins,
  edgeIdentity,
  fromLaunchpad,
  launchpadOrigin,
  markerCookie,
  readRequest,
  warnEdgeUserMissing,
} from '@/lib/clearMarker';
import {
  clearState,
  markerAfterClear,
  parseReport,
  type ClearMarker,
  type ClearState,
} from '@/lib/clearState';
import { REAUTH_REQUIRED } from '@/lib/keycloakToken';
import { MARKER_TOO_LARGE, NO_EDGE_USER, USER_MISMATCH } from '@/lib/sessionRecovery';

export const dynamic = 'force-dynamic';

const empty = (status: number) => new NextResponse(null, { status });

async function withMarker(response: NextResponse, marker: ClearMarker) {
  response.headers.append('Set-Cookie', await markerCookie(marker));
  return response;
}

// The user a clear is for, or the answer that refuses the request.
function clearUser(req: NextRequest, session?: string): string | NextResponse {
  const edge = edgeIdentity(req);
  if (!edge) {
    warnEdgeUserMissing();
    return empty(NO_EDGE_USER);
  }
  if (!session) return empty(REAUTH_REQUIRED);
  return edge === session ? session : empty(USER_MISMATCH);
}

// Which app logins this browser may still hold for another sign-in (ADR 0051).
export async function GET(req: NextRequest) {
  if (!clearsAppLogins()) {
    const off: ClearState = { state: 'off', full: false, clean: [], targets: [] };
    return NextResponse.json(off, { headers: { 'Cache-Control': 'no-store' } });
  }
  const launchpad = launchpadOrigin();
  if (!launchpad) return empty(404);
  const { session, username, marker } = await readRequest(req);
  const user = clearUser(req, session);
  if (typeof user !== 'string') return user;

  const context = await clearContext(launchpad);
  const result = clearState(marker, user, context, username);
  return NextResponse.json(result, { headers: { 'Cache-Control': 'no-store' } });
}

export async function POST(req: NextRequest) {
  const launchpad = launchpadOrigin();
  if (!clearsAppLogins() || !launchpad) return empty(404);
  if (!fromLaunchpad(req)) return empty(403);
  const { session, username, marker } = await readRequest(req);
  const context = await clearContext(launchpad);
  const unframed = unframedHosts();
  const clearable = (host: string) => isClearableHost(host, launchpad.hostname, unframed);
  const body = await req.json().catch(() => null);
  const report = parseReport(body, clearable);
  if (!report) return empty(400);
  const user = clearUser(req, session);
  if (typeof user !== 'string') return user;

  const next = markerAfterClear(marker, user, username, report, context);
  if (next === 'other-user' || next === 'incomplete') return empty(USER_MISMATCH);
  if (next === 'too-large') {
    console.error('clear marker too large: no app opens');
    return empty(MARKER_TOO_LARGE);
  }
  return withMarker(empty(204), next);
}
