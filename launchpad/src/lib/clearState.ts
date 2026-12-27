import { jupyterUserHost, type JupyterHub } from './clearLogin';

const REPEAT_MS = 120_000;
// JupyterHub's own cookie lifetime (cookie_max_age_days).
const PENDING_MS = 14 * 24 * 3600_000;
// Keeps the encrypted cookie under the browser's 4096 bytes.
const MARKER_BYTES = 2500;
// Clean hosts that the catalog does not name, opened through a link.
const MAX_OPENED = 20;
// The longest DNS name and the longest Keycloak username.
const HOST_LENGTH = 253;
const USER_LENGTH = 255;

export interface ClearTarget {
  host: string;
  // JupyterHub's login of one user.
  user?: string;
  storage: boolean;
  // A host the catalog does not name: it may be gone, so it gets one try.
  once?: true;
}

// Where the signed-in user's own notebooks are; no `host` when the user is not known.
export interface NotebookHost {
  hub: string;
  host?: string;
  user?: string;
}

interface PendingTarget {
  host: string;
  user: string;
  since: number;
}

// What this browser's app hosts may still hold, kept in an encrypted cookie.
export interface ClearMarker {
  v: 1;
  user: string;
  username?: string;
  clearedAt: number;
  // Hosts, without the Scout domain, whose storage holds only this user's data.
  clean: string[];
  pending: PendingTarget[];
}

export interface ClearContext {
  launchpadHost: string;
  // The hosts of the catalog and of the setting LAUNCHPAD_CLEAR_HOSTS.
  catalogHosts: string[];
  hubs: JupyterHub[];
  now: number;
}

export interface ClearState {
  state: 'off' | 'needed' | 'partial' | 'done';
  // Hosts whose app may open.
  clean: string[];
  targets: ClearTarget[];
  // Everything Sign out clears.
  all: ClearTarget[];
  // One entry for each JupyterHub that gives every user a host.
  notebooks: NotebookHost[];
}

export interface ClearReport {
  signin: boolean;
  full: boolean;
  cleared: ClearTarget[];
  failed: ClearTarget[];
}

const unique = (values: string[]) => [...new Set(values)];

function hostOf(label: string, context: ClearContext): string {
  return `${label}.${context.launchpadHost}`;
}

function labelOf(host: string, context: ClearContext): string {
  return host.slice(0, -context.launchpadHost.length - 1);
}

function siteHosts(context: ClearContext): string[] {
  return unique([...context.catalogHosts, ...context.hubs.map((hub) => hub.host)]);
}

function livePending(marker: ClearMarker | null, now: number): PendingTarget[] {
  return (marker?.pending ?? []).filter((target) => now - target.since < PENDING_MS);
}

export function clearState(
  marker: ClearMarker | null,
  user: string | undefined,
  signin: boolean,
  context: ClearContext,
  username?: string,
): ClearState {
  const same = Boolean(marker && user && marker.user === user);
  const known = (marker?.clean ?? []).map((label) => hostOf(label, context));
  const clean = same ? known : [];
  const pending = livePending(marker, context.now).map(({ host, user }) => ({
    host,
    user,
    storage: true,
  }));
  const site = siteHosts(context);
  const target = (host: string): ClearTarget => ({
    host,
    storage: !clean.includes(host),
    ...(site.includes(host) ? {} : { once: true }),
  });
  const last = marker?.username;
  const logins = last
    ? context.hubs.map((hub) => ({
        host: jupyterUserHost(hub, last),
        user: last,
        storage: !clean.includes(hub.host),
      }))
    : [];
  const opened = known.filter(
    (host) => !site.includes(host) && !logins.some((login) => login.host === host),
  );
  const all = [...[...site, ...opened].map(target), ...logins, ...pending];
  const notebooks = context.hubs
    .filter((hub) => hub.userHosts)
    .map((hub) => ({
      hub: hub.host,
      ...(username ? { host: jupyterUserHost(hub, username), user: username } : {}),
    }));

  const age = context.now - (marker?.clearedAt ?? 0);
  const recent = same && age >= 0 && age < REPEAT_MS;
  if (signin ? !recent : !same) return { state: 'needed', clean, targets: all, all, notebooks };
  const missing = context.catalogHosts.filter((host) => !clean.includes(host)).map(target);
  if (!signin && (missing.length > 0 || pending.length > 0)) {
    return { state: 'partial', clean, targets: [...missing, ...pending], all, notebooks };
  }
  return { state: 'done', clean, targets: [], all, notebooks };
}

const sameTarget = (a: { host: string; user?: string }, b: { host: string; user?: string }) =>
  a.host === b.host && a.user === b.user;

// The marker after a clear. `other-user`: a partial clear belongs to the marker of its own user.
// `too-large`: it would not fit into a cookie.
export function markerAfterClear(
  marker: ClearMarker | null,
  user: string,
  username: string | undefined,
  report: ClearReport,
  context: ClearContext,
): ClearMarker | 'other-user' | 'too-large' {
  const same = marker?.user === user;
  if (!report.full && !same) return 'other-user';
  const own = username ?? (same ? marker.username : undefined);
  const isOwn = (target: ClearTarget) => target.user === undefined || target.user === own;
  const site = siteHosts(context).map((host) => labelOf(host, context));
  const stored = report.cleared
    .filter((target) => target.storage && isOwn(target))
    .map((target) => labelOf(target.host, context));
  const lost = report.failed
    .filter(isOwn)
    .map((target) => labelOf(target.host, context))
    .filter((label) => !site.includes(label));
  const clean = unique([...(same ? marker.clean : []), ...stored]).filter(
    (label) => !lost.includes(label),
  );
  const opened = clean.filter((label) => !site.includes(label));
  const oldest = opened.slice(0, Math.max(0, opened.length - MAX_OPENED));
  const kept = livePending(marker, context.now);
  const last = marker?.username;
  const logins =
    last && last !== own
      ? context.hubs.map((hub) => ({ host: jupyterUserHost(hub, last), user: last }))
      : [];
  const added = logins
    .filter(
      (login) =>
        report.failed.some((target) => sameTarget(target, login)) &&
        !kept.some((old) => sameTarget(old, login)),
    )
    .map((login) => ({ ...login, since: context.now }));
  return trimmed(
    {
      v: 1,
      user,
      ...(own ? { username: own } : {}),
      clearedAt: report.full ? context.now : marker!.clearedAt,
      clean: clean.filter((label) => !oldest.includes(label)),
      pending: [...kept, ...added].filter(
        (target) => !report.cleared.some((cleared) => sameTarget(cleared, target)),
      ),
    },
    site,
  );
}

function trimmed(marker: ClearMarker, site: string[]): ClearMarker | 'too-large' {
  const result = { ...marker, clean: [...marker.clean], pending: [...marker.pending] };
  let dropped = 0;
  while (Buffer.byteLength(JSON.stringify(result)) > MARKER_BYTES) {
    const opened = result.clean.findIndex((label) => !site.includes(label));
    if (opened >= 0) result.clean.splice(opened, 1);
    else if (result.pending.length > 0) result.pending.shift();
    else return 'too-large';
    dropped += 1;
  }
  if (dropped > 0) console.warn(`clear marker too long: ${dropped} entries dropped`);
  return result;
}

function parseTargets(value: unknown[], clearable: (host: string) => boolean): ClearTarget[] {
  return value.flatMap((entry) => {
    const { host, user, storage } = (entry ?? {}) as Record<string, unknown>;
    if (typeof host !== 'string' || host.length > HOST_LENGTH || !clearable(host)) return [];
    if (typeof user === 'string' && user.length > USER_LENGTH) return [];
    return [{ host, ...(typeof user === 'string' ? { user } : {}), storage: storage === true }];
  });
}

export function parseReport(
  body: unknown,
  clearable: (host: string) => boolean,
  marker: ClearMarker | null,
  context: ClearContext,
): ClearReport | null {
  const { signin, full, cleared, failed } = (body ?? {}) as Record<string, unknown>;
  if (typeof signin !== 'boolean' || typeof full !== 'boolean') return null;
  if (!Array.isArray(cleared) || !Array.isArray(failed)) return null;
  const most = clearState(marker, undefined, true, context).all.length + MAX_OPENED;
  if (cleared.length + failed.length > most) return null;
  return {
    signin,
    full,
    cleared: parseTargets(cleared, clearable),
    failed: parseTargets(failed, clearable),
  };
}
