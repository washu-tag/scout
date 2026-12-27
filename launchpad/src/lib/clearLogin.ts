import { createHash } from 'node:crypto';
import { domainToASCII } from 'node:url';

export interface JupyterHub {
  host: string;
  basePath: string;
  // Each user's notebook server has a host of its own, <label>.<host>.
  userHosts: boolean;
}

// A login cookie of an app. The browser does not send one on a path of its own to the clear route.
interface AppCookie {
  host: string;
  name: string;
  path: string;
}

const COOKIE_NAME = /^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$/;
// A name the browser sent: visible ASCII without the separators of a Set-Cookie header.
const RECEIVED_NAME = /^[!-+\--:<>-~]+$/;
const HOSTNAME = /^[a-z0-9.-]+$/;
const ALB_COOKIES = [0, 1, 2, 3].map((shard) => `AWSELBAuthSessionCookie-${shard}`);

export function expiredAlbCookies(): string[] {
  return ALB_COOKIES.map((name) => expired(name, '/'));
}

export function cookieNames(header: string | null): string[] {
  const names = (header ?? '').split(';').map((pair) => pair.split('=')[0].trim());
  return [...new Set(names.filter((name) => RECEIVED_NAME.test(name)))];
}

export function isClearableHost(host: string, launchpadHost: string, unframed: string[]): boolean {
  const labels = host.endsWith(`.${launchpadHost}`) ? host.slice(0, -launchpadHost.length - 1) : '';
  return /^[a-z0-9-]+(\.[a-z0-9-]+)*$/.test(labels) && !unframed.includes(host);
}

// Python's urllib.parse.quote, which also escapes the characters encodeURIComponent keeps.
function quote(value: string): string {
  return encodeURIComponent(value).replace(
    /[!'()*]/g,
    (char) => `%${char.charCodeAt(0).toString(16).toUpperCase()}`,
  );
}

export function jupyterCookieName(username: string): string {
  return `jupyterhub-user-${quote(username.toLowerCase()).replaceAll('%2F', '/')}`;
}

function jupyterUserPath(username: string): string {
  return quote(username.toLowerCase()).replaceAll('%40', '@');
}

// JupyterHub's default subdomain_hook_idna.
export function jupyterUserLabel(username: string): string {
  const name = username.toLowerCase();
  if (/^(?!\d+$)(?!-)(?!.*--)[a-z0-9-]{1,63}(?<!-)$/.test(name)) return name;
  if (!/\.|^-|-$|--/.test(name) && /[^ -~]/.test(name)) {
    const ascii = domainToASCII(name);
    if (/^xn--[a-z0-9-]{1,59}$/.test(ascii)) return ascii;
  }
  const safe = name.replace(/[^a-z0-9]/g, '').slice(0, 8) || 'x';
  return `u-${safe}--${createHash('sha256').update(name).digest('hex').slice(0, 7)}`;
}

export function jupyterUserHost(hub: JupyterHub, username: string): string {
  return hub.userHosts ? `${jupyterUserLabel(username)}.${hub.host}` : hub.host;
}

function expired(name: string, path: string, domain?: string): string {
  return `${name}=; Path=${path}; ${domain ? `Domain=${domain}; ` : ''}Max-Age=0; Secure; HttpOnly`;
}

// The Set-Cookie headers that clear an app host's login. A cookie the browser does not send
// here, because it belongs to a path, is named: JupyterHub's and `named`.
export function expiredCookies(
  host: string,
  received: string[],
  hubs: JupyterHub[],
  username?: string,
  named: AppCookie[] = [],
): string[] {
  const cookies = [
    ...received.flatMap((name) => [expired(name, '/'), expired(name, '/', host)]),
    ...expiredAlbCookies(),
    ...named.filter((cookie) => cookie.host === host).map(({ name, path }) => expired(name, path)),
  ];
  for (const hub of hubs) {
    const base = hub.basePath.replace(/\/+$/, '');
    if (host === hub.host) {
      cookies.push(
        expired('jupyterhub-hub-login', `${base}/hub/`),
        expired('jupyterhub-hub-login', `${base}/hub/`, hub.host),
        expired('_xsrf', `${base}/hub/`),
        expired('jupyterhub-session-id', `${base}/`, hub.userHosts ? hub.host : undefined),
      );
    }
    if (username && host === jupyterUserHost(hub, username)) {
      const path = `${base}/user/${jupyterUserPath(username)}/`;
      const name = jupyterCookieName(username);
      if (COOKIE_NAME.test(name)) cookies.push(expired(name, path));
      cookies.push(expired('_xsrf', path));
    }
  }
  return cookies;
}

// A login cookie that still arrives after a clear was set for a domain above the host, which an
// answer of the host does not name.
export function receivedLogin(host: string, received: string[], named: AppCookie[]): boolean {
  return named.some((cookie) => cookie.host === host && received.includes(cookie.name));
}

function isPath(value: unknown): value is string {
  return typeof value === 'string' && /^\/[\w./-]*$/.test(value);
}

function isJupyterHub(value: unknown): value is JupyterHub {
  const hub = value as JupyterHub | null;
  return isHostname(hub?.host) && isPath(hub.basePath) && typeof hub.userHosts === 'boolean';
}

function isAppCookie(value: unknown): value is AppCookie {
  const cookie = value as AppCookie | null;
  return (
    isHostname(cookie?.host) &&
    typeof cookie.name === 'string' &&
    COOKIE_NAME.test(cookie.name) &&
    isPath(cookie.path)
  );
}

function isHostname(value: unknown): value is string {
  return typeof value === 'string' && HOSTNAME.test(value);
}

function listSetting<T>(name: string, setting: string | undefined, valid: (v: unknown) => v is T) {
  if (!setting) return [];
  let list: unknown;
  try {
    list = JSON.parse(setting);
  } catch {
    list = null;
  }
  if (!Array.isArray(list) || !list.every(valid)) throw new Error(`${name} is not a valid list`);
  return list;
}

export function jupyterHubs(setting: string | undefined): JupyterHub[] {
  return listSetting('LAUNCHPAD_JUPYTER_HUBS', setting, isJupyterHub);
}

export function appCookies(setting: string | undefined): AppCookie[] {
  return listSetting('LAUNCHPAD_APP_COOKIES', setting, isAppCookie);
}

// Hosts to clear that no chip of the catalog names.
export function clearHosts(setting: string | undefined): string[] {
  return listSetting('LAUNCHPAD_CLEAR_HOSTS', setting, isHostname);
}
