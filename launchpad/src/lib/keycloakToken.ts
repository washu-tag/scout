import type { JWT } from 'next-auth/jwt';
import { KEYCLOAK_LOGOUT_MS } from '@/lib/signout/timings';

// Login Time-out, not 401: the shared `oauth2-proxy-error` Traefik middleware
// rewrites every upstream 401 into the oauth2-proxy sign-in page, which would
// swallow this "re-authenticate me" signal before the launchpad UI sees it.
export const REAUTH_REQUIRED = 440;

export function tokenRequest(path: string, params: Record<string, string>, signal?: AbortSignal) {
  return fetch(`${process.env.KEYCLOAK_ISSUER}/protocol/openid-connect/${path}`, {
    method: 'POST',
    signal,
    headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
    body: new URLSearchParams({
      client_id: process.env.KEYCLOAK_CLIENT_ID ?? '',
      client_secret: process.env.KEYCLOAK_CLIENT_SECRET ?? '',
      ...params,
    }),
  });
}

// Mint a fresh access token from the refresh token. The session cookie holds
// only the refresh token (not the access token) to keep it small enough that
// the browser/proxy doesn't drop it (see auth.ts), so there's nothing to cache.
// Refresh-token rotation is off in the realm, so the refresh token stays
// reusable for the SSO session.
export async function freshAccessToken(jwt: JWT): Promise<string | null> {
  if (!jwt.refreshToken) {
    return null;
  }
  const res = await tokenRequest('token', {
    grant_type: 'refresh_token',
    refresh_token: jwt.refreshToken,
  });
  if (!res.ok) {
    // Almost always because the SSO session it belonged to is gone (Keycloak
    // redeploy, a logout elsewhere, or idle/max timeout).
    console.warn(`refresh-token grant failed (${res.status}) — SSO session likely expired`);
    return null;
  }
  const data = (await res.json()) as { access_token?: string };
  return data.access_token ?? null;
}

// Whether the SSO session behind the refresh token is still alive, or null when Keycloak
// didn't answer (restarting, unreachable). Introspection rather than a refresh grant, so a
// periodic check doesn't reset Keycloak's idle timeout.
export async function ssoSessionActive(jwt: JWT): Promise<boolean | null> {
  if (!jwt.refreshToken) {
    return false;
  }
  let res: Response;
  try {
    res = await tokenRequest('token/introspect', {
      token: jwt.refreshToken,
      token_type_hint: 'refresh_token',
    });
  } catch {
    return null;
  }
  if (!res.ok) {
    return null;
  }
  const data = (await res.json()) as { active?: boolean };
  return data.active === true;
}

export type KeycloakLogout = 'ended' | 'not-ended' | 'no-login';

// Ends the Keycloak login (the SSO session) behind the refresh token: `ended` for a 2xx
// answer; `not-ended` for any other status, a network error or no answer within `ms`;
// `no-login` without a refresh token. Never throws.
export async function endKeycloakLogin(
  refreshToken: string | undefined,
  ms = KEYCLOAK_LOGOUT_MS,
): Promise<{ result: KeycloakLogout; status?: number }> {
  if (!refreshToken) return { result: 'no-login', status: undefined };
  try {
    const res = await tokenRequest(
      'logout',
      { refresh_token: refreshToken },
      AbortSignal.timeout(ms),
    );
    return { result: res.ok ? 'ended' : 'not-ended', status: res.status };
  } catch {
    return { result: 'not-ended', status: undefined };
  }
}
