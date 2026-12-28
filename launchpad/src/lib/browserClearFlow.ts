import { signOut } from 'next-auth/react';
import { createClearFlow, createClearing } from './clearFlow';
import { clearStorage } from './clearStorage';

// Binds the clear flow (ADR 0051) to the browser; every decision is in clearFlow and shellAccess.
const inBrowser = typeof window !== 'undefined';
const clearing = createClearing(inBrowser ? window.BroadcastChannel : undefined);

export const onClearing = clearing.listen;

export const clearFlow = createClearFlow({
  fetch: (input, init) => window.fetch(input, init),
  sleep: (ms) => new Promise((resolve) => setTimeout(resolve, ms)),
  locks: inBrowser ? window.navigator.locks : undefined,
  clearStorage: (host, timeoutMs) => clearStorage(window, host, timeoutMs),
  clearing: clearing.send,
  signOut: () => signOut({ redirect: false }),
});
