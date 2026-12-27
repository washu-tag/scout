// Checks what only the built server shows: Next.js's own headers, methods and start-up.
// Run after `npm run build`.
import assert from 'node:assert/strict';
import { spawn, type ChildProcess } from 'node:child_process';
import { once } from 'node:events';
import { request, type IncomingMessage } from 'node:http';
import { after, before, describe, it } from 'node:test';
import { runInNewContext } from 'node:vm';

const PORT = 3907;
const ROUTE = '/.scout/clear-login';
const settings = {
  PATH: process.env.PATH,
  NODE_ENV: 'production',
  PORT: String(PORT),
  HOSTNAME: '127.0.0.1',
  NEXTAUTH_URL: 'https://scout.test',
  NEXTAUTH_SECRET: 'made-up',
  LAUNCHPAD_CLEAR_APP_LOGINS: 'true',
  LAUNCHPAD_EDGE_USER_HEADER: 'X-User',
};
const start = (change = {}) =>
  spawn(process.execPath, ['.next/standalone/server.js'], {
    env: { ...settings, ...change } as unknown as NodeJS.ProcessEnv,
    stdio: ['ignore', 'pipe', 'pipe'],
  });

async function ask(method: string, path: string, headers = {}) {
  const call = request({ host: '127.0.0.1', port: PORT, method, path, headers });
  call.end();
  const [response] = (await once(call, 'response')) as [IncomingMessage];
  let body = '';
  for await (const chunk of response) body += chunk;
  return { status: response.statusCode, headers: response.headers, body };
}
const app = { host: 'grafana.scout.test' };

describe('the built server', () => {
  let server: ChildProcess;
  before(async () => {
    server = start();
    for (let i = 0; i < 100; i++) {
      if (await ask('GET', ROUTE, app).catch(() => null)) return;
      await new Promise((resolve) => setTimeout(resolve, 100));
    }
    assert.fail('the server did not start in 10 s');
  });
  after(() => server.kill());

  it('serves the clear route with a policy of its own, and lets the launchpad frame it', async () => {
    const page = await ask('GET', ROUTE, app);
    assert.strictEqual(page.status, 200);
    assert.strictEqual(page.headers['x-frame-options'], undefined);
    assert.strictEqual(
      page.headers['content-security-policy'],
      "default-src 'none'; script-src 'self'; frame-ancestors https://scout.test",
    );
    const script = await ask('GET', `${ROUTE}?script=1`, app);
    const listeners: string[] = [];
    const frame = {
      window: {},
      parent: {},
      addEventListener: (type: string) => listeners.push(type),
    };
    runInNewContext(script.body, frame);
    assert.deepStrictEqual(listeners, ['message'], 'the served script loads without its bundle');
    assert.match(script.body, /localStorage\.clear/);
    const cleared = await ask('POST', ROUTE, { ...app, origin: 'https://scout.test' });
    assert.strictEqual(cleared.body, '{"cleared":true}');
  });

  it('answers no preflight and no other method', async () => {
    for (const method of ['PUT', 'DELETE', 'PATCH'])
      assert.strictEqual((await ask(method, ROUTE, app)).status, 405, method);
    const preflight = await ask('OPTIONS', ROUTE, { ...app, origin: 'https://scout.test' });
    assert.strictEqual(preflight.headers['access-control-allow-origin'], undefined);
    assert.strictEqual(preflight.headers['access-control-allow-headers'], undefined);
  });

  it('keeps every other page out of frames, and may call the app hosts', async () => {
    for (const path of ['/', '/.scout/x', `${ROUTE}/`, `${ROUTE}/x`, `${ROUTE}x`]) {
      const { headers } = await ask('GET', path, { host: 'scout.test' });
      assert.strictEqual(headers['x-frame-options'], 'DENY', path);
      assert.match(
        String(headers['content-security-policy']),
        /connect-src 'self' https:\/\/\*\.scout\.test/,
        path,
      );
    }
  });

  it('does not start with a setting it cannot read', { timeout: 15_000 }, async () => {
    const broken = start({ PORT: String(PORT + 1), LAUNCHPAD_APP_COOKIES: 'made-up-value' });
    let log = '';
    broken.stderr!.on('data', (chunk) => (log += chunk));
    const [code] = await once(broken, 'exit');
    assert.strictEqual(code, 1);
    assert.match(log, /LAUNCHPAD_APP_COOKIES is missing or not valid/);
    assert.ok(!log.includes('made-up-value'));
  });
});
