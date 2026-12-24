import type { NextRequest } from 'next/server';
import { decode, encode, getToken, type JWT } from 'next-auth/jwt';
import { resolveHref } from './catalog/assemble';
import { loadCatalog } from './catalog/load';
import type { Catalog, ChipLink } from './catalog/types';
import { unframedHosts } from './catalog/request';
import { clearHosts, isClearableHost, jupyterHubs } from './clearLogin';
import { markersSince } from './clearSettings';
import type { ClearContext, ClearMarker } from './clearState';

const MARKER_COOKIE = '__Host-scout-cleared';
const MARKER_SALT = 'scout-cleared';
const MARKER_MAX_AGE = 400 * 24 * 3600;
const ALB_IDENTITY = 'x-amzn-oidc-identity';

export function clearsAppLogins(): boolean {
  return process.env.LAUNCHPAD_CLEAR_APP_LOGINS === 'true';
}

export function launchpadOrigin(): URL | null {
  return URL.parse(process.env.NEXTAUTH_URL ?? '');
}

// The Host header only: where the edge asks for no sign-in, a client can set X-Forwarded-Host.
export function requestHost(req: NextRequest): string {
  return (req.headers.get('host') ?? '').split(':')[0].toLowerCase();
}

export function sameOrigin(req: NextRequest): boolean {
  const origin = req.headers.get('origin');
  return origin !== null && origin === launchpadOrigin()?.origin;
}

// The one identity that the edge and the launchpad both know: the username, or the subject
// behind an AWS load balancer.
export function sessionIdentity(jwt: JWT | null): string | undefined {
  if (process.env.LAUNCHPAD_EDGE_USER_HEADER === ALB_IDENTITY) return jwt?.sub;
  return (jwt?.username as string | undefined)?.toLowerCase();
}

export function edgeIdentity(req: NextRequest): string | undefined {
  const name = process.env.LAUNCHPAD_EDGE_USER_HEADER;
  const value = name ? req.headers.get(name) : null;
  if (!value) return undefined;
  // Node reads header bytes as Latin-1; the edge sends the username in UTF-8.
  return name === ALB_IDENTITY ? value : Buffer.from(value, 'latin1').toString().toLowerCase();
}

// Without the edge's user the two sign-ins cannot be compared, so no app may open.
export function edgeUserMissing(req: NextRequest): boolean {
  return clearsAppLogins() && edgeIdentity(req) === undefined;
}

let warned = false;
export function warnEdgeUserMissing(): void {
  if (!warned) console.warn('clearing app logins: the edge names no user');
  warned = true;
}

export function edgeUserDiffers(req: NextRequest, jwt: JWT | null): boolean {
  const edge = edgeIdentity(req);
  const session = sessionIdentity(jwt);
  return Boolean(clearsAppLogins() && edge && session && edge !== session);
}

export function hasMarker(req: NextRequest): boolean {
  return req.cookies.has(MARKER_COOKIE);
}

export async function readRequest(req: NextRequest) {
  const jwt = await getToken({ req });
  return {
    jwt,
    session: sessionIdentity(jwt),
    username: (jwt?.username as string | undefined)?.toLowerCase(),
    marker: await readMarker(req.cookies.get(MARKER_COOKIE)?.value),
  };
}

async function readMarker(token: string | undefined): Promise<ClearMarker | null> {
  if (!token) return null;
  try {
    const content = await decode({
      token,
      secret: process.env.NEXTAUTH_SECRET!,
      salt: MARKER_SALT,
    });
    if (content?.v !== 1) return null;
    const marker = content as unknown as ClearMarker;
    const since = markersSince(process.env.LAUNCHPAD_CLEAR_MARKERS_SINCE);
    return marker.clearedAt < since ? null : marker;
  } catch {
    return null;
  }
}

export async function markerCookie(marker: ClearMarker | null): Promise<string> {
  const attributes = 'Path=/; HttpOnly; Secure; SameSite=Lax';
  if (!marker) return `${MARKER_COOKIE}=; ${attributes}; Max-Age=0`;
  const { v, user, username, clearedAt, clean, pending } = marker;
  const value = await encode({
    token: { v, user, username, clearedAt, clean, pending },
    secret: process.env.NEXTAUTH_SECRET!,
    salt: MARKER_SALT,
    maxAge: MARKER_MAX_AGE,
  });
  return `${MARKER_COOKIE}=${value}; ${attributes}; Max-Age=${MARKER_MAX_AGE}`;
}

export function catalogHosts(catalog: Catalog, launchpad: URL, unframed: string[]): string[] {
  const links = [
    ...catalog.chips.filter((chip) => chip.enabled).map((chip) => chip.link),
    ...catalog.groups.flatMap((group) => (group.footerLink?.link ? [group.footerLink.link] : [])),
  ];
  const origin = { protocol: 'https', host: launchpad.host } as const;
  const hostOf = (link: ChipLink) => new URL(resolveHref(link, origin), launchpad).hostname;
  return [...new Set(links.map(hostOf))].filter((host) =>
    isClearableHost(host, launchpad.hostname, unframed),
  );
}

export async function clearContext(launchpad: URL): Promise<ClearContext> {
  return {
    launchpadHost: launchpad.hostname,
    catalogHosts: [
      ...new Set([
        ...catalogHosts(await loadCatalog(), launchpad, unframedHosts()),
        ...clearHosts(process.env.LAUNCHPAD_CLEAR_HOSTS),
      ]),
    ],
    hubs: jupyterHubs(process.env.LAUNCHPAD_JUPYTER_HUBS),
    now: Date.now(),
  };
}
