import { ApiError, endedSession, signIn } from './http';
import { liveApi } from './live';
import type { Api } from './types';

/** The live API when the app's backend answers. Without one, the sample site on the dev server or
 *  in a build made with VITE_SAMPLE_DATA=true; other builds leave it out. Null while the window
 *  goes to sign in. */
export async function createApi(): Promise<Api | null> {
  try {
    const res = await fetch('/api/me', {
      credentials: 'same-origin',
      headers: { accept: 'application/json' },
    });
    const json = (res.headers.get('content-type') || '').includes('json');
    if (endedSession(res.status)) {
      if (signIn()) return null;
      throw new ApiError(res.status, 'Sign-in did not complete. Reload to try again.');
    }
    if (res.ok && json) return liveApi();
  } catch (e) {
    if (e instanceof ApiError) throw e;
  }
  if (!(import.meta.env.DEV || import.meta.env.VITE_SAMPLE_DATA === 'true'))
    throw new ApiError(0, "Data Explorer's server is not answering.");
  const { sampleApi } = await import('./sample');
  return sampleApi();
}
