import assert from 'node:assert/strict';
import { mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { after, describe, it } from 'node:test';
import { connectionConfig, type Tokens } from './connection';

const HOST = 'scout.abc123.us-east-1.rds.amazonaws.com';
const dir = mkdtempSync(path.join(tmpdir(), 'launchpad-ca-'));
const ca = path.join(dir, 'global-bundle.pem');
writeFileSync(ca, 'test bundle');
const iamUrl = `postgresql://launchpad_iam@${HOST}:5432/launchpad?sslmode=verify-full&sslrootcert=${ca}`;

function recorder() {
  const calls: unknown[][] = [];
  let issued = 0;
  const tokens: Tokens = (...target) => {
    calls.push(target);
    return async () => `token-${++issued}`;
  };
  return { calls, tokens };
}

describe('connection config', () => {
  after(() => rmSync(dir, { recursive: true }));

  it('passes the URL through unchanged without RDS IAM auth', () => {
    const url = 'postgresql://launchpad:secret@db:5432/launchpad?sslmode=no-verify';
    assert.deepEqual(connectionConfig(url, false), { connectionString: url });
  });

  it('logs in with a fresh token on each new connection', async () => {
    const { calls, tokens } = recorder();
    const config = connectionConfig(iamUrl, true, tokens);
    assert.equal(config.connectionString, undefined);
    assert.equal(typeof config.password, 'function');
    assert.deepEqual(calls, [[HOST, 5432, 'launchpad_iam']]);
    const password = config.password as () => Promise<string>;
    assert.equal(await password(), 'token-1');
    assert.equal(await password(), 'token-2');
    assert.equal(config.host, HOST);
    assert.equal(config.port, 5432);
    assert.equal(config.user, 'launchpad_iam');
    assert.equal(config.database, 'launchpad');
  });

  it('signs tokens with the SDK default credentials in AWS_REGION', async () => {
    const saved = process.env;
    process.env = {
      ...saved,
      AWS_REGION: 'us-east-1',
      AWS_ACCESS_KEY_ID: 'test-key-id',
      AWS_SECRET_ACCESS_KEY: 'test-secret',
      AWS_PROFILE: undefined,
    };
    try {
      const password = connectionConfig(iamUrl, true).password as () => Promise<string>;
      const token = new URL(`https://${await password()}`);
      assert.equal(token.host, `${HOST}:5432`);
      assert.equal(token.searchParams.get('Action'), 'connect');
      assert.equal(token.searchParams.get('DBUser'), 'launchpad_iam');
      assert.equal(token.searchParams.get('X-Amz-Expires'), '900');
      assert.match(
        token.searchParams.get('X-Amz-Credential')!,
        /^test-key-id\/\d{8}\/us-east-1\/rds-db\//,
      );
    } finally {
      process.env = saved;
    }
  });

  it('verifies the server against the CA bundle the URL names', () => {
    const { ssl } = connectionConfig(iamUrl, true);
    assert.ok(ssl && typeof ssl === 'object');
    assert.equal(ssl.ca, 'test bundle');
    assert.notEqual(ssl.rejectUnauthorized, false);
  });

  it('signs for port 5432 when the URL has none', () => {
    const { calls, tokens } = recorder();
    connectionConfig(iamUrl.replace(':5432', ''), true, tokens);
    assert.deepEqual(calls, [[HOST, 5432, 'launchpad_iam']]);
  });

  for (const sslmode of ['no-verify', 'require', 'verify-ca', null]) {
    it(`refuses to send a token with sslmode=${sslmode}`, () => {
      const url = new URL(iamUrl);
      if (sslmode) url.searchParams.set('sslmode', sslmode);
      else url.searchParams.delete('sslmode');
      assert.throws(() => connectionConfig(url.href, true), /verify-full/);
    });
  }

  it('reads sslmode as pg does, the last one winning', () => {
    const url = `${iamUrl}&sslmode=disable`;
    assert.throws(() => connectionConfig(url, true), /verify-full/);
  });

  it('refuses a URL that still carries a password', () => {
    const url = iamUrl.replace('launchpad_iam@', 'launchpad_iam:secret@');
    assert.throws(() => connectionConfig(url, true), /has a password/);
  });

  it('refuses a URL without a user', () => {
    const url = iamUrl.replace('launchpad_iam@', '');
    assert.throws(() => connectionConfig(url, true), /host and user/);
  });
});
