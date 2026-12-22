import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { recipeFor, SIGN_OUT_VALUES, userServerRecipe, type Edge, type Recipe } from './recipes';

const LOAD_BALANCER_RULE: Recipe = {
  logout: { method: 'GET', path: '/logout/' },
  deletesLoadBalancerCookies: true,
};

describe('recipes', () => {
  it('recipe per value and mode', async (t) => {
    const rows: {
      id: string;
      value: (typeof SIGN_OUT_VALUES)[number];
      edge: Edge;
      recipe: Recipe;
    }[] = [
      {
        id: 'open-webui',
        value: 'open-webui',
        edge: 'on-prem',
        recipe: {
          logout: { method: 'POST', path: '/api/v1/auths/signout' },
          probe: { path: '/api/v1/auths/', signedOut: 401 },
          deletesLoadBalancerCookies: false,
        },
      },
      {
        id: 'superset on-prem',
        value: 'superset',
        edge: 'on-prem',
        recipe: {
          logout: { method: 'GET', path: '/logout/' },
          probe: { path: '/superset/welcome/', signedOut: 'redirect' },
          deletesLoadBalancerCookies: false,
        },
      },
      { id: 'superset aws', value: 'superset', edge: 'aws', recipe: LOAD_BALANCER_RULE },
      {
        id: 'grafana',
        value: 'grafana',
        edge: 'on-prem',
        recipe: {
          logout: { method: 'GET', path: '/logout' },
          probe: { path: '/', signedOut: 'redirect' },
          deletesLoadBalancerCookies: false,
        },
      },
      {
        id: 'temporal-ui has no probe',
        value: 'temporal-ui',
        edge: 'aws',
        recipe: {
          logout: { method: 'GET', path: '/auth/logout' },
          deletesLoadBalancerCookies: false,
        },
      },
      {
        id: 'xnat',
        value: 'xnat',
        edge: 'on-prem',
        recipe: {
          logout: { method: 'GET', path: '/app/action/LogoutUser' },
          probe: { path: '/app/template/Index.vm', signedOut: 'redirect' },
          deletesLoadBalancerCookies: false,
        },
      },
      {
        id: 'jupyterhub',
        value: 'jupyterhub',
        edge: 'on-prem',
        recipe: {
          logout: { method: 'GET', path: '/hub/logout' },
          probe: { path: '/hub/home', signedOut: 'redirect' },
          deletesLoadBalancerCookies: false,
        },
      },
      {
        id: 'data-explorer',
        value: 'data-explorer',
        edge: 'on-prem',
        recipe: {
          logout: { method: 'POST', path: '/auth/logout' },
          probe: { path: '/api/me', signedOut: 440 },
          deletesLoadBalancerCookies: false,
        },
      },
      {
        id: 'report-viewer on-prem is still the load-balancer rule',
        value: 'report-viewer',
        edge: 'on-prem',
        recipe: {
          logout: { method: 'POST', path: '/_scout/expire-edge' },
          deletesLoadBalancerCookies: true,
        },
      },
      {
        id: 'report-viewer aws',
        value: 'report-viewer',
        edge: 'aws',
        recipe: {
          logout: { method: 'POST', path: '/_scout/expire-edge' },
          deletesLoadBalancerCookies: true,
        },
      },
    ];
    for (const row of rows) {
      await t.test(row.id, () => assert.deepEqual(recipeFor(row.value, row.edge), row.recipe));
    }
    await t.test('every value has a recipe in both modes', () => {
      for (const value of SIGN_OUT_VALUES) {
        for (const edge of ['on-prem', 'aws'] as const) {
          assert.ok(recipeFor(value, edge).logout.path.startsWith('/'), `${value} ${edge}`);
        }
      }
    });
    await t.test('a user server logs out and probes under its own prefix', () =>
      assert.deepEqual(userServerRecipe('/user/ada/'), {
        logout: { method: 'GET', path: '/user/ada/logout' },
        probe: { path: '/user/ada/tree', signedOut: 'redirect' },
        deletesLoadBalancerCookies: false,
      }),
    );
  });

  it('lake recipe', () => {
    for (const edge of ['on-prem', 'aws'] as const) {
      assert.deepEqual(recipeFor('minio', edge), {
        logout: { method: 'POST', path: '/api/v1/logout' },
        probe: { path: '/api/v1/session', signedOut: 401 },
        deletesLoadBalancerCookies: false,
      });
    }
  });
});
