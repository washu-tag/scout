import { unframedHosts } from './catalog/request';
import { appCookies, clearHosts, isClearableHost, jupyterHubs } from './clearLogin';

type Settings = Record<string, string | undefined>;

const TIME = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:\d{2})$/;

// Clear markers from before this time count as missing: apps may have been used since without a
// clear. NaN when the setting is not a time with its zone.
export function markersSince(setting: string | undefined): number {
  if (!setting) return 0;
  return TIME.test(setting) ? Date.parse(setting) : NaN;
}

const CHECKS: Record<string, (settings: Settings, now: number) => boolean> = {
  LAUNCHPAD_JUPYTER_HUBS: (s) => Boolean(jupyterHubs(s.LAUNCHPAD_JUPYTER_HUBS)),
  LAUNCHPAD_APP_COOKIES: (s) => Boolean(appCookies(s.LAUNCHPAD_APP_COOKIES)),
  LAUNCHPAD_CLEAR_MARKERS_SINCE: (s, now) => markersSince(s.LAUNCHPAD_CLEAR_MARKERS_SINCE) <= now,
  NEXTAUTH_URL: (s) => !isOn(s) || URL.canParse(s.NEXTAUTH_URL ?? ''),
  LAUNCHPAD_EDGE_USER_HEADER: (s) => !isOn(s) || Boolean(s.LAUNCHPAD_EDGE_USER_HEADER),
  LAUNCHPAD_CLEAR_HOSTS: (s) => {
    const launchpad = URL.parse(s.NEXTAUTH_URL ?? '');
    return clearHosts(s.LAUNCHPAD_CLEAR_HOSTS).every(
      (host) => !launchpad || isClearableHost(host, launchpad.hostname, unframedHosts()),
    );
  },
};

const isOn = (settings: Settings) => settings.LAUNCHPAD_CLEAR_APP_LOGINS === 'true';

// The name of the first setting that the launchpad cannot clear app logins with.
export function badClearSetting(settings: Settings, now: number): string | null {
  for (const [name, valid] of Object.entries(CHECKS)) {
    try {
      if (!valid(settings, now)) return name;
    } catch {
      return name;
    }
  }
  return null;
}

// Stops a server that would leave app logins behind, so that a rollout keeps the old pods.
export function exitOnBadClearSetting(settings: Settings): void {
  const name = badClearSetting(settings, Date.now());
  if (!name) return;
  console.error(`${name} is missing or not valid`);
  process.exit(1);
}
