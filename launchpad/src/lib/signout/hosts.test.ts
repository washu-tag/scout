import assert from 'node:assert/strict';
import { afterEach, describe, it } from 'node:test';
import type { Catalog, Chip } from '@/lib/catalog/types';
import { recipeFor } from './recipes';
import { signOutEdge, signOutHostList } from './hosts';

const SITE = 'scout.test';

function chip(overrides: Partial<Chip>): Chip {
  return {
    id: 'demo',
    title: 'Demo',
    description: '',
    icon: 'app',
    tone: 'slate',
    link: { subdomain: 'demo' },
    newTab: false,
    sandbox: false,
    crossOriginClipboard: false,
    group: 'apps',
    weight: 0,
    audience: 'user',
    enabled: true,
    source: 'test/apps.yaml',
    ...overrides,
  } as Chip;
}

const catalog = (chips: Chip[]): Catalog => ({ chips, groups: [], diagnostics: [] });

describe('signOutHostList', () => {
  it('host list and diagnostics', async (t) => {
    await t.test('enabled chips with a value, whatever audience and roles', () => {
      const { hosts, diagnostics } = signOutHostList(
        catalog([
          chip({ id: 'grafana', link: { subdomain: 'grafana' }, signOut: 'grafana' }),
          chip({
            id: 'xnat',
            link: { subdomain: 'xnat' },
            signOut: 'xnat',
            audience: 'admin',
            roles: ['xnat-admin'],
            users: ['ada'],
          }),
          chip({ id: 'off', link: { subdomain: 'off' }, signOut: 'superset', enabled: false }),
          chip({ id: 'plain', link: { subdomain: 'plain' } }),
          chip({ id: 'twin', link: { subdomain: 'grafana', path: '/d' }, signOut: 'grafana' }),
        ]),
        undefined,
        'on-prem',
        SITE,
      );
      assert.deepEqual(hosts, [
        { host: 'grafana.scout.test', signOut: 'grafana', recipe: recipeFor('grafana', 'on-prem') },
        { host: 'xnat.scout.test', signOut: 'xnat', recipe: recipeFor('xnat', 'on-prem') },
      ]);
      assert.deepEqual(diagnostics, []);
    });
    await t.test('SCOUT_SIGNOUT_HOSTS entries are added', () => {
      const { hosts } = signOutHostList(
        catalog([]),
        JSON.stringify([{ label: 'reports', signOut: 'report-viewer' }]),
        'aws',
        SITE,
      );
      assert.deepEqual(hosts, [
        {
          host: 'reports.scout.test',
          signOut: 'report-viewer',
          recipe: recipeFor('report-viewer', 'aws'),
        },
      ]);
    });
    await t.test('an unknown value or a bad entry gives a diagnostic and no frame', () => {
      const { hosts, diagnostics } = signOutHostList(
        catalog([]),
        JSON.stringify([
          { label: 'mystery', signOut: 'mystery-app' },
          { label: 'Not A Label', signOut: 'grafana' },
          'grafana',
        ]),
        'on-prem',
        SITE,
      );
      assert.deepEqual(hosts, []);
      assert.deepEqual(
        diagnostics.map((d) => d.subject),
        ['mystery', 'Not A Label', 'SCOUT_SIGNOUT_HOSTS[2]'],
      );
      assert.ok(diagnostics.every((d) => d.source === 'SCOUT_SIGNOUT_HOSTS'));
    });
    await t.test('a setting that is not a JSON list gives one diagnostic', () => {
      for (const setting of ['{', '{"label":"x"}']) {
        const { hosts, diagnostics } = signOutHostList(catalog([]), setting, 'on-prem', SITE);
        assert.deepEqual(hosts, []);
        assert.equal(diagnostics.length, 1);
      }
    });
    await t.test('an empty setting adds nothing', () => {
      assert.deepEqual(signOutHostList(catalog([]), '', 'on-prem', SITE), {
        hosts: [],
        diagnostics: [],
      });
    });
  });

  it('report viewer only through signOutHosts', () => {
    const chips = catalog([chip({ id: 'reports', link: { subdomain: 'reports' } })]);
    assert.deepEqual(signOutHostList(chips, undefined, 'on-prem', SITE).hosts, []);
    assert.deepEqual(
      signOutHostList(
        chips,
        '[{"label":"reports","signOut":"report-viewer"}]',
        'aws',
        SITE,
      ).hosts.map((h) => h.host),
      ['reports.scout.test'],
    );
  });
});

describe('signOutEdge', () => {
  const saved = process.env.SCOUT_SIGNOUT_EDGE;
  afterEach(() => {
    if (saved === undefined) delete process.env.SCOUT_SIGNOUT_EDGE;
    else process.env.SCOUT_SIGNOUT_EDGE = saved;
  });

  it('superset recipe by edge', () => {
    const superset = catalog([
      chip({ id: 'superset', link: { subdomain: 'superset' }, signOut: 'superset' }),
    ]);
    process.env.SCOUT_SIGNOUT_EDGE = 'aws';
    const aws = signOutHostList(superset, undefined, signOutEdge(), SITE).hosts[0].recipe;
    assert.equal(aws.deletesLoadBalancerCookies, true);
    assert.equal(aws.probe, undefined);
    delete process.env.SCOUT_SIGNOUT_EDGE;
    const onPrem = signOutHostList(superset, undefined, signOutEdge(), SITE).hosts[0].recipe;
    assert.equal(onPrem.deletesLoadBalancerCookies, false);
    assert.deepEqual(onPrem.probe, { path: '/superset/welcome/', signedOut: 'redirect' });
  });
});
