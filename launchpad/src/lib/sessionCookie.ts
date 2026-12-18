import type { NextAuthOptions } from 'next-auth';
import type { NextRequest } from 'next/server';

export function sessionTokenName(
  options: NextAuthOptions,
  nextAuthUrl = process.env.NEXTAUTH_URL,
): string {
  const secure =
    options.useSecureCookies ??
    (nextAuthUrl ? !nextAuthUrl.startsWith('http') || nextAuthUrl.startsWith('https://') : false);
  return (
    options.cookies?.sessionToken?.name ?? `${secure ? '__Secure-' : ''}next-auth.session-token`
  );
}

function isSessionCookie(cookieName: string, name: string): boolean {
  return cookieName.startsWith(name) && /^(\.\d+)?$/.test(cookieName.slice(name.length));
}

// A deletion cookie, or one whose lifetime cannot be read, keeps its header as it is.
function withoutLifetime(header: string, name: string): string {
  const [pair, ...attributes] = header.split(';');
  if (!isSessionCookie(pair.slice(0, pair.indexOf('=')).trim(), name)) return header;
  const kept: string[] = [];
  for (const attribute of attributes) {
    const [key, value = ''] = attribute.split('=');
    const lower = key.trim().toLowerCase();
    if (lower === 'max-age') {
      if (!/^-?\d+$/.test(value.trim()) || Number(value) <= 0) return header;
    } else if (lower === 'expires') {
      const at = Date.parse(value);
      if (Number.isNaN(at) || at <= Date.now()) return header;
    } else {
      kept.push(attribute);
    }
  }
  return [pair, ...kept].join(';');
}

export function browserSessionCookies(response: Response, name: string): Response {
  const headers = response.headers.getSetCookie();
  const rewritten = headers.map((header) => withoutLifetime(header, name));
  if (rewritten.every((header, i) => header === headers[i])) return response;
  response.headers.delete('Set-Cookie');
  for (const header of rewritten) response.headers.append('Set-Cookie', header);
  return response;
}

export function withBrowserSessionCookie<Context>(
  handler: (req: NextRequest, context: Context) => Promise<Response>,
  options: NextAuthOptions,
) {
  return async (req: NextRequest, context: Context): Promise<Response> =>
    browserSessionCookies(await handler(req, context), sessionTokenName(options));
}
