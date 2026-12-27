import { signIn, signOut } from 'next-auth/react';
import { createClearFlow, createClearing, type SignInResult } from './clearFlow';
import { clearStorage } from './clearStorage';
import { throughClear } from './shellAccess';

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
});

export function startSignIn(clearsAppLogins: boolean): Promise<SignInResult> {
  return throughClear(
    clearsAppLogins,
    () => signIn('keycloak', { callbackUrl: window.location.href }),
    clearFlow.signInAfterClear,
  ).catch(() => false);
}

export function startSignOut(clearsAppLogins: boolean): Promise<unknown> {
  return throughClear(
    clearsAppLogins,
    () => signOut({ redirect: false }),
    clearFlow.signOutAfterClear,
  );
}
