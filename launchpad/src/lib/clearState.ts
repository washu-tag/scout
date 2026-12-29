import { jupyterUserHost, type JupyterHub } from './clearLogin';

// Keeps the encrypted cookie under the browser's 4096 bytes.
const MARKER_BYTES = 2500;
// Clean hosts that the catalog does not name, opened through a link.
const MAX_OPENED = 20;

// What this browser's app hosts may still hold, kept in an encrypted cookie.
export interface ClearMarker {
  v: 1;
  user: string;
  username?: string;
  clearedAt: number;
  // Hosts, without the Scout domain, whose storage holds only this user's data.
  clean: string[];
}

export interface ClearContext {
  launchpadHost: string;
  catalogHosts: string[];
  hubs: JupyterHub[];
  now: number;
}

export interface ClearState {
  state: 'off' | 'clear' | 'done';
  // A clear at a change of user: of every target, with no app open in any tab.
  full: boolean;
  // Hosts whose app may open.
  clean: string[];
  targets: string[];
}

export interface ClearReport {
  full: boolean;
  cleared: string[];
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

// What a change of user clears: the site's hosts, the hosts outside the catalog that the earlier
// user opened, and the notebook hosts of the earlier and of the new user.
function fullTargets(
  marker: ClearMarker | null,
  username: string | undefined,
  context: ClearContext,
): string[] {
  const opened = (marker?.clean ?? []).map((label) => hostOf(label, context));
  const names = [marker?.username, username].filter((name) => name !== undefined);
  const notebooks = names.flatMap((name) => context.hubs.map((hub) => jupyterUserHost(hub, name)));
  return unique([...siteHosts(context), ...opened, ...notebooks]);
}

export function clearState(
  marker: ClearMarker | null,
  user: string,
  context: ClearContext,
  username?: string,
): ClearState {
  if (marker?.user !== user) {
    const targets = fullTargets(marker, username, context);
    return { state: 'clear', full: true, clean: [], targets };
  }
  const clean = marker.clean.map((label) => hostOf(label, context));
  const targets = siteHosts(context).filter((host) => !clean.includes(host));
  return { state: targets.length > 0 ? 'clear' : 'done', full: false, clean, targets };
}

// The marker after a clear. `other-user`: a partial clear belongs to the marker of its own user.
// `incomplete`: a full clear leaves out a host. `too-large`: it would not fit into a cookie.
export function markerAfterClear(
  marker: ClearMarker | null,
  user: string,
  username: string | undefined,
  report: ClearReport,
  context: ClearContext,
): ClearMarker | 'other-user' | 'incomplete' | 'too-large' {
  const same = marker?.user === user;
  if (!report.full && !same) return 'other-user';
  const covered = (host: string) => report.cleared.includes(host);
  if (report.full && !fullTargets(marker, username, context).every(covered)) return 'incomplete';
  const own = username ?? (same ? marker.username : undefined);
  const site = siteHosts(context).map((host) => labelOf(host, context));
  const stored = report.cleared.map((host) => labelOf(host, context));
  const clean = unique([...(same ? marker.clean : []), ...stored]);
  const opened = clean.filter((label) => !site.includes(label));
  const oldest = opened.slice(0, Math.max(0, opened.length - MAX_OPENED));
  return trimmed(
    {
      v: 1,
      user,
      ...(own ? { username: own } : {}),
      clearedAt: report.full ? context.now : marker!.clearedAt,
      clean: clean.filter((label) => !oldest.includes(label)),
    },
    site,
  );
}

function trimmed(marker: ClearMarker, site: string[]): ClearMarker | 'too-large' {
  const result = { ...marker, clean: [...marker.clean] };
  let dropped = 0;
  while (Buffer.byteLength(JSON.stringify(result)) > MARKER_BYTES) {
    const opened = result.clean.findIndex((label) => !site.includes(label));
    if (opened >= 0) result.clean.splice(opened, 1);
    else return 'too-large';
    dropped += 1;
  }
  if (dropped > 0) console.warn(`clear marker too long: ${dropped} entries dropped`);
  return result;
}

export function parseReport(
  body: unknown,
  clearable: (host: string) => boolean,
): ClearReport | null {
  const { full, cleared } = (body ?? {}) as Record<string, unknown>;
  if (typeof full !== 'boolean' || !Array.isArray(cleared)) return null;
  const hosts = cleared.filter(
    (host): host is string => typeof host === 'string' && clearable(host),
  );
  return { full, cleared: hosts };
}
