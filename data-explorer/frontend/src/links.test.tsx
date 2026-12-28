import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import type { Ctx } from './ctx';
import { LegacyLink, legacyItems } from './links';

const ctx = (legacyXnat: boolean) =>
  ({
    api: { xnatUrl: () => 'https://xnat.example.org' },
    me: { legacyXnat },
  }) as unknown as Ctx;

describe("links to XNAT's own pages", () => {
  it('show to holders of the legacy-xnat role', () => {
    render(
      <LegacyLink ctx={ctx(true)} path="/data/experiments/E1?format=html">
        Legacy view
      </LegacyLink>,
    );
    expect(screen.getByRole('link', { name: 'Legacy view' })).toHaveAttribute(
      'href',
      'https://xnat.example.org/data/experiments/E1?format=html',
    );
    const [item] = legacyItems(ctx(true), [{ label: 'Open in legacy view', path: '/data/P1' }]);
    expect(item.label).toBe('Open in legacy view');
  });

  it('are left out without the role', () => {
    const { container } = render(
      <LegacyLink ctx={ctx(false)} path="/data/experiments/E1?format=html">
        Legacy view
      </LegacyLink>,
    );
    expect(container).toBeEmptyDOMElement();
    expect(legacyItems(ctx(false), [{ label: 'Open in legacy view', path: '/data/P1' }])).toEqual(
      [],
    );
  });
});
