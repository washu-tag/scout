import assert from 'node:assert/strict';
import { readdirSync, readFileSync } from 'node:fs';
import path from 'node:path';
import { before, describe, it } from 'node:test';
import { NextRequest } from 'next/server';
import { parseAllDocuments } from 'yaml';
import { launchpadOrigin, signoutPageHtml } from './page';

const ORIGIN = 'https://scout.test';
const PAGE_CSP =
  "default-src 'none'; script-src https://scout.test; connect-src 'self'; frame-ancestors https://scout.test";
const EDGE_AWS = path.join(__dirname, '../../../../deploy/base/edge-aws');

type Get = (req: NextRequest) => Promise<Response>;
let page: Get;
let script: Get;

before(async () => {
  process.env.NEXTAUTH_URL = ORIGIN;
  page = (await import('@/app/%5Fscout/signout/route')).GET;
  script = (await import('@/app/%5Fscout/signout.js/route')).GET;
});

function annotations(file: string): Record<string, string>[] {
  return parseAllDocuments(readFileSync(file, 'utf8')).map(
    (doc) => (doc.toJSON()?.metadata?.annotations ?? {}) as Record<string, string>,
  );
}

describe('sign-out page', () => {
  it('the launchpad origin comes from NEXTAUTH_URL, never the request', () => {
    assert.equal(launchpadOrigin(), ORIGIN);
    delete process.env.NEXTAUTH_URL;
    try {
      assert.equal(launchpadOrigin(), 'https://localhost');
    } finally {
      process.env.NEXTAUTH_URL = ORIGIN;
    }
  });

  it('one page under 1024 characters with a 200-character host', () => {
    const host = `${'a'.repeat(63)}.${'b'.repeat(63)}.${'c'.repeat(63)}.examples`;
    assert.equal(host.length, 200);
    const html = signoutPageHtml(host);
    assert.ok(html.length <= 1024, `${html.length} characters`);
    // safe: `html` is built from this test's own host and is never served
    // nosemgrep: javascript.lang.security.audit.unknown-value-with-script-tag.unknown-value-with-script-tag
    assert.ok(html.includes(`<script src="https://${host}/_scout/signout.js"></script>`));
    assert.equal(signoutPageHtml('scout.test'), signoutPageHtml('scout.test'));
  });

  it('serving headers', async (t) => {
    for (const host of ['scout.test', 'grafana.scout.test']) {
      await t.test(`page, request host ${host}`, async () => {
        const res = await page(
          new NextRequest(`https://${host}/_scout/signout`, {
            headers: { 'x-forwarded-host': host },
          }),
        );
        assert.equal(res.status, 200);
        assert.equal(res.headers.get('cache-control'), 'no-store');
        assert.equal(res.headers.get('content-type'), 'text/html; charset=utf-8');
        assert.equal(res.headers.get('content-security-policy'), PAGE_CSP);
        assert.equal(res.headers.get('x-frame-options'), null);
        assert.equal(await res.text(), signoutPageHtml('scout.test'));
      });
    }
    await t.test('script', async () => {
      const res = await script(new NextRequest(`${ORIGIN}/_scout/signout.js`));
      assert.equal(res.status, 200);
      assert.equal(res.headers.get('cache-control'), 'no-store');
      assert.equal(res.headers.get('content-type'), 'text/javascript; charset=utf-8');
      assert.match(await res.text(), /scout:signout-ready/);
    });
    await t.test('next.config sends X-Frame-Options everywhere but /_scout/', async () => {
      const { pathToRegexp } = await import('next/dist/compiled/path-to-regexp' as string);
      const config = (await import('../../../next.config')).default;
      const rules = await config.headers!();
      const frameOptions = (p: string) =>
        rules
          .filter((rule) => pathToRegexp(rule.source).test(p))
          .flatMap((rule) => rule.headers)
          .filter((h) => h.key === 'X-Frame-Options');
      for (const p of ['/', '/app/grafana', '/api/signout', '/_scoutish']) {
        assert.equal(frameOptions(p).length, 1, p);
      }
      for (const p of ['/_scout/signout', '/_scout/signout.js']) {
        assert.equal(frameOptions(p).length, 0, p);
      }
      for (const p of ['/', '/_scout/signout']) {
        const all = rules
          .filter((rule) => pathToRegexp(rule.source).test(p))
          .flatMap((r) => r.headers);
        assert.ok(
          all.some((h) => h.key === 'Strict-Transport-Security'),
          p,
        );
      }
    });
  });

  it('no-store on proxy pages and sign-out routes', async () => {
    const { proxy, config } = await import('@/proxy');
    const res = proxy(
      new NextRequest(`${ORIGIN}/app/grafana`, { headers: { host: 'scout.test' } }),
    );
    assert.equal(res.headers.get('cache-control'), 'no-store');
    const matcher = new RegExp(`^${config.matcher[0].source}$`);
    assert.ok(matcher.test('/app/grafana'));
    assert.ok(!matcher.test('/_scout/signout'));
    assert.ok(!matcher.test('/_scout/signout.js'));
  });

  it('AWS rules carry the page', () => {
    const files = [
      path.join(EDGE_AWS, 'superset-ingress.yaml'),
      path.join(EDGE_AWS, 'temporal-ingress.yaml'),
      ...readdirSync(path.join(EDGE_AWS, 'signout-rules'))
        .filter((name) => name.endsWith('.yaml'))
        .map((name) => path.join(EDGE_AWS, 'signout-rules', name)),
    ];
    assert.ok(files.length >= 3);
    for (const file of files) {
      const actions = annotations(file)
        .map((a) => a['alb.ingress.kubernetes.io/actions.scout-signout'])
        .filter(Boolean);
      assert.equal(actions.length, 1, file);
      const action = JSON.parse(actions[0]);
      assert.equal(action.type, 'fixed-response', file);
      assert.equal(action.fixedResponseConfig.contentType, 'text/html', file);
      assert.equal(
        action.fixedResponseConfig.messageBody,
        signoutPageHtml('${server_hostname}'),
        file,
      );
    }
  });
});
