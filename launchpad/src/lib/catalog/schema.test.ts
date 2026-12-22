import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import {
  CATALOG_API_VERSION,
  CATALOG_API_VERSION_V1ALPHA2,
  CATALOG_API_VERSION_V1ALPHA3,
  CATALOG_KIND,
  parseCatalogText,
  validateDocument,
} from './schema';

const SOURCE = 'test/apps.yaml';

function doc(overrides: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    apiVersion: CATALOG_API_VERSION,
    kind: CATALOG_KIND,
    chips: [],
    groups: [],
    ...overrides,
  };
}

function chip(overrides: Record<string, unknown> = {}): Record<string, unknown> {
  return { id: 'demo', title: 'Demo', link: { subdomain: 'demo' }, ...overrides };
}

describe('validateDocument', () => {
  it('signOut field', async (t) => {
    await t.test('on a subdomain chip', () => {
      const result = validateDocument(doc({ chips: [chip({ signOut: 'grafana' })] }), SOURCE);
      assert.deepStrictEqual(result.diagnostics, []);
      assert.strictEqual(result.chips[0].signOut, 'grafana');
    });
    await t.test('absent', () => {
      const result = validateDocument(doc({ chips: [chip()] }), SOURCE);
      assert.strictEqual(result.chips[0].signOut, undefined);
    });
    await t.test('on a URL chip: dropped with a diagnostic', () => {
      const result = validateDocument(
        doc({ chips: [chip({ link: { url: 'https://example.test' }, signOut: 'grafana' })] }),
        SOURCE,
      );
      assert.strictEqual(result.chips[0].signOut, undefined);
      assert.deepStrictEqual(
        result.diagnostics.map((d) => d.subject),
        ['demo'],
      );
      assert.equal(result.diagnostics[0].message, 'signOut needs link.subdomain; ignored');
    });
    await t.test('unknown value: dropped with a diagnostic naming the chip', () => {
      const result = validateDocument(doc({ chips: [chip({ signOut: 'mystery-app' })] }), SOURCE);
      assert.strictEqual(result.chips.length, 1);
      assert.strictEqual(result.chips[0].signOut, undefined);
      assert.deepStrictEqual(
        result.diagnostics.map((d) => d.subject),
        ['demo'],
      );
      assert.match(result.diagnostics[0].message, /^invalid signOut \(.*\); default used$/);
    });
  });
  it('applies defaults to a minimal chip', () => {
    const result = validateDocument(doc({ chips: [chip()] }), SOURCE);
    assert.deepStrictEqual(result.diagnostics, []);
    assert.strictEqual(result.chips.length, 1);
    const parsed = result.chips[0];
    assert.partialDeepStrictEqual(parsed, {
      id: 'demo',
      title: 'Demo',
      description: '',
      icon: 'app',
      tone: 'indigo',
      newTab: true,
      sandbox: false,
      crossOriginClipboard: false,
      group: 'more',
      weight: 100,
      audience: 'user',
      enabled: true,
      source: SOURCE,
    });
  });

  it('skips a chip without a title, keeping its siblings', () => {
    const result = validateDocument(
      doc({ chips: [chip({ id: 'bad', title: '' }), chip({ id: 'good' })] }),
      SOURCE,
    );
    assert.deepStrictEqual(
      result.chips.map((c) => c.id),
      ['good'],
    );
    assert.strictEqual(result.diagnostics.length, 1);
    assert.partialDeepStrictEqual(result.diagnostics[0], { subject: 'bad' });
    assert.match(result.diagnostics[0].message, /chip skipped/);
  });

  it('falls back per-field on bad presentation values, with diagnostics', () => {
    const result = validateDocument(
      doc({ chips: [chip({ icon: 'not-an-icon', tone: 'mauve', weight: 'heavy' })] }),
      SOURCE,
    );
    assert.strictEqual(result.chips.length, 1);
    assert.partialDeepStrictEqual(result.chips[0], { icon: 'app', tone: 'indigo', weight: 100 });
    const fields = result.diagnostics.map((d) => d.message);
    assert.ok(
      fields.some((m) => m.includes('invalid icon')),
      `no invalid-icon diagnostic in ${fields.join(' | ')}`,
    );
    assert.ok(
      fields.some((m) => m.includes('invalid tone')),
      `no invalid-tone diagnostic in ${fields.join(' | ')}`,
    );
    assert.ok(
      fields.some((m) => m.includes('invalid weight')),
      `no invalid-weight diagnostic in ${fields.join(' | ')}`,
    );
  });

  it('rejects non-http(s) destinations outright', () => {
    for (const link of [
      { url: 'javascript:alert(1)' },
      { url: 'data:text/html;base64,xx' },
      { url: 'ftp://example.com' },
    ]) {
      const result = validateDocument(doc({ chips: [chip({ link })] }), SOURCE);
      assert.strictEqual(result.chips.length, 0, JSON.stringify(link));
      assert.match(result.diagnostics[0].message, /chip skipped/);
    }
  });

  it('accepts the three destination shapes and rejects mixes', () => {
    const shapes = [
      { subdomain: 'demo' },
      { subdomain: 'demo', path: '/auth/sso' },
      { path: '/admin/users' },
      { url: 'https://example.com/docs' },
    ];
    for (const link of shapes) {
      const result = validateDocument(doc({ chips: [chip({ link })] }), SOURCE);
      assert.strictEqual(result.chips.length, 1, JSON.stringify(link));
    }
    for (const link of [{}, { url: 'https://example.com', subdomain: 'demo' }]) {
      const result = validateDocument(doc({ chips: [chip({ link })] }), SOURCE);
      assert.strictEqual(result.chips.length, 0, JSON.stringify(link));
    }
  });

  it('drops an invalid iconData but keeps the chip', () => {
    const result = validateDocument(
      doc({ chips: [chip({ iconData: 'data:text/html;base64,AAAA' })] }),
      SOURCE,
    );
    assert.strictEqual(result.chips.length, 1);
    assert.strictEqual(result.chips[0].iconData, undefined);
    assert.match(result.diagnostics[0].message, /invalid iconData/);
  });

  it('accepts a valid image data URI', () => {
    const iconData = 'data:image/png;base64,iVBORw0KGgo=';
    const result = validateDocument(doc({ chips: [chip({ iconData })] }), SOURCE);
    assert.strictEqual(result.chips[0].iconData, iconData);
  });

  it('truncates overlong titles and descriptions with diagnostics', () => {
    const result = validateDocument(
      doc({ chips: [chip({ title: 'x'.repeat(61), description: 'y'.repeat(201) })] }),
      SOURCE,
    );
    assert.strictEqual(result.chips[0].title.length, 60);
    assert.strictEqual(result.chips[0].description.length, 200);
    assert.match(result.diagnostics.map((d) => d.message).join(' '), /truncated/);
  });

  it('skips a whole document with an unknown apiVersion', () => {
    const result = validateDocument(
      doc({ apiVersion: 'launchpad.scout.xnat.org/v2', chips: [chip()] }),
      SOURCE,
    );
    assert.strictEqual(result.chips.length, 0);
    assert.match(result.diagnostics[0].message, /unknown document type/);
  });

  it('skips a whole document with an unknown kind', () => {
    const result = validateDocument(doc({ kind: 'Chip', chips: [chip()] }), SOURCE);
    assert.strictEqual(result.chips.length, 0);
    assert.match(result.diagnostics[0].message, /unknown document type/);
  });

  it('warns on unknown fields without dropping the chip', () => {
    const result = validateDocument(doc({ chips: [chip({ bogus: true })] }), SOURCE);
    assert.strictEqual(result.chips.length, 1);
    assert.match(result.diagnostics[0].message, /unknown field "bogus"/);
  });

  it('rejects the later of two chips with the same id in one document', () => {
    const result = validateDocument(
      doc({ chips: [chip({ title: 'First' }), chip({ title: 'Second' })] }),
      SOURCE,
    );
    assert.strictEqual(result.chips.length, 1);
    assert.strictEqual(result.chips[0].title, 'First');
    assert.match(result.diagnostics[0].message, /duplicate chip id/);
  });

  it('defaults group maxColumns by layout', () => {
    const result = validateDocument(
      doc({
        groups: [
          { id: 'a', title: 'A', layout: 'cards' },
          { id: 'b', title: 'B', layout: 'tiles' },
          { id: 'c', title: 'C', layout: 'rows' },
          { id: 'd', title: 'D', layout: 'carousel' },
        ],
      }),
      SOURCE,
    );
    assert.deepStrictEqual(
      result.groups.map((g) => g.maxColumns),
      [3, 2, 1, 3],
    );
    assert.strictEqual(result.groups[3].layout, 'carousel');
    assert.deepStrictEqual(result.diagnostics, []);
  });

  it('drops an invalid footerLink but keeps the group', () => {
    const result = validateDocument(
      doc({ groups: [{ id: 'a', title: 'A', footerLink: { text: 'Docs', url: 'javascript:x' } }] }),
      SOURCE,
    );
    assert.strictEqual(result.groups.length, 1);
    assert.strictEqual(result.groups[0].footerLink, undefined);
    assert.match(result.diagnostics[0].message, /invalid footerLink/);
  });

  it('accepts a railTitle, and drops an invalid one with a diagnostic', () => {
    const result = validateDocument(
      doc({
        groups: [
          { id: 'a', title: 'A', railTitle: ' Clinical ' },
          { id: 'b', title: 'B', railTitle: 'x'.repeat(25) },
        ],
      }),
      SOURCE,
    );
    assert.deepStrictEqual(
      result.groups.map((g) => g.railTitle),
      ['Clinical', undefined],
    );
    assert.strictEqual(result.diagnostics.length, 1);
    assert.match(result.diagnostics[0].message, /invalid railTitle/);
  });

  it('takes a footerLink with a chip destination instead of a url, not both', () => {
    const footer = (footerLink: Record<string, unknown>) =>
      validateDocument(doc({ groups: [{ id: 'a', title: 'A', footerLink }] }), SOURCE);
    const ok = footer({ text: 'All', link: { subdomain: 'books', path: '/' } });
    assert.deepStrictEqual(ok.diagnostics, []);
    assert.deepStrictEqual(ok.groups[0].footerLink?.link, { subdomain: 'books', path: '/' });
    for (const invalid of [
      { text: 'All' },
      { text: 'All', url: '/x', link: { path: '/x' } },
      { text: 'All', link: { subdomain: 'Books' } },
    ]) {
      const result = footer(invalid);
      assert.strictEqual(result.groups[0].footerLink, undefined, JSON.stringify(invalid));
      assert.match(result.diagnostics[0].message, /invalid footerLink/);
    }
  });

  it('rejects a chip whose enabled or audience is invalid (visibility fails closed)', () => {
    for (const overrides of [{ enabled: 'no' }, { enabled: 0 }, { audience: 'adminstrator' }]) {
      const result = validateDocument(doc({ chips: [chip(overrides)] }), SOURCE);
      assert.strictEqual(result.chips.length, 0, JSON.stringify(overrides));
      assert.match(result.diagnostics[0].message, /chip skipped/);
    }
  });

  it('keeps a sandbox request and rejects a chip whose sandbox is invalid (fails closed)', () => {
    assert.strictEqual(
      validateDocument(doc({ chips: [chip({ sandbox: true })] }), SOURCE).chips[0].sandbox,
      true,
    );
    for (const sandbox of ['yes', 1]) {
      const result = validateDocument(doc({ chips: [chip({ sandbox })] }), SOURCE);
      assert.strictEqual(result.chips.length, 0, JSON.stringify(sandbox));
      assert.match(result.diagnostics[0].message, /chip skipped/);
    }
  });

  it('keeps a crossOriginClipboard request and turns an invalid one off, keeping the chip', () => {
    assert.strictEqual(
      validateDocument(doc({ chips: [chip({ crossOriginClipboard: true })] }), SOURCE).chips[0]
        .crossOriginClipboard,
      true,
    );
    for (const crossOriginClipboard of ['yes', 1]) {
      const result = validateDocument(doc({ chips: [chip({ crossOriginClipboard })] }), SOURCE);
      assert.strictEqual(result.chips.length, 1, JSON.stringify(crossOriginClipboard));
      assert.strictEqual(result.chips[0].crossOriginClipboard, false);
      assert.strictEqual(result.diagnostics.length, 1);
    }
  });

  it('accepts a badge, slate by default, and drops one with invalid text with a diagnostic', () => {
    const result = validateDocument(
      doc({
        chips: [
          chip({ id: 'a', badge: { text: ' Draft ' } }),
          chip({ id: 'b', badge: { text: 'Shared', tone: 'amber' } }),
        ],
      }),
      SOURCE,
    );
    assert.deepStrictEqual(result.diagnostics, []);
    assert.deepStrictEqual(
      result.chips.map((c) => c.badge),
      [
        { text: 'Draft', tone: 'slate' },
        { text: 'Shared', tone: 'amber' },
      ],
    );

    for (const badge of ['Draft', { text: '' }, { text: 'x'.repeat(25) }]) {
      const invalid = validateDocument(doc({ chips: [chip({ badge })] }), SOURCE);
      assert.strictEqual(invalid.chips.length, 1, JSON.stringify(badge));
      assert.strictEqual(invalid.chips[0].badge, undefined, JSON.stringify(badge));
      assert.match(invalid.diagnostics[0].message, /badge/);
    }
  });

  it('accepts a stage, and drops an unknown one with a diagnostic', () => {
    const result = validateDocument(
      doc({
        chips: [
          chip({ id: 'a', stage: 'early-access' }),
          chip({ id: 'b', stage: 'beta' }),
          chip({ id: 'c' }),
        ],
      }),
      SOURCE,
    );
    assert.deepStrictEqual(result.diagnostics, []);
    assert.deepStrictEqual(
      result.chips.map((c) => c.stage),
      ['early-access', 'beta', undefined],
    );

    for (const stage of ['Early access', 'alpha', { text: 'Beta' }]) {
      const invalid = validateDocument(doc({ chips: [chip({ stage })] }), SOURCE);
      assert.strictEqual(invalid.chips.length, 1, JSON.stringify(stage));
      assert.strictEqual(invalid.chips[0].stage, undefined, JSON.stringify(stage));
      assert.match(invalid.diagnostics[0].message, /stage/);
    }
  });

  it('falls back to a slate badge for an unknown badge tone, with a diagnostic', () => {
    const result = validateDocument(
      doc({ chips: [chip({ badge: { text: 'Draft', tone: 'pink' } })] }),
      SOURCE,
    );
    assert.deepStrictEqual(result.chips[0].badge, { text: 'Draft', tone: 'slate' });
    assert.strictEqual(result.diagnostics.length, 1);
    assert.match(result.diagnostics[0].message, /invalid badge\.tone .*default used/);
  });

  it('warns on unknown fields inside a badge', () => {
    const result = validateDocument(
      doc({ chips: [chip({ badge: { text: 'Draft', color: 'amber' } })] }),
      SOURCE,
    );
    assert.deepStrictEqual(result.chips[0].badge, { text: 'Draft', tone: 'slate' });
    assert.strictEqual(result.diagnostics.length, 1);
    assert.match(result.diagnostics[0].message, /unknown field "color"/);
  });

  it('accepts users in a v1alpha2 document, lowercased', () => {
    const result = validateDocument(
      doc({ apiVersion: CATALOG_API_VERSION_V1ALPHA2, chips: [chip({ users: ['Alice', 'bob'] })] }),
      SOURCE,
    );
    assert.deepStrictEqual(result.diagnostics, []);
    assert.deepStrictEqual(result.chips[0].users, ['alice', 'bob']);
  });

  it('parses a v1alpha2 document without users like a v1alpha1 one', () => {
    const result = validateDocument(
      doc({
        apiVersion: CATALOG_API_VERSION_V1ALPHA2,
        groups: [{ id: 'a', title: 'A' }],
        chips: [chip({ group: 'a' })],
      }),
      SOURCE,
    );
    assert.deepStrictEqual(result.diagnostics, []);
    assert.strictEqual(result.groups.length, 1);
    assert.strictEqual(result.chips[0].users, undefined);
  });

  it('rejects a chip with users in a v1alpha1 document, keeping its siblings', () => {
    const result = validateDocument(
      doc({ chips: [chip({ users: ['alice'] }), chip({ id: 'other' })] }),
      SOURCE,
    );
    assert.deepStrictEqual(
      result.chips.map((c) => c.id),
      ['other'],
    );
    assert.match(result.diagnostics[0].message, /users needs apiVersion .*v1alpha2/);
  });

  it('rejects a chip whose users is invalid (visibility fails closed)', () => {
    for (const users of ['alice', [''], ['  '], [42], null]) {
      const result = validateDocument(
        doc({ apiVersion: CATALOG_API_VERSION_V1ALPHA2, chips: [chip({ users })] }),
        SOURCE,
      );
      assert.strictEqual(result.chips.length, 0, JSON.stringify(users));
      assert.match(result.diagnostics[0].message, /chip skipped/);
    }
  });

  it('accepts roles and users in a v1alpha3 document', () => {
    const result = validateDocument(
      doc({
        apiVersion: CATALOG_API_VERSION_V1ALPHA3,
        chips: [chip({ roles: [' legacy-xnat '], users: ['Alice'] })],
      }),
      SOURCE,
    );
    assert.deepStrictEqual(result.diagnostics, []);
    assert.deepStrictEqual(result.chips[0].roles, ['legacy-xnat']);
    assert.deepStrictEqual(result.chips[0].users, ['alice']);
  });

  it('rejects a chip with roles in a v1alpha1 or v1alpha2 document, keeping its siblings', () => {
    for (const apiVersion of [CATALOG_API_VERSION, CATALOG_API_VERSION_V1ALPHA2]) {
      const result = validateDocument(
        doc({ apiVersion, chips: [chip({ roles: ['legacy-xnat'] }), chip({ id: 'other' })] }),
        SOURCE,
      );
      assert.deepStrictEqual(
        result.chips.map((c) => c.id),
        ['other'],
        apiVersion,
      );
      assert.match(result.diagnostics[0].message, /roles needs apiVersion .*v1alpha3/);
    }
  });

  it('rejects a chip whose roles is invalid (visibility fails closed)', () => {
    for (const roles of ['legacy-xnat', [''], ['  '], [42], null]) {
      const result = validateDocument(
        doc({ apiVersion: CATALOG_API_VERSION_V1ALPHA3, chips: [chip({ roles })] }),
        SOURCE,
      );
      assert.strictEqual(result.chips.length, 0, JSON.stringify(roles));
      assert.match(result.diagnostics[0].message, /chip skipped/);
    }
  });

  it('rejects protocol-relative link paths', () => {
    for (const link of [
      { path: '//evil.example.com/login' },
      { path: '/\\evil.example.com' },
      { subdomain: 'demo', path: '//x' },
    ]) {
      const result = validateDocument(doc({ chips: [chip({ link })] }), SOURCE);
      assert.strictEqual(result.chips.length, 0, JSON.stringify(link));
      assert.match(result.diagnostics[0].message, /chip skipped/);
    }
  });

  it('drops a protocol-relative footerLink url but keeps the group', () => {
    const result = validateDocument(
      doc({
        groups: [{ id: 'a', title: 'A', footerLink: { text: 'Docs', url: '//evil.example.com' } }],
      }),
      SOURCE,
    );
    assert.strictEqual(result.groups.length, 1);
    assert.strictEqual(result.groups[0].footerLink, undefined);
    assert.match(result.diagnostics[0].message, /invalid footerLink/);
  });

  it('treats a present-but-empty chips or groups key as an empty list', () => {
    const result = validateDocument(
      doc({ chips: null, groups: [{ id: 'a', title: 'A' }] }),
      SOURCE,
    );
    assert.deepStrictEqual(result.diagnostics, []);
    assert.strictEqual(result.groups.length, 1);
  });
});

describe('parseCatalogText', () => {
  it('parses a valid YAML document', () => {
    const text = [
      `apiVersion: ${CATALOG_API_VERSION}`,
      `kind: ${CATALOG_KIND}`,
      'chips:',
      '  - id: demo',
      '    title: Demo',
      '    link: { subdomain: demo, path: /start }',
    ].join('\n');
    const result = parseCatalogText(text, SOURCE);
    assert.strictEqual(result.chips.length, 1);
    assert.deepStrictEqual(result.chips[0].link, { subdomain: 'demo', path: '/start' });
  });

  it('reports YAML syntax errors with positions and loses only that document', () => {
    const result = parseCatalogText('chips: [unclosed', SOURCE);
    assert.strictEqual(result.chips.length, 0);
    assert.ok(result.diagnostics.length > 0, 'expected at least one diagnostic');
    assert.match(result.diagnostics[0].message, /YAML parse error/);
    assert.match(result.diagnostics[0].message, /line \d+/);
  });

  it('parses every document in a multi-document key', () => {
    const text = [
      `apiVersion: ${CATALOG_API_VERSION}`,
      `kind: ${CATALOG_KIND}`,
      'chips:',
      '  - { id: one, title: One, link: { path: /one } }',
      '---',
      `apiVersion: ${CATALOG_API_VERSION}`,
      `kind: ${CATALOG_KIND}`,
      'chips:',
      '  - { id: two, title: Two, link: { path: /two } }',
    ].join('\n');
    const result = parseCatalogText(text, SOURCE);
    assert.deepStrictEqual(
      result.chips.map((c) => c.id),
      ['one', 'two'],
    );
    assert.deepStrictEqual(
      result.chips.map((c) => c.source),
      [`${SOURCE} (document 1)`, `${SOURCE} (document 2)`],
    );
  });

  it('a syntax error in one document of a multi-document key costs only that document', () => {
    const text = [
      `apiVersion: ${CATALOG_API_VERSION}`,
      `kind: ${CATALOG_KIND}`,
      'chips:',
      '  - { id: one, title: One, link: { path: /one } }',
      '---',
      'chips: [unclosed',
    ].join('\n');
    const result = parseCatalogText(text, SOURCE);
    assert.deepStrictEqual(
      result.chips.map((c) => c.id),
      ['one'],
    );
    assert.ok(
      result.diagnostics.some((d) => d.message.includes('YAML parse error')),
      'expected a YAML parse error diagnostic',
    );
  });

  it('ignores an empty document left by a trailing separator', () => {
    const text = [
      `apiVersion: ${CATALOG_API_VERSION}`,
      `kind: ${CATALOG_KIND}`,
      'chips:',
      '  - { id: one, title: One, link: { path: /one } }',
      '---',
      '',
    ].join('\n');
    const result = parseCatalogText(text, SOURCE);
    assert.deepStrictEqual(
      result.chips.map((c) => c.id),
      ['one'],
    );
    assert.deepStrictEqual(result.diagnostics, []);
  });
});
