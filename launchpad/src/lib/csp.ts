const HOSTNAME = /^[a-z0-9.-]+$/i;

// The launchpad's Content-Security-Policy: a page script runs only with this
// response's nonce (Next.js attaches it to its own), and scripts those load inherit
// that trust ('strict-dynamic'); only Scout's subdomains may be framed. Development
// also allows eval and the dev server's WebSocket.
export function contentSecurityPolicy({
  nonce,
  host,
  dev,
  clearsAppLogins = false,
}: {
  nonce: string;
  host: string;
  dev: boolean;
  clearsAppLogins?: boolean;
}): string {
  const hostname = host.split(':')[0];
  const subdomains = HOSTNAME.test(hostname) ? `https://*.${hostname}` : null;
  return [
    "default-src 'self'",
    `script-src 'self' 'nonce-${nonce}' 'strict-dynamic'${dev ? " 'unsafe-eval'" : ''}`,
    "style-src 'self' 'unsafe-inline'",
    "img-src 'self' data: blob:",
    "font-src 'self'",
    `connect-src 'self'${dev ? ' ws:' : ''}${clearsAppLogins && subdomains ? ` ${subdomains}` : ''}`,
    `frame-src ${subdomains ?? "'none'"}`,
    "object-src 'none'",
    "base-uri 'self'",
    "form-action 'self'",
    "frame-ancestors 'none'",
    ...(dev ? [] : ['upgrade-insecure-requests']),
  ].join('; ');
}
