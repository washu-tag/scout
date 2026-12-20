// One recipe per app: the logout call and the probe that the sign-out page
// (/_scout/signout, frame.ts) runs on the app's own host. Pure: reads no setting.

export const SIGN_OUT_VALUES = [
  'superset',
  'grafana',
  'temporal-ui',
  'open-webui',
  'xnat',
  'jupyterhub',
  'data-explorer',
  'report-viewer',
  'minio',
] as const;

export type SignOutValue = (typeof SIGN_OUT_VALUES)[number];

// The edge in front of the apps: oauth2-proxy (`on-prem`) or the AWS load balancer (`aws`).
export type Edge = 'on-prem' | 'aws';

// What the probe answers once the app no longer knows the user: a redirect
// (`fetch` with `redirect: 'manual'` gives type `opaqueredirect`) or a status.
export type SignedOutAnswer = 'redirect' | 401 | 440;

export interface Recipe {
  logout: { method: 'GET' | 'POST'; path: string };
  probe?: { path: string; signedOut: SignedOutAnswer };
  // The logout call deletes the host's load-balancer cookies, so the confirmation is the
  // load-balancer rule: /_scout/signout answers 200 before the call and a redirect after it.
  deletesLoadBalancerCookies: boolean;
}

function recipe(
  method: 'GET' | 'POST',
  path: string,
  probe?: Recipe['probe'],
  deletesLoadBalancerCookies = false,
): Recipe {
  return { logout: { method, path }, ...(probe ? { probe } : {}), deletesLoadBalancerCookies };
}

export function recipeFor(value: SignOutValue, edge: Edge): Recipe {
  switch (value) {
    case 'open-webui':
      return recipe('POST', '/api/v1/auths/signout', { path: '/api/v1/auths/', signedOut: 401 });
    case 'superset':
      // Superset's logout on AWS also deletes the host's load-balancer cookies.
      return edge === 'aws'
        ? recipe('GET', '/logout/', undefined, true)
        : recipe('GET', '/logout/', { path: '/superset/welcome/', signedOut: 'redirect' });
    case 'grafana':
      return recipe('GET', '/logout', { path: '/', signedOut: 'redirect' });
    case 'temporal-ui':
      // No probe: the confirmation is the answered logout call plus the removed
      // `localStorage` (Temporal UI's stored login, key `AuthUser`).
      return recipe('GET', '/auth/logout');
    case 'xnat':
      return recipe('GET', '/app/action/LogoutUser', {
        path: '/app/template/Index.vm',
        signedOut: 'redirect',
      });
    case 'jupyterhub':
      return recipe('GET', '/hub/logout', { path: '/hub/home', signedOut: 'redirect' });
    case 'data-explorer':
      return recipe('POST', '/auth/logout', { path: '/api/me', signedOut: 440 });
    case 'report-viewer':
      return recipe('POST', '/_scout/expire-edge', undefined, true);
    case 'minio':
      return recipe('POST', '/api/v1/logout', { path: '/api/v1/session', signedOut: 401 });
  }
}

// A Notebooks user server, on the origin and under the prefix (`/user/<name>/`) it reported.
export function userServerRecipe(prefix: string): Recipe {
  return recipe('GET', `${prefix}logout`, { path: `${prefix}tree`, signedOut: 'redirect' });
}
