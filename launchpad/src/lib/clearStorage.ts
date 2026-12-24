const CLEAR = 'scout:clear-storage';
const CLEARED = 'scout:storage-cleared';

// Runs on the app host, because Safari's engine keeps localStorage when only Clear-Site-Data
// asks. It waits for the launchpad's message: a load balancer can replace the page's policy, and
// then any site could frame it.
export function emptyStorage(clear: string, cleared: string, launchpad: string) {
  if (parent === window) return;
  const empty = async () => {
    localStorage.clear();
    sessionStorage.clear();
    const databases = async () => (await indexedDB.databases?.()) ?? [];
    await Promise.all(
      (await databases()).map(
        ({ name }) =>
          new Promise((resolve, reject) => {
            const request = indexedDB.deleteDatabase(name!);
            request.onsuccess = resolve;
            request.onerror = reject;
            request.onblocked = reject;
          }),
      ),
    );
    for (const key of await caches.keys()) await caches.delete(key);
    for (const worker of (await navigator.serviceWorker?.getRegistrations()) ?? []) {
      await worker.unregister();
    }
    const left = [localStorage, sessionStorage, await databases(), await caches.keys()];
    return left.every(({ length }) => length === 0);
  };
  addEventListener('message', async (event) => {
    if (event.origin !== launchpad || event.source !== parent || event.data?.type !== clear) return;
    const ok = await empty().catch(() => false);
    parent.postMessage({ type: cleared, ok }, launchpad);
  });
}

export function storagePage(launchpad: string): Response {
  return new Response('<!doctype html><script src="/.scout/clear-login?script=1"></script>', {
    headers: {
      'Content-Type': 'text/html; charset=utf-8',
      'Cache-Control': 'no-store',
      'Content-Security-Policy': `default-src 'none'; script-src 'self'; frame-ancestors ${launchpad}`,
    },
  });
}

export function storageScript(launchpad: string): Response {
  const values = [CLEAR, CLEARED, launchpad].map((value) => JSON.stringify(value));
  return new Response(`(${emptyStorage})(${values.join(', ')});`, {
    headers: {
      'Content-Type': 'text/javascript; charset=utf-8',
      'Cache-Control': 'no-store',
      'X-Content-Type-Options': 'nosniff',
    },
  });
}

// Empties an app host's storage from the launchpad page, through a hidden frame of that host.
export function clearStorage(page: Window, host: string, timeoutMs: number): Promise<boolean> {
  return new Promise((resolve) => {
    const origin = `https://${host}`;
    const frame = page.document.createElement('iframe');
    const finish = (ok: boolean) => {
      clearTimeout(timer);
      page.removeEventListener('message', onMessage);
      frame.remove();
      resolve(ok);
    };
    const onMessage = (event: MessageEvent) => {
      if (event.origin !== origin || event.source !== frame.contentWindow) return;
      if (event.data?.type === CLEARED) finish(event.data.ok === true);
    };
    const timer = setTimeout(() => finish(false), timeoutMs);
    page.addEventListener('message', onMessage);
    frame.addEventListener('load', () => frame.contentWindow?.postMessage({ type: CLEAR }, origin));
    frame.hidden = true;
    frame.src = `${origin}/.scout/clear-login`;
    page.document.body.append(frame);
  });
}
