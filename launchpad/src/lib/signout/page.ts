import { startSignoutFrame } from './frame';

// The launchpad's own host, from NEXTAUTH_URL. Never the request's Host: on-prem the
// sign-out page is requested on an app host.
export function launchpadOrigin(): string {
  return new URL(process.env.NEXTAUTH_URL ?? 'https://localhost').origin;
}

export function launchpadHost(): string {
  return new URL(launchpadOrigin()).host;
}

// The same page on every host and mode, at most 1,024 characters (the AWS load balancer's
// limit for a fixed response). The AWS rules in deploy/base/edge-aws/ carry it with the
// host `${server_hostname}`.
export function signoutPageHtml(host: string): string {
  return `<!DOCTYPE html><html><head><meta charset="utf-8"><title>Signing out</title><script src="https://${host}/_scout/signout.js"></script></head><body></body></html>`;
}

export function signoutPageHeaders(host: string): HeadersInit {
  return {
    'Content-Type': 'text/html; charset=utf-8',
    'Cache-Control': 'no-store',
    'Content-Security-Policy': `default-src 'none'; script-src https://${host}; connect-src 'self'; frame-ancestors https://${host}`,
  };
}

const SCRIPT = `(${startSignoutFrame.toString()})(window);\n`;

export function signoutScript(): string {
  return SCRIPT;
}
