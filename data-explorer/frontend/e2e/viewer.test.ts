import { execFileSync } from 'node:child_process';
import { mkdtempSync, readFileSync, rmSync } from 'node:fs';
import { createServer, type Server } from 'node:http';
import type { AddressInfo } from 'node:net';
import { tmpdir } from 'node:os';
import { extname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { chromium, type Browser, type Page } from 'playwright-core';
import { afterAll, beforeAll, describe, expect, it } from 'vitest';

const FRONTEND = fileURLToPath(new URL('..', import.meta.url));
// The backend's policy (content_security_policy in data_explorer_app/app.py), less frame-ancestors;
// tests/test_security.py checks the two match.
const CSP =
  "default-src 'self'; script-src 'self' 'wasm-unsafe-eval'; worker-src 'self'; " +
  "img-src 'self' data: blob:; style-src 'self'; font-src 'self'; frame-src 'none'; " +
  "object-src 'none'; base-uri 'none'; form-action 'self'";
const TYPES: Record<string, string> = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'text/javascript',
  '.css': 'text/css',
  '.wasm': 'application/wasm',
  '.dcm': 'application/dicom',
};

let out = '';
let server: Server | undefined;
let browser: Browser | undefined;
let origin = '';

function serve(root: string) {
  return createServer((req, res) => {
    const path = new URL(req.url ?? '/', 'http://localhost').pathname;
    const file = join(root, path === '/' ? 'index.html' : path);
    let body: Buffer;
    try {
      body = readFileSync(file);
    } catch {
      res.writeHead(404).end();
      return;
    }
    res
      .writeHead(200, {
        'Content-Type': TYPES[extname(file)] ?? 'application/octet-stream',
        'Content-Security-Policy': CSP,
        'X-Content-Type-Options': 'nosniff',
      })
      .end(body);
  });
}

async function launch() {
  try {
    return await chromium.launch({ channel: 'chrome' });
  } catch (chrome) {
    try {
      return await chromium.launch();
    } catch {
      throw new Error(
        'The image viewer test needs Google Chrome, or Chromium from ' +
          `"npx playwright-core install chromium". Chrome didn't start: ${(chrome as Error).message}`,
      );
    }
  }
}

beforeAll(async () => {
  out = mkdtempSync(join(tmpdir(), 'viewer-test-'));
  execFileSync(
    process.execPath,
    [
      join(FRONTEND, 'node_modules/vite/bin/vite.js'),
      'build',
      'e2e',
      '--config',
      'vite.config.ts',
      '--outDir',
      out,
      '--logLevel',
      'error',
    ],
    { cwd: FRONTEND, env: { ...process.env, NODE_ENV: 'production' } },
  );
  server = serve(out);
  await new Promise<void>((resolve) => server!.listen(0, '127.0.0.1', resolve));
  origin = `http://127.0.0.1:${(server.address() as AddressInfo).port}`;
  browser = await launch();
}, 120_000);

afterAll(async () => {
  await browser?.close();
  server?.close();
  if (out) rmSync(out, { recursive: true, force: true });
});

/** The viewer once it has shown a fixture or given up, and what has gone wrong on the page. */
async function show(name: string) {
  const page = await browser!.newPage();
  const problems: string[] = [];
  page.on('pageerror', (e) => problems.push(`page error: ${e.message}`));
  page.on('console', (m) => {
    if (m.worker() && m.type() === 'error') problems.push(`worker error: ${m.text()}`);
    else if (m.text().startsWith('securitypolicyviolation')) problems.push(m.text());
  });
  await page.addInitScript(() =>
    document.addEventListener('securitypolicyviolation', (e) =>
      console.error(
        `securitypolicyviolation: ${e.effectiveDirective} ${e.blockedURI} at ${e.sourceFile}:${e.lineNumber}`,
      ),
    ),
  );
  await page.goto(`${origin}/?fixture=${name}`);
  const stage = page.locator('.stage');
  await expect
    .poll(async () => `${await stage.getAttribute('aria-label')}: ${await stage.textContent()}`, {
      timeout: 30_000,
    })
    .toMatch(/^Image |Couldn't load the images\./);
  expect(await stage.textContent()).not.toContain("Couldn't load the images.");
  return { page, problems, stage };
}

/** How many grey levels the viewport shows, and a checksum of them. */
const pixels = (page: Page) =>
  page.locator('.stage canvas.cornerstone-canvas').evaluate((canvas: HTMLCanvasElement) => {
    const { data } = canvas.getContext('2d')!.getImageData(0, 0, canvas.width, canvas.height);
    const levels = new Set<number>();
    let sum = 0;
    for (let i = 0; i < data.length; i += 4) {
      levels.add(data[i]);
      sum = (sum * 31 + data[i]) >>> 0;
    }
    return { levels: levels.size, sum };
  });

const drawn = ({ page, problems }: Awaited<ReturnType<typeof show>>) =>
  expect
    .poll(async () => ({ drawn: (await pixels(page)).levels > 16, problems }), { timeout: 10_000 })
    .toEqual({ drawn: true, problems: [] });

describe('the built image viewer in Chrome, under the backend CSP', () => {
  it.each([
    ['single', 'single-frame Explicit VR Little Endian'],
    ['jpeg-baseline', 'JPEG Baseline, decoded with WebAssembly in a worker'],
  ])('shows %s DICOM (%s)', async (name) => {
    const s = await show(name);
    expect(await s.stage.getAttribute('aria-label')).toBe(`Image 1 of 1, scan ${name}`);
    await drawn(s);
    await s.page.close();
  });

  it('shows each frame of a multiframe DICOM as its own image', async () => {
    const s = await show('multiframe');
    expect(await s.stage.getAttribute('aria-label')).toBe('Image 2 of 3, scan multiframe');
    await drawn(s);
    const before = (await pixels(s.page)).sum;
    await s.stage.press('ArrowDown');
    await expect
      .poll(() => s.stage.getAttribute('aria-label'))
      .toBe('Image 3 of 3, scan multiframe');
    await expect.poll(async () => (await pixels(s.page)).sum).not.toBe(before);
    await drawn(s);
    await s.page.close();
  });

  it("says so when a scan's image can't be read", async () => {
    const page = await browser!.newPage();
    await page.goto(`${origin}/?fixture=missing`);
    await expect
      .poll(() => page.locator('.stage').textContent(), { timeout: 30_000 })
      .toContain("Couldn't load the images.");
    await page.close();
  });
});
