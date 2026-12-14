import { describe, expect, it } from 'vitest';
import html from '../index.html?raw';

describe('the page', () => {
  it('loads nothing from another site', () => {
    expect(html).not.toMatch(/https?:\/\//);
  });
});
