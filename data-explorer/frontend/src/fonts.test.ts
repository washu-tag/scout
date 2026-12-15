import { describe, expect, it } from 'vitest';
import html from '../index.html?raw';
import config from '../vite.config';

describe('the page', () => {
  it('loads nothing from another site', () => {
    expect(html).not.toMatch(/https?:\/\//);
  });

  it('keeps every font a file of its own, as the CSP takes fonts from the app alone', () => {
    const inline = config.build?.assetsInlineLimit;
    expect(typeof inline).toBe('function');
    if (typeof inline !== 'function') return;
    expect(inline('/x/geist-mono-cyrillic-ext-400-normal.woff', Buffer.alloc(10))).toBe(false);
    expect(inline('/x/geist-latin-400-normal.woff2', Buffer.alloc(10))).toBe(false);
    expect(inline('/x/icon.svg', Buffer.alloc(10))).toBeUndefined();
  });
});
