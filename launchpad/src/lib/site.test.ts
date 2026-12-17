import assert from 'node:assert/strict';
import { afterEach, describe, it } from 'node:test';
import { productName, showDeveloperCredit, siteName } from './site';

const saved = { ...process.env };

afterEach(() => {
  for (const key of ['PRODUCT_NAME', 'SCOUT_ENV', 'SHOW_DEVELOPER_CREDIT']) {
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

describe('siteName', () => {
  it('is the site setting, trimmed', () => {
    process.env.SCOUT_ENV = ' Example Site ';
    process.env.PRODUCT_NAME = 'Example Imaging';
    assert.strictEqual(siteName(), 'Example Site');
  });

  it('is the product name when unset or blank', () => {
    process.env.PRODUCT_NAME = 'Example Imaging';
    delete process.env.SCOUT_ENV;
    assert.strictEqual(siteName(), 'Example Imaging');
    process.env.SCOUT_ENV = '  ';
    assert.strictEqual(siteName(), 'Example Imaging');
    delete process.env.PRODUCT_NAME;
    assert.strictEqual(siteName(), 'XNAT');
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
