import { getToken } from 'next-auth/jwt';
import { NextRequest, NextResponse } from 'next/server';
import { z } from 'zod';
import { freshAccessToken, REAUTH_REQUIRED } from '@/lib/keycloakToken';
import { mockServer, mockStop } from './mock';
import { UNKNOWN, type CodeServer } from './status';

const NO_STORE = { 'Cache-Control': 'no-store' };
const TIMEOUT_MS = 5_000;
// The service waits for the hub, which can take up to its slow_stop_timeout (10 s) to stop a server.
const STOP_TIMEOUT_MS = 35_000;

// The Jupyter server lifetime service's base URL, or `mock` (development only) for canned states.
export function jupyterServerLifetimeUrl(): string | undefined {
  const value = process.env.LAUNCHPAD_JUPYTER_SERVER_LIFETIME_URL?.trim();
  if (!value) return undefined;
  if (value === 'mock' || value.startsWith('mock:')) {
    return process.env.NODE_ENV === 'development' ? value : undefined;
  }
  return value.replace(/\/+$/, '');
}

export function codeServerControls(): boolean {
  return jupyterServerLifetimeUrl() !== undefined;
}

const nullableString = z
  .string()
  .nullish()
  .transform((value) => value ?? null);

const serverSchema = z.object({
  state: z.enum(['stopped', 'starting', 'running', 'stopping']),
  startedAt: nullableString,
  stopAt: nullableString,
  stopAfter: nullableString,
  profile: nullableString,
  size: nullableString,
  researchProjects: z
    .number()
    .int()
    .nonnegative()
    .nullish()
    .transform((value) => value ?? null),
  zone: nullableString,
  interface: nullableString,
});

function json(body: unknown, status = 200) {
  return NextResponse.json(body, { status, headers: NO_STORE });
}

const notFound = () => json({ error: 'Not found' }, 404);
const reauth = () => json({ error: 'session_expired' }, REAUTH_REQUIRED);
const unknown = (status: number) => json(UNKNOWN, status);

type Token = { token: string } | { response: NextResponse };

async function accessToken(req: NextRequest): Promise<Token> {
  const jwt = await getToken({ req });
  if (!jwt) return { response: reauth() };
  let token: string | null;
  try {
    token = await freshAccessToken(jwt);
  } catch (err) {
    console.warn('[code-server] token request failed', String(err));
    return { response: unknown(503) };
  }
  return token ? { token } : { response: reauth() };
}

async function callService(
  base: string,
  path: string,
  token: string,
  method: 'GET' | 'POST',
  timeoutMs = TIMEOUT_MS,
) {
  return fetch(`${base}${path}`, {
    method,
    headers: { Authorization: `Bearer ${token}`, Accept: 'application/json' },
    cache: 'no-store',
    signal: AbortSignal.timeout(timeoutMs),
  });
}

// The caller's own server. Anything wrong on the service's side answers "unknown", never an
// error the page has to handle; only a lost session answers REAUTH_REQUIRED.
export async function getServer(req: NextRequest): Promise<NextResponse> {
  const base = jupyterServerLifetimeUrl();
  if (!base) return notFound();
  if (base.startsWith('mock')) {
    const server = mockServer(base, req.nextUrl.searchParams.get('mock'));
    return json(server, server.state === 'unknown' ? 503 : 200);
  }

  const auth = await accessToken(req);
  if ('response' in auth) return auth.response;
  let upstream: Response;
  try {
    upstream = await callService(base, '/api/server', auth.token, 'GET');
  } catch (err) {
    console.warn('[code-server] Jupyter server lifetime service unreachable', String(err));
    return unknown(503);
  }
  if (!upstream.ok) {
    console.warn(`[code-server] Jupyter server lifetime service answered ${upstream.status}`);
    return unknown(502);
  }
  const parsed = serverSchema.safeParse(await upstream.json().catch(() => null));
  if (!parsed.success) {
    console.warn('[code-server] unexpected server lifetime response', parsed.error.message);
    return unknown(502);
  }
  return json(parsed.data satisfies CodeServer);
}

// Stops the caller's own server. JSON only, so another Scout origin can't post a form here.
export async function stopServer(req: NextRequest): Promise<NextResponse> {
  const base = jupyterServerLifetimeUrl();
  if (!base) return notFound();
  if (!req.headers.get('content-type')?.startsWith('application/json')) {
    return json({ error: 'unsupported_media_type' }, 415);
  }
  if (base.startsWith('mock')) return json(mockStop(), 202);

  const auth = await accessToken(req);
  if ('response' in auth) return auth.response;
  let upstream: Response;
  try {
    upstream = await callService(base, '/api/server/stop', auth.token, 'POST', STOP_TIMEOUT_MS);
  } catch (err) {
    console.warn('[code-server] Jupyter server lifetime service unreachable', String(err));
    return json({ error: 'unavailable' }, 503);
  }
  if (upstream.status === 202) return json({ state: 'stopping' }, 202);
  if (upstream.status === 404) return json({ state: 'stopped' });
  console.warn(`[code-server] stop answered ${upstream.status}`);
  return json({ error: 'unavailable' }, 502);
}
