import { getServerSession } from 'next-auth';
import { headers } from 'next/headers';
import { assemble, type Origin } from '@/lib/catalog/assemble';
import { loadCatalog } from '@/lib/catalog/load';
import type { RenderModel } from '@/lib/catalog/types';
import { authOptions } from '@/lib/auth';

// Subdomain chip links resolve against the request's own host — what Traefik
// forwards is what the browser sees (ADR 0034). The configured NextAuth URL
// is only the header-less fallback.
export async function requestOrigin(): Promise<Origin> {
  const requestHeaders = await headers();
  const host = requestHeaders.get('x-forwarded-host') ?? requestHeaders.get('host');
  const forwardedProto = requestHeaders.get('x-forwarded-proto');
  if (host) {
    const insecure =
      forwardedProto === 'http' || (!forwardedProto && process.env.NODE_ENV === 'development');
    return { protocol: insecure ? 'http' : 'https', host };
  }
  try {
    const fallback = new URL(process.env.NEXTAUTH_URL ?? '');
    return { protocol: fallback.protocol === 'http:' ? 'http' : 'https', host: fallback.host };
  } catch {
    return { protocol: 'https', host: 'localhost:3000' };
  }
}

// Hosts the launchpad never frames as a host app: Keycloak and the edge's oauth2-proxy,
// whose sign-in pages refuse to render in a frame. The sign-out address is Keycloak's logout
// address on-prem, so oauth2-proxy's host comes from its post_logout_redirect_uri.
export function unframedHosts(): string[] {
  const signOut = process.env.OAUTH2_PROXY_SIGN_OUT_URL;
  const after = URL.parse(signOut ?? '')?.searchParams.get('post_logout_redirect_uri') ?? undefined;
  return [process.env.KEYCLOAK_ISSUER, signOut, after].flatMap((value) => {
    try {
      return value ? [new URL(value).host.toLowerCase()] : [];
    } catch {
      return [];
    }
  });
}

// The catalog as this request's viewer sees it: audience-filtered, links
// resolved against the request host.
// `anyAudience` keeps admin-only chips, for matching a URL to its app before the user has
// signed in to the launchpad; the session-aware render still applies the audience.
export async function requestModel({ anyAudience = false } = {}): Promise<RenderModel> {
  const origin = await requestOrigin();
  // Dev-only override, mirroring the client-side NEXT_PUBLIC_DEV_ADMIN gate.
  const devAdmin =
    process.env.NODE_ENV === 'development' && process.env.NEXT_PUBLIC_DEV_ADMIN === 'true';
  const session = await getServerSession(authOptions);
  const isAdmin = anyAudience || devAdmin || session?.user?.isAdmin === true;
  // Dev-only, comma-separated: the realm roles a signed-out dev server acts as holding.
  const devRoles =
    process.env.NODE_ENV === 'development' && process.env.DEV_ROLES !== undefined
      ? process.env.DEV_ROLES.split(',').filter(Boolean)
      : undefined;
  return assemble(await loadCatalog(), {
    origin,
    isAdmin,
    username: session?.user?.username,
    roles: devRoles ?? session?.user?.roles,
  });
}
