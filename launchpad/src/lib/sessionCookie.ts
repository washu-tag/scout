import type { NextRequest } from 'next/server';

export const SESSION_TOKEN = /^(__Secure-)?next-auth\.session-token(\.\d+)?$/;

// A deletion cookie, or one whose lifetime cannot be read, keeps its header as it is.
function withoutLifetime(header: string): string {
  const [pair, ...attributes] = header.split(';');
  if (!SESSION_TOKEN.test(pair.slice(0, pair.indexOf('=')).trim())) return header;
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

export function browserSessionCookies(response: Response): Response {
  const headers = response.headers.getSetCookie();
  const rewritten = headers.map(withoutLifetime);
  if (rewritten.every((header, i) => header === headers[i])) return response;
  response.headers.delete('Set-Cookie');
  for (const header of rewritten) response.headers.append('Set-Cookie', header);
  return response;
}

export function withBrowserSessionCookie<Context>(
  handler: (req: NextRequest, context: Context) => Promise<Response>,
) {
  return async (req: NextRequest, context: Context): Promise<Response> =>
    browserSessionCookies(await handler(req, context));
}
