import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { assemble, type Origin } from './assemble';
import { CATALOG_API_VERSION, CATALOG_KIND, validateDocument } from './schema';
import {
  chipForUrl,
  chipTarget,
  currentChip,
  deepPath,
  embeddedChip,
  frameUrl,
  hostApp,
  hostAppFor,
  isChipOrigin,
  isCurrentChip,
  isHeadingLink,
  openRequest,
  openTarget,
  railBlocks,
  railSections,
  recentApps,
  routableChips,
  serviceHost,
  shellApp,
  shellLocation,
  shellSections,
} from './shell';
import type { Catalog } from './types';

const ORIGIN: Origin = { protocol: 'https', host: 'scout.example.edu' };

function catalogFrom(document: Record<string, unknown>, source = 'test/apps.yaml'): Catalog {
  return validateDocument(
    { apiVersion: CATALOG_API_VERSION, kind: CATALOG_KIND, ...document },
    source,
  );
}

const CATALOG = catalogFrom({
  groups: [
    { id: 'core', title: 'Core', weight: 10 },
    { id: 'admin', title: 'Admin', icon: 'cog', weight: 30, audience: 'admin' },
    { id: 'docs', title: 'Docs', weight: 20 },
  ],
  chips: [
    {
      id: 'notebooks',
      title: 'Notebooks',
      link: { subdomain: 'jupyter' },
      group: 'core',
      weight: 30,
    },
    {
      id: 'chat',
      title: 'Chat',
      link: { subdomain: 'chat' },
      group: 'core',
      weight: 10,
      sandbox: true,
    },
    { id: 'guide', title: 'Guide', link: { url: 'https://docs.example.edu' }, group: 'docs' },
    {
      id: 'users',
      title: 'Users',
      link: { path: '/admin/users' },
      group: 'admin',
      audience: 'admin',
    },
  ],
});

describe('shellSections', () => {
  it('keeps every chip in page order, one section per group', () => {
    const sections = shellSections(assemble(CATALOG, { origin: ORIGIN, isAdmin: true }));
    assert.deepStrictEqual(
      sections.map((section) => [section.id, section.chips.map((chip) => chip.id)]),
      [
        ['core', ['chat', 'notebooks']],
        ['docs', ['guide']],
        ['admin', ['users']],
      ],
    );
    assert.deepStrictEqual([sections[2].title, sections[2].icon], ['Admin', 'cog']);

    const userSections = shellSections(assemble(CATALOG, { origin: ORIGIN, isAdmin: false }));
    assert.deepStrictEqual(
      userSections.map((section) => section.id),
      ['core', 'docs'],
    );
  });

  it('pins Core Services to the top of the rail and admin-only sections to the end', () => {
    const withMine = catalogFrom({
      groups: [
        { id: 'core', title: 'Core', weight: 10 },
        { id: 'mine', title: 'Mine', weight: 5 },
        { id: 'admin', title: 'Admin', weight: 15, audience: 'admin' },
        { id: 'docs', title: 'Docs', weight: 20 },
      ],
      chips: [
        { id: 'chat', title: 'Chat', link: { subdomain: 'chat' }, group: 'core' },
        { id: 'draft', title: 'Draft', link: { subdomain: 'drafts' }, group: 'mine' },
        { id: 'users', title: 'Users', link: { path: '/admin/users' }, group: 'admin' },
        { id: 'guide', title: 'Guide', link: { url: 'https://docs.example.edu' }, group: 'docs' },
      ],
    });
    const { pinned, rest, admin } = railSections(
      shellSections(assemble(withMine, { origin: ORIGIN, isAdmin: true })),
    );
    assert.strictEqual(pinned?.id, 'core');
    assert.deepStrictEqual(
      [rest.map((section) => section.id), admin.map((section) => section.id)],
      [['mine', 'docs'], ['admin']],
    );

    const noCore = catalogFrom({
      groups: [{ id: 'docs', title: 'Docs', weight: 20 }],
      chips: [
        { id: 'guide', title: 'Guide', link: { url: 'https://docs.example.edu' }, group: 'docs' },
      ],
    });
    const fallback = railSections(
      shellSections(assemble(noCore, { origin: ORIGIN, isAdmin: false })),
    );
    assert.deepStrictEqual([fallback.pinned?.id, fallback.rest, fallback.admin], ['docs', [], []]);
  });

  it("lists a railMenu section in the named section's menu, else on its own", () => {
    const groups = [
      { id: 'core', title: 'Core', weight: 10 },
      { id: 'mine', title: 'Mine', weight: 5, railMenu: 'books' },
      { id: 'books', title: 'Books', weight: 20 },
    ];
    const chat = { id: 'chat', title: 'Chat', link: { subdomain: 'chat' }, group: 'core' };
    const draft = { id: 'draft', title: 'Draft', link: { subdomain: 'drafts' }, group: 'mine' };
    const book = { id: 'book', title: 'Book', link: { subdomain: 'books' }, group: 'books' };
    const railFor = (chips: Record<string, unknown>[]) =>
      railSections(
        shellSections(assemble(catalogFrom({ groups, chips }), { origin: ORIGIN, isAdmin: false })),
      ).rest.map((section) => [section.id, (section.nested ?? []).map((n) => n.id)]);

    assert.deepStrictEqual(railFor([chat, draft, book]), [['books', ['mine']]]);
    // Without a visible Books section, Mine gets its own entry.
    assert.deepStrictEqual(railFor([chat, draft]), [['mine', []]]);
  });

  it('lists a section with a railTitle under its title, and never as a railMenu host', () => {
    const groups = [
      { id: 'core', title: 'Clinical data', weight: 10, railTitle: 'Clinical' },
      { id: 'imaging', title: 'Research data', weight: 15, railTitle: 'Research' },
      { id: 'mine', title: 'Mine', weight: 16, railMenu: 'imaging' },
      { id: 'books', title: 'Books', weight: 20 },
      { id: 'docs', title: 'Docs', weight: 25 },
      { id: 'admin', title: 'Admin', weight: 30, audience: 'admin' },
    ];
    const chips = [
      { id: 'chat', title: 'Chat', link: { subdomain: 'chat' }, group: 'core' },
      { id: 'xnat', title: 'XNAT', link: { subdomain: 'xnat' }, group: 'imaging', weight: 30 },
      { id: 'de', title: 'DE', link: { subdomain: 'de' }, group: 'imaging', weight: 20 },
      { id: 'draft', title: 'Draft', link: { subdomain: 'drafts' }, group: 'mine' },
      { id: 'book', title: 'Book', link: { subdomain: 'books' }, group: 'books' },
      { id: 'guide', title: 'Guide', link: { subdomain: 'docs' }, group: 'docs' },
      {
        id: 'users',
        title: 'Users',
        link: { path: '/admin/users' },
        group: 'admin',
        audience: 'admin',
      },
    ];
    const { pinned, rest, admin } = railSections(
      shellSections(assemble(catalogFrom({ groups, chips }), { origin: ORIGIN, isAdmin: true })),
    );
    assert.strictEqual(pinned?.railTitle, 'Clinical');
    const summary = (sections: typeof rest) =>
      railBlocks(sections).map((block) =>
        'listed' in block
          ? [block.listed.railTitle, block.listed.chips.map((chip) => chip.id)]
          : block.entries.map((section) => section.id),
      );
    assert.deepStrictEqual(summary(rest), [
      ['Research', ['de', 'xnat']],
      ['mine', 'books', 'docs'],
    ]);
    assert.deepStrictEqual(summary(admin), [['admin']]);
  });

  it("routes a heading link to a Scout service like a chip, under its section's rail entry", () => {
    const catalog = catalogFrom({
      groups: [
        { id: 'core', title: 'Core', weight: 10, footerLink: { text: 'Docs', url: '/docs' } },
        {
          id: 'mine',
          title: 'Mine',
          weight: 5,
          railMenu: 'books',
          footerLink: { text: 'See all', link: { subdomain: 'books', path: '/' } },
        },
        { id: 'books', title: 'Books', weight: 20 },
      ],
      chips: [
        { id: 'chat', title: 'Chat', link: { subdomain: 'chat' }, group: 'core' },
        { id: 'draft', title: 'Draft', link: { subdomain: 'books', path: '/d/1' }, group: 'mine' },
        { id: 'book', title: 'Book', link: { subdomain: 'books', path: '/p/1' }, group: 'books' },
      ],
    });
    const sections = shellSections(assemble(catalog, { origin: ORIGIN, isAdmin: false }));
    const link = embeddedChip(sections, 'mine');
    assert.partialDeepStrictEqual(link, {
      title: 'Mine',
      kind: 'service',
      href: 'https://books.scout.example.edu/',
    });
    // A url heading link isn't routed; it opens in a new tab as before.
    assert.strictEqual(embeddedChip(sections, 'core'), undefined);
    // The routed link opens its own page each time; the section's chips resume.
    assert.strictEqual(isHeadingLink(sections, 'mine'), true);
    assert.strictEqual(isHeadingLink(sections, 'draft'), false);
    assert.strictEqual(isHeadingLink(sections, 'core'), false);
    // The service's own pages still go to their chips; the rest of its host to the link.
    const owner = (url: string) => chipForUrl(sections, new URL(url))?.id;
    assert.strictEqual(owner('https://books.scout.example.edu/'), 'mine');
    assert.strictEqual(owner('https://books.scout.example.edu/d/1'), 'draft');
    assert.strictEqual(owner('https://books.scout.example.edu/p/1'), 'book');
    // The Books menu lists Mine's chips and its own, not the link, but the link opening
    // still marks the Books entry current.
    const { rest } = railSections(sections);
    const blocks = [...(rest[0].nested ?? []), rest[0]];
    assert.deepStrictEqual(
      blocks.flatMap((block) => block.chips.map((chip) => chip.id)),
      ['draft', 'book'],
    );
    assert.deepStrictEqual(
      routableChips(blocks).map((chip) => chip.id),
      ['draft', 'mine', 'book'],
    );
    // Each block's heading shows its link, routed or not, as the home page does.
    assert.deepStrictEqual(
      blocks.map((block) => block.footer?.text),
      ['See all', undefined],
    );
    assert.strictEqual(blocks[0].footer?.chip, blocks[0].link);
    assert.partialDeepStrictEqual(sections.find((section) => section.id === 'core')?.footer, {
      text: 'Docs',
      chip: { kind: 'external', href: '/docs' },
    });

    // A group named like a chip routes its link at <group id>.link, leaving the chip its id.
    const named = catalogFrom({
      groups: [
        { id: 'books', title: 'Books', footerLink: { text: 'All', link: { subdomain: 'books' } } },
      ],
      chips: [
        { id: 'books', title: 'Books', link: { subdomain: 'books', path: '/p' }, group: 'books' },
      ],
    });
    const namedSections = shellSections(assemble(named, { origin: ORIGIN, isAdmin: false }));
    assert.strictEqual(
      embeddedChip(namedSections, 'books')?.href,
      'https://books.scout.example.edu/p',
    );
    assert.strictEqual(
      embeddedChip(namedSections, 'books.link')?.href,
      'https://books.scout.example.edu',
    );
  });

  it("marks a one-chip section's rail entry current while its heading link is open", () => {
    const catalog = catalogFrom({
      groups: [
        { id: 'core', title: 'Core', weight: 10 },
        {
          id: 'shelf',
          title: 'Shelf',
          weight: 20,
          footerLink: { text: 'See all', link: { subdomain: 'books' } },
        },
      ],
      chips: [
        { id: 'chat', title: 'Chat', link: { subdomain: 'chat' }, group: 'core' },
        { id: 'book', title: 'Book', link: { subdomain: 'books', path: '/p/1' }, group: 'shelf' },
      ],
    });
    const sections = shellSections(assemble(catalog, { origin: ORIGIN, isAdmin: false }));
    const { pinned, rest } = railSections(sections);
    const [shelf] = rest;
    assert.deepStrictEqual(
      shelf.chips.map((chip) => chip.id),
      ['book'],
    );
    assert.strictEqual(isCurrentChip(shelf.chips[0], '/app/shelf'), false);
    assert.strictEqual(currentChip([shelf], '/app/shelf/all')?.id, 'shelf');
    assert.strictEqual(currentChip([shelf], '/app/book')?.id, 'book');
    assert.strictEqual(currentChip([shelf], '/app/chat'), undefined);
    assert.strictEqual(currentChip([pinned!], '/app/chat')?.id, 'chat');
  });

  it('gives a duplicated id to the first chip in page order', () => {
    const first = catalogFrom(
      { chips: [{ id: 'chat', title: 'Chat', link: { subdomain: 'chat' }, weight: 10 }] },
      'a/apps.yaml',
    );
    const second = catalogFrom(
      { chips: [{ id: 'chat', title: 'Other chat', link: { subdomain: 'other' }, weight: 20 }] },
      'b/apps.yaml',
    );
    const merged: Catalog = {
      chips: [...first.chips, ...second.chips],
      groups: [],
      diagnostics: [],
    };
    const sections = shellSections(assemble(merged, { origin: ORIGIN, isAdmin: false }));
    assert.deepStrictEqual(
      sections.flatMap((section) => section.chips.map((chip) => chip.title)),
      ['Chat'],
    );
  });
});

describe('chipTarget', () => {
  const chips = shellSections(assemble(CATALOG, { origin: ORIGIN, isAdmin: true })).flatMap(
    (section) => section.chips,
  );
  const byId = (id: string) => chips.find((chip) => chip.id === id)!;

  it('frames services, routes launchpad pages in place, and opens outside URLs per newTab', () => {
    assert.deepStrictEqual(chipTarget(byId('chat')), {
      href: '/app/chat',
      internal: true,
      newTab: false,
    });
    assert.deepStrictEqual(chipTarget(byId('users')), {
      href: '/admin/users',
      internal: true,
      newTab: false,
    });
    assert.deepStrictEqual(chipTarget(byId('guide')), {
      href: 'https://docs.example.edu',
      internal: false,
      newTab: true,
    });
  });
});

describe('frameUrl', () => {
  const chat = shellSections(assemble(CATALOG, { origin: ORIGIN, isAdmin: false }))[0].chips[0];

  it('opens a deep link on the chip origin', () => {
    assert.strictEqual(
      frameUrl(chat, '/c/123?x=1#m'),
      'https://chat.scout.example.edu/c/123?x=1#m',
    );
  });

  it('falls back to the chip destination for anything off its origin', () => {
    for (const path of [
      null,
      '',
      'c/123',
      '//evil.example/x',
      'https://evil.example/x',
      '/\\evil.example',
    ]) {
      assert.strictEqual(frameUrl(chat, path), chat.href, String(path));
    }
  });
});

describe('shellLocation', () => {
  const chat = shellSections(assemble(CATALOG, { origin: ORIGIN, isAdmin: false }))[0].chips[0];

  it('maps a location on the chip origin to its launchpad address', () => {
    assert.strictEqual(
      shellLocation(chat, 'https://chat.scout.example.edu/c/123?x=1#m'),
      '/app/chat/c/123?x=1#m',
    );
    assert.strictEqual(shellLocation(chat, 'https://chat.scout.example.edu/'), '/app/chat');
  });

  it('round-trips through deepPath and frameUrl', () => {
    for (const href of [
      'https://chat.scout.example.edu/c/123?x=1&y=a%20b#m',
      'https://chat.scout.example.edu/browser/lake/bronze/',
      'https://chat.scout.example.edu/?models=none',
    ]) {
      const address = new URL(shellLocation(chat, href)!, 'https://scout.example.edu');
      assert.strictEqual(frameUrl(chat, deepPath('chat', address)), href, href);
    }
  });

  it('takes the path from a subdomain of the chip host', () => {
    assert.strictEqual(
      shellLocation(chat, 'https://alice.chat.scout.example.edu/user/alice/lab'),
      '/app/chat/user/alice/lab',
    );
  });

  it('ignores anything that is not a location on the chip origin', () => {
    for (const href of [
      undefined,
      42,
      'not a url',
      'https://evil.example/c/123',
      'https://jupyter.scout.example.edu/lab',
      'http://chat.scout.example.edu/c/123',
      'https://chat.scout.example.edu.evil.example/c/123',
      'https://xchat.scout.example.edu/c/123',
      'https://chat.scout.example.edu:8443/c/123',
    ]) {
      assert.strictEqual(shellLocation(chat, href), null, String(href));
    }
  });
});

describe('deepPath', () => {
  const at = (href: string) => deepPath('chat', new URL(href, 'https://scout.example.edu'));

  it('reads the app page out of the launchpad address', () => {
    assert.strictEqual(at('/app/chat/c/123?x=1#m'), '/c/123?x=1#m');
    assert.strictEqual(at('/app/chat/'), '/');
    assert.strictEqual(at('/app/chat?models=none'), '/?models=none');
  });

  it('is null for the start page and for other apps', () => {
    for (const href of ['/app/chat', '/app/chatty/c/123', '/app/analytics/c/123', '/']) {
      assert.strictEqual(at(href), null, href);
    }
  });
});

describe('recentApps', () => {
  it('moves the app to the end and keeps only the most recent', () => {
    assert.deepStrictEqual(recentApps(['a', 'b', 'c'], 'd', 3), ['b', 'c', 'd']);
    assert.deepStrictEqual(recentApps(['a', 'b', 'c'], 'a', 3), ['b', 'c', 'a']);
    assert.deepStrictEqual(recentApps([], 'a', 3), ['a']);
  });
});

describe('isChipOrigin', () => {
  const chat = shellSections(assemble(CATALOG, { origin: ORIGIN, isAdmin: false }))[0].chips[0];

  it('accepts the chip origin and its subdomains only', () => {
    assert.strictEqual(isChipOrigin(chat, 'https://chat.scout.example.edu'), true);
    assert.strictEqual(isChipOrigin(chat, 'https://alice.chat.scout.example.edu'), true);
    for (const origin of [
      'null',
      '',
      'https://scout.example.edu',
      'https://xchat.scout.example.edu',
    ]) {
      assert.strictEqual(isChipOrigin(chat, origin), false, origin);
    }
  });
});

describe('chipForUrl', () => {
  const sections = shellSections(
    assemble(
      catalogFrom({
        chips: [
          {
            id: 'orchestrator',
            title: 'Orchestrator',
            link: { subdomain: 'temporal', path: '/auth/sso' },
          },
          {
            id: 'rads',
            title: 'RADS',
            link: { subdomain: 'playbooks', path: '/voila/render/rads.ipynb' },
            weight: 10,
          },
          {
            id: 'followup',
            title: 'Follow-up',
            link: { subdomain: 'playbooks', path: '/voila/render/followup.ipynb' },
            weight: 20,
          },
          { id: 'guide', title: 'Guide', link: { url: 'https://docs.example.edu' } },
        ],
      }),
      { origin: ORIGIN, isAdmin: false },
    ),
  );
  const find = (url: string) => chipForUrl(sections, new URL(url))?.id;

  it('picks the chip whose path prefixes the URL, else the first on the host', () => {
    assert.strictEqual(
      find('https://playbooks.scout.example.edu/voila/render/followup.ipynb?x=1'),
      'followup',
    );
    assert.strictEqual(find('https://playbooks.scout.example.edu/voila/tree'), 'rads');
    assert.strictEqual(
      find('https://temporal.scout.example.edu/namespaces/default/workflows'),
      'orchestrator',
    );
  });

  it('finds nothing off the catalog hosts', () => {
    assert.strictEqual(find('https://report-viewer.scout.example.edu/'), undefined);
    assert.strictEqual(find('https://docs.example.edu/'), undefined);
  });
});

describe('serviceHost', () => {
  it('accepts subdomains of the launchpad host, at any depth', () => {
    assert.strictEqual(
      serviceHost('Superset.scout.example.edu', 'scout.example.edu'),
      'superset.scout.example.edu',
    );
    assert.strictEqual(
      serviceHost('alice.jupyter.scout.example.edu', 'scout.example.edu'),
      'alice.jupyter.scout.example.edu',
    );
    assert.strictEqual(serviceHost('chat.localhost:3998', 'localhost:3998'), 'chat.localhost:3998');
  });

  it('rejects other hosts and malformed labels', () => {
    for (const value of [
      'scout.example.edu',
      'superset',
      'evil.example.com',
      'scout.example.edu.evil.example.com',
      'xscout.example.edu',
      '.scout.example.edu',
      'a..scout.example.edu',
      'a_b.scout.example.edu',
      'evil.com/.scout.example.edu',
    ]) {
      assert.strictEqual(serviceHost(value, 'scout.example.edu'), null, value);
    }
  });
});

describe('openTarget', () => {
  const launchpad = { protocol: 'https', host: 'scout.example.edu' };
  const target = (pathname: string, search = '') =>
    openTarget(pathname, search, launchpad)?.href ?? null;

  it('names the service URL after /open/<host>', () => {
    assert.strictEqual(
      target('/open/superset.scout.example.edu/superset/dashboard/1/', '?standalone=1'),
      'https://superset.scout.example.edu/superset/dashboard/1/?standalone=1',
    );
    assert.strictEqual(target('/open/chat.scout.example.edu'), 'https://chat.scout.example.edu/');
    assert.strictEqual(
      target('/open/chat.scout.example.edu/c/a%20b'),
      'https://chat.scout.example.edu/c/a%20b',
    );
  });

  it('refuses a percent-encoded or foreign host segment', () => {
    for (const pathname of [
      '/open/%78%78.scout.example.edu/',
      '/open/%78%78%78%78%78%78%78%78.scout.example.edu/.evil.com/',
      '/open/evil.com/',
      '/open/evil.com%2f.scout.example.edu/',
      '/open/superset.scout.example.edu@evil.com/',
      '/open/',
      '/elsewhere/superset.scout.example.edu/',
    ]) {
      assert.strictEqual(target(pathname), null, pathname);
    }
  });

  it('keeps the target on the named host whatever the path holds', () => {
    for (const pathname of [
      '/open/superset.scout.example.edu//evil.com/',
      '/open/superset.scout.example.edu/@evil.com',
      '/open/superset.scout.example.edu/%2f%2fevil.com',
      '/open/superset.scout.example.edu/..%2f..%2f',
    ]) {
      assert.strictEqual(new URL(target(pathname)!).host, 'superset.scout.example.edu', pathname);
    }
  });
});

describe('embeddedChip', () => {
  const sections = shellSections(assemble(CATALOG, { origin: ORIGIN, isAdmin: true }));

  it('finds services, not launchpad pages or outside links', () => {
    assert.strictEqual(embeddedChip(sections, 'chat')?.title, 'Chat');
    assert.strictEqual(embeddedChip(sections, 'users'), undefined);
    assert.strictEqual(embeddedChip(sections, 'guide'), undefined);
  });
});

describe('hostApp', () => {
  const unframed = ['keycloak.scout.example.edu', 'auth.scout.example.edu'];

  it('opens a host no chip owns as a sandboxed app on that host', () => {
    const app = hostApp('~report-viewer', ORIGIN, unframed);
    assert.strictEqual(app?.href, 'https://report-viewer.scout.example.edu/');
    assert.strictEqual(app?.title, 'report-viewer');
    assert.strictEqual(app?.kind, 'service');
    assert.strictEqual(app?.sandbox, true);
  });

  it('takes only ~ and one DNS label', () => {
    assert.strictEqual(hostApp('report-viewer', ORIGIN, unframed), undefined);
    assert.strictEqual(hostApp('~', ORIGIN, unframed), undefined);
    assert.strictEqual(hostApp('~alice.jupyter', ORIGIN, unframed), undefined);
    assert.strictEqual(hostApp('~Report_Viewer', ORIGIN, unframed), undefined);
  });

  it('never frames Keycloak or the edge sign-in', () => {
    assert.strictEqual(hostApp('~keycloak', ORIGIN, unframed), undefined);
    assert.strictEqual(hostApp('~auth', ORIGIN, unframed), undefined);
  });
});

describe('hostAppFor', () => {
  it('maps a URL on a single-label Scout subdomain to its host app', () => {
    const url = new URL('https://report-viewer.scout.example.edu/report/123?x=1');
    const app = hostAppFor(url, ORIGIN, []);
    assert.strictEqual(app?.id, '~report-viewer');
    assert.strictEqual(app && shellLocation(app, url.href), '/app/~report-viewer/report/123?x=1');
  });

  it('ignores deeper hosts, other domains and other schemes', () => {
    assert.strictEqual(
      hostAppFor(new URL('https://alice.jupyter.scout.example.edu/'), ORIGIN, []),
      undefined,
    );
    assert.strictEqual(
      hostAppFor(new URL('https://report-viewer.example.org/'), ORIGIN, []),
      undefined,
    );
    assert.strictEqual(
      hostAppFor(new URL('http://report-viewer.scout.example.edu/'), ORIGIN, []),
      undefined,
    );
  });
});

describe('shellApp', () => {
  const sections = shellSections(assemble(CATALOG, { origin: ORIGIN, isAdmin: true }));

  it("prefers a chip's service and falls back to a host app", () => {
    assert.strictEqual(shellApp(sections, 'notebooks', ORIGIN, [])?.source, 'test/apps.yaml');
    assert.strictEqual(shellApp(sections, 'notebooks', ORIGIN, [])?.sandbox, false);
    assert.strictEqual(shellApp(sections, '~orthanc', ORIGIN, [])?.source, 'launchpad');
    assert.strictEqual(shellApp(sections, 'nonexistent', ORIGIN, []), undefined);
  });
});

describe('openRequest', () => {
  const sections = shellSections(assemble(CATALOG, { origin: ORIGIN, isAdmin: false }));
  const launchpad = new URL('https://scout.example.edu/app/chat');
  const open = (origin: string, href: unknown) => openRequest(sections, launchpad, origin, href);

  it('opens a Scout page from any Scout frame in the app that owns it', () => {
    const request = open(
      'https://report-viewer.scout.example.edu',
      'https://chat.scout.example.edu/c/1?x=1',
    );
    assert.strictEqual(request?.chip.id, 'chat');
    assert.strictEqual(request?.address, '/app/chat/c/1?x=1');
    assert.strictEqual(
      open('https://scout.example.edu', 'https://jupyter.scout.example.edu/')?.address,
      '/app/notebooks',
    );
  });

  it("opens the launchpad's own address for a chip's page in that chip", () => {
    const sender = 'https://report-viewer.scout.example.edu';
    const request = open(sender, 'https://scout.example.edu/app/notebooks/user/alice/lab?x=1');
    assert.strictEqual(request?.chip.id, 'notebooks');
    assert.strictEqual(request?.href, 'https://jupyter.scout.example.edu/user/alice/lab?x=1');
    assert.strictEqual(request?.address, '/app/notebooks/user/alice/lab?x=1');
    assert.strictEqual(open(sender, 'https://scout.example.edu/app/chat')?.address, '/app/chat');
    assert.strictEqual(open(sender, 'https://scout.example.edu/app/nope/x'), null);
    assert.strictEqual(open(sender, 'https://scout.example.edu/app/~report-viewer/report/1'), null);
    assert.strictEqual(
      open('https://chat.scout.example.edu', 'https://scout.example.edu/app/notebooks/'),
      null,
    );
  });

  it("loads a page on the app's own host at the address asked for", () => {
    for (const href of [
      'https://jupyter.scout.example.edu/',
      'https://jupyter.scout.example.edu/user/alice/lab?x=1#top',
    ]) {
      assert.strictEqual(open('https://report-viewer.scout.example.edu', href)?.href, href);
    }
  });

  it("loads a page on a JupyterHub user's server from the app's own host, as /open/<host> does", () => {
    const hub = 'https://jupyter.scout.example.edu';
    const server = 'https://alice.jupyter.scout.example.edu';
    const cases: Record<string, [path: string, address: string]> = {
      'a page': ['/user/alice/lab', '/app/notebooks/user/alice/lab'],
      'a page with query and hash': [
        '/user/alice/lab?x=1#top',
        '/app/notebooks/user/alice/lab?x=1#top',
      ],
      'the start page': ['/', '/app/notebooks/'],
    };
    for (const [name, [path, address]] of Object.entries(cases)) {
      const request = open('https://report-viewer.scout.example.edu', `${server}${path}`);
      assert.deepStrictEqual(
        { chip: request?.chip.id, address: request?.address, href: request?.href },
        { chip: 'notebooks', address, href: `${hub}${path}` },
        name,
      );
      const deep = deepPath('notebooks', new URL(address, launchpad));
      assert.strictEqual(frameUrl(request!.chip, deep), request!.href, `${name}, by its address`);
    }
  });

  it("ignores JupyterHub's per-user hosts, which serve users' own content", () => {
    assert.strictEqual(
      open('https://alice.jupyter.scout.example.edu', 'https://superset.scout.example.edu/'),
      null,
    );
  });

  it("ignores a sandboxed app's pages, which may run content the app didn't write", () => {
    const page = 'https://jupyter.scout.example.edu/';
    assert.strictEqual(open('https://chat.scout.example.edu', page), null);
    assert.strictEqual(open('https://embed.chat.scout.example.edu', page), null);
    assert.strictEqual(open('https://report-viewer.scout.example.edu', page)?.chip.id, 'notebooks');
  });

  it('ignores senders and pages off the launchpad host, and pages no chip owns', () => {
    const page = 'https://chat.scout.example.edu/c/1';
    for (const origin of [
      'null',
      '',
      'https://evil.example',
      'http://chat.scout.example.edu',
      'https://scout.example.edu.evil.example',
    ]) {
      assert.strictEqual(open(origin, page), null, origin);
    }
    for (const href of [
      undefined,
      42,
      'not a url',
      'https://evil.example/c/1',
      'https://datasets.scout.example.edu/x',
      'javascript:alert(1)',
    ]) {
      assert.strictEqual(open('https://chat.scout.example.edu', href), null, String(href));
    }
  });
});
