import assert from 'node:assert/strict';
import { afterEach, describe, it } from 'node:test';
import { productName } from './site';

const saved = process.env.PRODUCT_NAME;

afterEach(() => {
  if (saved === undefined) delete process.env.PRODUCT_NAME;
  else process.env.PRODUCT_NAME = saved;
});

describe('productName', () => {
  it('is the site setting, trimmed', () => {
    process.env.PRODUCT_NAME = ' Example Imaging ';
    assert.strictEqual(productName(), 'Example Imaging');
  });

  it('is XNAT when unset or blank', () => {
    delete process.env.PRODUCT_NAME;
    assert.strictEqual(productName(), 'XNAT');
    process.env.PRODUCT_NAME = '  ';
    assert.strictEqual(productName(), 'XNAT');
  });
});
