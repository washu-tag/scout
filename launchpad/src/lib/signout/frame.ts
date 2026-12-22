import type { Recipe } from './recipes';

// The code of /_scout/signout.js, which runs in the sign-out page on an app host, in a hidden
// frame of the launchpad shell. page.ts serves this function's source text, so the body may use
// only its parameter: no import, no module constant. Helpers are object methods (a named
// function or arrow const would get a test runner's name helper in the served text).
//
// Messages: the page posts `scout:signout-ready`; the shell answers `scout:sign-out` with a
// nonce and the recipe; the page answers `scout:signed-out` with the nonce and `ok`.
export function startSignoutFrame(w: Window & typeof globalThis): void {
  const script = w.document.currentScript as HTMLScriptElement | null;
  if (!script || w.parent === w) return;
  const launchpad = new URL(script.src).origin;
  w.history.replaceState(null, '', w.location.pathname);
  type Answer = number | 'redirect' | 'error';
  const page = {
    log(step: string, status: Answer | boolean | string) {
      w.console.log(`[scout-signout-frame] ${step} ${status}`);
    },
    // One leading slash, no `//` and no backslash: the request stays on this host.
    safePath(path: unknown): path is string {
      return (
        typeof path === 'string' &&
        path.startsWith('/') &&
        !path.includes('//') &&
        !path.includes('\\')
      );
    },
    async request(step: string, path: string, method = 'GET'): Promise<Answer> {
      let answer: Answer;
      try {
        const res = await w.fetch(path, { method, redirect: 'manual', credentials: 'same-origin' });
        answer = res.type === 'opaqueredirect' ? 'redirect' : res.status;
      } catch {
        answer = 'error';
      }
      page.log(step, answer);
      return answer;
    },
    cookieNames(): string[] {
      return w.document.cookie
        .split(';')
        .map((pair) => pair.split('=')[0].trim())
        .filter(Boolean);
    },
    // Removes this host's browser storage; false when one removal threw.
    async removeStorage(): Promise<boolean> {
      let removed = true;
      const steps = [
        () => w.localStorage.clear(),
        () => w.sessionStorage.clear(),
        async () => {
          // Firefox before 126 cannot list the databases: R2.4 asks for every one, so the
          // removal counts as failed (ok false), and the other removals still run.
          if (typeof w.indexedDB.databases !== 'function') {
            page.log('indexedDB', 'unlisted');
            throw new Error('indexedDB unlisted');
          }
          for (const db of await w.indexedDB.databases()) {
            if (!db.name) continue;
            const request = w.indexedDB.deleteDatabase(db.name);
            await new Promise((resolve, reject) => {
              request.onsuccess = resolve;
              request.onblocked = resolve;
              request.onerror = reject;
            });
          }
        },
        async () => {
          for (const key of await w.caches.keys()) await w.caches.delete(key);
        },
        async () => {
          for (const registration of await w.navigator.serviceWorker.getRegistrations()) {
            await registration.unregister();
          }
        },
        () => {
          // Path=/ and never a Domain attribute: a parent domain's cookie stays. On https,
          // Secure too: without it a browser keeps a __Secure- or __Host- cookie.
          const secure = w.location.protocol === 'https:' ? '; Secure' : '';
          for (const name of page.cookieNames()) {
            w.document.cookie = `${name}=; Path=/; Max-Age=0${secure}`;
          }
          // A cookie still readable may be a parent domain's, which stays; a __Host- cookie
          // never is, so one left means the removal failed.
          const left = page.cookieNames();
          if (left.length) page.log('cookies-left', left.length);
          if (left.some((name) => name.startsWith('__Host-'))) throw new Error('cookie left');
          // The 2 lines below only close this step and the list; Node's coverage maps a
          // never-run range of the tsx output onto them.
          /* node:coverage ignore next 2 */
        },
      ];
      for (const step of steps) {
        try {
          await step();
        } catch {
          removed = false;
          page.log('removal', 'error');
        }
      }
      return removed;
    },
    async run(recipe: Recipe): Promise<boolean> {
      const probe = recipe?.probe;
      if (!page.safePath(recipe?.logout?.path) || (probe && !page.safePath(probe.path))) {
        page.log('recipe', 'refused');
        return false;
      }
      const before = await page.request('before', '/_scout/signout');
      const logout = await page.request('logout', recipe.logout.path, recipe.logout.method);
      const removed = await page.removeStorage();
      const probed = probe ? await page.request('probe', probe.path) : undefined;
      const after = await page.request('after', '/_scout/signout');
      const confirmed = recipe.deletesLoadBalancerCookies
        ? before === 200 && after === 'redirect'
        : after === 200 && (probe ? probed === probe.signedOut : logout !== 'error');
      return confirmed && removed;
    },
  };
  let started = false;
  w.addEventListener('message', (event: MessageEvent) => {
    const data = event.data;
    if (started || event.source !== w.parent || event.origin !== launchpad) return;
    if (data?.type !== 'scout:sign-out' || typeof data.nonce !== 'string' || !data.nonce) return;
    started = true;
    page.run(data.recipe).then((ok) => {
      page.log('result', ok);
      w.parent.postMessage({ type: 'scout:signed-out', nonce: data.nonce, ok }, launchpad);
    });
  });
  w.parent.postMessage({ type: 'scout:signout-ready' }, launchpad);
}
