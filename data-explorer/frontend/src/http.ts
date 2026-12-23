/** What went wrong, as a message to show. */
export const errorText = (e: unknown) => (e instanceof Error ? e.message : String(e));

export class ApiError extends Error {
  constructor(
    readonly status: number,
    message: string,
  ) {
    super(message);
  }
}

/** 440: the app's own session ended. 401: Scout's sign-in at the ingress answered instead. */
export const endedSession = (status: number) => status === 440 || status === 401;

/** Sends the window to sign in, at most once a minute, so a sign-in that can't help never loops. */
export function signIn() {
  try {
    const last = +(sessionStorage.getItem('data-explorer-signin') ?? 0) || 0;
    if (Date.now() - last < 60000) return false;
    sessionStorage.setItem('data-explorer-signin', String(Date.now()));
  } catch {
    // Storage blocked.
  }
  window.location.href =
    '/auth/login?rd=' + encodeURIComponent(location.pathname + location.search);
  return true;
}

async function answer<T>(res: Response, quiet = false): Promise<T> {
  if (endedSession(res.status)) {
    if (!quiet) signIn();
    throw new ApiError(res.status, 'Your session ended. Reload to sign in again.');
  }
  let body: unknown = null;
  try {
    body = await res.json();
  } catch {
    // Not JSON.
  }
  if (!res.ok) {
    const detail = (body as { detail?: unknown } | null)?.detail;
    throw new ApiError(
      res.status,
      (typeof detail === 'string' && detail) || `Request failed (${res.status}).`,
    );
  }
  return body as T;
}

export async function getJson<T>(url: string): Promise<T> {
  return answer<T>(
    await fetch(url, { credentials: 'same-origin', headers: { accept: 'application/json' } }),
  );
}

/** Sends a write. A ``quiet`` one whose session ended fails without sending the window to sign
 in, for a caller that handles that itself. */
export async function send<T>(
  method: string,
  url: string,
  body?: unknown,
  { quiet = false }: { quiet?: boolean } = {},
): Promise<T> {
  return answer<T>(
    await fetch(url, {
      method,
      credentials: 'same-origin',
      headers:
        body === undefined
          ? { accept: 'application/json' }
          : { 'content-type': 'application/json', accept: 'application/json' },
      body: body === undefined ? undefined : JSON.stringify(body),
    }),
    quiet,
  );
}

export const uuid = (): string => crypto.randomUUID();
