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

async function answer<T>(res: Response): Promise<T> {
  if (endedSession(res.status)) {
    signIn();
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

/** A JSON body and how many seconds ago the server built it, from X-Index-Age. */
export async function getAged<T>(url: string): Promise<[T, number]> {
  const res = await fetch(url, {
    credentials: 'same-origin',
    headers: { accept: 'application/json' },
  });
  return [await answer<T>(res), Number(res.headers.get('x-index-age')) || 0];
}

export async function send<T>(method: string, url: string, body?: unknown): Promise<T> {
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
  );
}

export const uuid = (): string => crypto.randomUUID();
