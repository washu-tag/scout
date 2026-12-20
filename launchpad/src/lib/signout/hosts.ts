import { logDiagnostic } from '@/lib/catalog/load';
import { ID_RE } from '@/lib/catalog/schema';
import type { Catalog, Diagnostic } from '@/lib/catalog/types';
import { recipeFor, SIGN_OUT_VALUES, type Edge, type Recipe, type SignOutValue } from './recipes';

// One sign-out frame: the app host and the finished recipe, so the browser code never
// reads a setting or picks a recipe.
export interface SignOutHost {
  host: string;
  signOut: SignOutValue;
  recipe: Recipe;
}

const SETTING = 'SCOUT_SIGNOUT_HOSTS';

// Server only. The chart allows only `on-prem` and `aws`; unset means `on-prem`.
export function signOutEdge(): Edge {
  return process.env.SCOUT_SIGNOUT_EDGE === 'aws' ? 'aws' : 'on-prem';
}

function isSignOutValue(value: unknown): value is SignOutValue {
  return SIGN_OUT_VALUES.includes(value as SignOutValue);
}

function settingEntries(setting: string | undefined, diagnostics: Diagnostic[]) {
  if (!setting) return [];
  let parsed: unknown;
  try {
    parsed = JSON.parse(setting);
  } catch {
    parsed = undefined;
  }
  if (!Array.isArray(parsed)) {
    diagnostics.push({ source: SETTING, message: 'not a JSON list of {label, signOut}; ignored' });
    return [];
  }
  return parsed.flatMap((entry: unknown, index) => {
    const { label, signOut } = (entry ?? {}) as { label?: unknown; signOut?: unknown };
    const subject = typeof label === 'string' ? label : `${SETTING}[${index}]`;
    if (typeof label !== 'string' || !ID_RE.test(label)) {
      diagnostics.push({
        source: SETTING,
        subject,
        message: 'label must be a host label; no sign-out frame',
      });
      return [];
    }
    if (!isSignOutValue(signOut)) {
      diagnostics.push({
        source: SETTING,
        subject,
        message: 'unknown signOut value; no sign-out frame',
      });
      return [];
    }
    return [{ label, signOut }];
  });
}

// The host list: every enabled chip with a signOut value, whatever its audience, users and
// roles, then the entries of the setting auth.signOutHosts (env SCOUT_SIGNOUT_HOSTS). An
// unknown chip value never reaches here: catalog validation drops it with a diagnostic.
export function signOutHostList(
  catalog: Catalog,
  setting: string | undefined,
  edge: Edge,
  siteHost: string,
): { hosts: SignOutHost[]; diagnostics: Diagnostic[] } {
  const diagnostics: Diagnostic[] = [];
  const entries = [
    ...catalog.chips.flatMap((chip) =>
      chip.enabled && chip.signOut && chip.link.subdomain
        ? [{ label: chip.link.subdomain, signOut: chip.signOut }]
        : [],
    ),
    ...(catalog.signOutOnly ?? []),
    ...settingEntries(setting, diagnostics),
  ];
  const hosts: SignOutHost[] = [];
  for (const { label, signOut } of entries) {
    const host = `${label}.${siteHost}`;
    if (hosts.some((h) => h.host === host)) continue;
    hosts.push({ host, signOut, recipe: recipeFor(signOut, edge) });
  }
  return { hosts, diagnostics };
}

// SCOUT_SIGNOUT_HOSTS never changes in a running process: its problems are logged once.
let settingChecked = false;

// The shell layout's host list: the catalog, the setting and the edge of this server.
export function shellSignOutHosts(catalog: Catalog, siteHost: string): SignOutHost[] {
  const { hosts, diagnostics } = signOutHostList(
    catalog,
    process.env.SCOUT_SIGNOUT_HOSTS,
    signOutEdge(),
    siteHost,
  );
  if (!settingChecked) {
    settingChecked = true;
    diagnostics.forEach(logDiagnostic);
  }
  return hosts;
}
