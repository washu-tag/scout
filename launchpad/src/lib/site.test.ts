import assert from 'node:assert/strict';
import { afterEach, describe, it } from 'node:test';
import { productName, showDeveloperCredit } from './site';

const saved = { ...process.env };

afterEach(() => {
  for (const key of ['PRODUCT_NAME', 'SHOW_DEVELOPER_CREDIT']) {
    if (saved[key] === undefined) delete process.env[key];
    else process.env[key] = saved[key];
  }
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

describe('showDeveloperCredit', () => {
  it('shows the credit unless the site turns it off', () => {
    delete process.env.SHOW_DEVELOPER_CREDIT;
    assert.strictEqual(showDeveloperCredit(), true);
    process.env.SHOW_DEVELOPER_CREDIT = 'true';
    assert.strictEqual(showDeveloperCredit(), true);
    process.env.SHOW_DEVELOPER_CREDIT = 'false';
    assert.strictEqual(showDeveloperCredit(), false);
  });
});
