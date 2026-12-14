import { afterEach, describe, expect, it, vi } from 'vitest';
import { createApi } from './api';
import { ApiError } from './http';

afterEach(() => {
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
});

const answers = (status: number, type = 'application/json') =>
  vi.stubGlobal(
    'fetch',
    vi.fn(async () => new Response('{}', { status, headers: { 'content-type': type } })),
  );

describe('the data the app opens with', () => {
  it('is live when the server answers', async () => {
    vi.stubEnv('DEV', false);
    answers(200);
    expect((await createApi())?.mode).toBe('live');
  });

  it.each([
    ['fails', () => answers(502)],
    ['answers a page', () => answers(200, 'text/html')],
    ['is unreachable', () => vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new TypeError()))],
  ])('is an error, not sample data, when the server %s', async (_, server) => {
    vi.stubEnv('DEV', false);
    server();
    await expect(createApi()).rejects.toBeInstanceOf(ApiError);
  });

  it('is sample data on the dev server without a backend', async () => {
    vi.stubEnv('DEV', true);
    answers(502);
    expect((await createApi())?.mode).toBe('sample');
  });

  it('is sample data in a build made for it', async () => {
    vi.stubEnv('DEV', false);
    vi.stubEnv('VITE_SAMPLE_DATA', 'true');
    vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new TypeError()));
    expect((await createApi())?.mode).toBe('sample');
  });
});
