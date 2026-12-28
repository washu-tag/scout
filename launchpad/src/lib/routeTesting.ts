// Import this file before any other `next` module: Next.js picks its AsyncLocalStorage at module load.
// Next.js internals below: an upgrade of `next` can break this file and the image build's type check, never the route.
import 'next/dist/server/node-environment-baseline';
import { encode, type JWT } from 'next-auth/jwt';
import type { NextRequest } from 'next/server';
import {
  workAsyncStorage,
  type WorkStore,
} from 'next/dist/server/app-render/work-async-storage.external';
import { workUnitAsyncStorage } from 'next/dist/server/app-render/work-unit-async-storage.external';
import { createRequestStoreForAPI } from 'next/dist/server/async-storage/request-store';

export function inNextRequestScope<T>(req: NextRequest, run: () => Promise<T>): Promise<T> {
  const workStore = {
    route: req.nextUrl.pathname,
    page: req.nextUrl.pathname,
    forceStatic: false,
    dynamicShouldError: false,
  } as WorkStore;
  const requestStore = createRequestStoreForAPI(
    req,
    req.nextUrl,
    { tags: [], expirationsByCacheKind: new Map() },
    undefined,
    undefined,
    undefined,
  );
  return workAsyncStorage.run(workStore, () => workUnitAsyncStorage.run(requestStore, run));
}

export async function sessionCookieFor(
  name: string,
  token: JWT,
  secret = process.env.NEXTAUTH_SECRET!,
): Promise<string> {
  return `${name}=${await encode({ token, secret })}`;
}
