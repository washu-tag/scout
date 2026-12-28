import { NextRequest, NextResponse } from 'next/server';
import { unframedHosts } from '@/lib/catalog/request';
import { appCookies, cookieNames, expiredCookies, isClearableHost } from '@/lib/clearLogin';
import { fromLaunchpad, launchpadOrigin, requestHost } from '@/lib/clearMarker';
import { storagePage, storageScript } from '@/lib/clearStorage';

export const dynamic = 'force-dynamic';

const empty = (status: number) => new NextResponse(null, { status });

// The edge sends this path of every app host here, so an answer can clear that host's login and
// storage (ADR 0051). No request needs a session: an answer only expires cookies in the browser
// that asks, and an AWS load balancer signs in per host, so an app host may have no sign-in yet.
function appHost(req: NextRequest, launchpad: URL): string | null {
  const host = requestHost(req);
  return isClearableHost(host, launchpad.hostname, unframedHosts()) ? host : null;
}

// The page that empties the storage, and its script.
export async function GET(req: NextRequest) {
  const launchpad = launchpadOrigin();
  if (!launchpad || !appHost(req, launchpad)) return empty(404);
  return req.nextUrl.searchParams.get('script') === '1'
    ? storageScript(launchpad.origin)
    : storagePage(launchpad.origin);
}

export async function POST(req: NextRequest) {
  const launchpad = launchpadOrigin();
  if (!launchpad) return empty(404);
  if (!fromLaunchpad(req)) return empty(403);
  const host = appHost(req, launchpad);
  if (!host) return empty(404);
  const received = cookieNames(req.headers.get('cookie'));
  const named = appCookies(process.env.LAUNCHPAD_APP_COOKIES);
  const response = NextResponse.json({ cleared: true });
  response.headers.set('Access-Control-Allow-Origin', launchpad.origin);
  response.headers.set('Access-Control-Allow-Credentials', 'true');
  response.headers.set('Clear-Site-Data', '"cache", "storage"');
  const cookies = expiredCookies(host, received, named);
  for (const cookie of cookies) response.headers.append('Set-Cookie', cookie);
  return response;
}
