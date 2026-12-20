import type { SignOutHost } from './hosts';
import { userServerRecipe, type Recipe } from './recipes';
import { ANSWER_MS, HUB_ANSWER_MS, READY_MS, SERVER_ANSWER_MS, SERVERS_MS } from './timings';

// The shell's side of Sign out (docs/internal/authentication.md): one hidden frame per app
// host and per Notebooks user server, then POST /api/signout, then the end address. Every
// browser call goes through SignOutEnv, so the order and the timings run on a fake clock in
// the unit tests.

export const SERVER_LIST_KEY = 'scout:signout-servers';
const SIGNOUT_FRAME_SANDBOX = 'allow-scripts allow-same-origin';
// Only when neither the server's answer nor the layout gives an end address (a dev server).
const NO_END_ADDRESS = '/api/auth/signin';

export interface ServerEntry {
  origin: string;
  prefix: string;
}

export type FrameResult = 'confirmed' | 'not-confirmed' | 'no-answer';

interface MessageTarget {
  postMessage(message: unknown, targetOrigin: string): void;
}

export interface SignOutEnv {
  // Shows "Signing out…" and removes the tab's app frames.
  coverPage(): void;
  createFrame(url: string): { window: MessageTarget | null; remove(): void };
  listen(handler: (event: { source: unknown; origin: string; data: unknown }) => void): () => void;
  randomUUID(): string;
  now(): number;
  setTimeout(fn: () => void, ms: number): void;
  fetch(url: string, init: RequestInit): Promise<Response>;
  replace(url: string): void;
  log(line: string): void;
  storage: Pick<Storage, 'getItem' | 'setItem'>;
}

export interface FrameMatch {
  window: unknown;
  origin: string;
  nonce: string;
  started: boolean;
  result?: FrameResult;
}

// A message counts only from the frame's own window and host origin; an answer only once,
// after the start message, with the frame's nonce.
export function acceptMessage<F extends FrameMatch>(
  frames: F[],
  event: { source: unknown; origin: string; data: unknown },
): { frame: F; kind: 'ready' } | { frame: F; kind: 'answer'; ok: boolean } | null {
  const data = event.data as { type?: unknown; nonce?: unknown; ok?: unknown } | null;
  const frame = frames.find((f) => f.window === event.source && f.origin === event.origin);
  if (!frame || !data) return null;
  if (data.type === 'scout:signout-ready') return { frame, kind: 'ready' };
  if (
    data.type === 'scout:signed-out' &&
    frame.started &&
    !frame.result &&
    data.nonce === frame.nonce
  ) {
    return { frame, kind: 'answer', ok: data.ok === true };
  }
  return null;
}

const ORIGIN = /^https?:\/\/[^/]+$/;
const PREFIX = /^\/user\/[^/]+\/(?:[^/]+\/)?$/;

export function serverList(storage: Pick<Storage, 'getItem' | 'setItem'>) {
  const read = (): ServerEntry[] => {
    try {
      const value: unknown = JSON.parse(storage.getItem(SERVER_LIST_KEY) ?? '[]');
      if (!Array.isArray(value)) return [];
      return value.filter(
        (e): e is ServerEntry =>
          typeof e?.origin === 'string' &&
          ORIGIN.test(e.origin) &&
          typeof e.prefix === 'string' &&
          PREFIX.test(e.prefix),
      );
    } catch {
      return [];
    }
  };
  const same = (a: ServerEntry, b: ServerEntry) => a.origin === b.origin && a.prefix === b.prefix;
  const write = (entries: ServerEntry[]) =>
    storage.setItem(SERVER_LIST_KEY, JSON.stringify(entries));
  return {
    read,
    add: (entry: ServerEntry) => {
      const entries = read();
      if (!entries.some((e) => same(e, entry))) write([...entries, entry]);
    },
    drop: (entry: ServerEntry) => write(read().filter((e) => !same(e, entry))),
  };
}

// A Notebooks frame reported `scout:location`: a path under /user/<name>/ is a user server,
// stored with the origin the message came from (never one made from a host or user name).
export function rememberServer(
  storage: Pick<Storage, 'getItem' | 'setItem'>,
  origin: string,
  href: string,
) {
  let url: URL;
  try {
    url = new URL(href);
  } catch {
    return;
  }
  const prefix = /^\/user\/[^/]+\//.exec(url.pathname)?.[0];
  if (prefix && url.origin === origin) serverList(storage).add({ origin, prefix });
}

export function onPageShow(event: { persisted: boolean }, reload: () => void) {
  if (event.persisted) reload();
}

export function createSignOutFrame(doc: Document, url: string) {
  const frame = doc.createElement('iframe');
  frame.setAttribute('sandbox', SIGNOUT_FRAME_SANDBOX);
  frame.hidden = true;
  frame.src = url;
  doc.body.appendChild(frame);
  return { window: frame.contentWindow, remove: () => frame.remove() };
}

interface FrameState extends FrameMatch {
  window: MessageTarget | null;
  host: string;
  recipe: Recipe;
  hub: boolean;
  server?: ServerEntry;
  ready: boolean;
  done: Promise<FrameResult>;
  settle(result: FrameResult): void;
}

export async function runSignOut(
  env: SignOutEnv,
  hosts: SignOutHost[],
  endAddress: string,
): Promise<void> {
  env.coverPage();
  const clickAt = env.now();
  const servers = serverList(env.storage);
  const entries = [
    ...hosts.map((h) => ({
      host: h.host,
      origin: `https://${h.host}`,
      recipe: h.recipe,
      hub: h.signOut === 'jupyterhub',
    })),
    ...servers.read().map((s) => ({
      host: new URL(s.origin).host,
      origin: s.origin,
      recipe: userServerRecipe(s.prefix),
      hub: false,
      server: s,
    })),
  ];
  const frames: FrameState[] = entries.map((entry) => {
    const nonce = env.randomUUID();
    const created = env.createFrame(`${entry.origin}/_scout/signout`);
    // A plain Promise: Promise.withResolvers is missing in browsers Next.js 16 supports.
    let resolve!: (result: FrameResult) => void;
    const done = new Promise<FrameResult>((r) => (resolve = r));
    const state: FrameState = {
      ...entry,
      nonce,
      window: created.window,
      started: false,
      ready: false,
      done,
      settle: (result) => {
        if (state.result) return;
        state.result = result;
        env.log(['[scout-signout]', state.host, result, env.now() - clickAt].join(' '));
        resolve(result);
      },
    };
    return state;
  });
  const start = (frame: FrameState) => {
    frame.started = true;
    frame.window?.postMessage(
      { type: 'scout:sign-out', nonce: frame.nonce, recipe: frame.recipe },
      frame.origin,
    );
  };

  // The hub stops the user's servers, so it starts after every user-server frame answered,
  // at SERVERS_MS at the latest (each user-server frame gives up at ANSWER_MS = SERVERS_MS).
  let serversDone = false;
  const startHubs = () => {
    for (const hub of frames.filter((f) => f.hub && f.ready && !f.started && !f.result)) {
      start(hub);
      env.setTimeout(() => hub.settle('no-answer'), HUB_ANSWER_MS);
    }
  };
  const serversFinished = () => {
    serversDone = true;
    startHubs();
  };
  void Promise.all(frames.filter((f) => f.server).map((f) => f.done)).then(serversFinished);
  env.setTimeout(serversFinished, SERVERS_MS);

  function onMessage(event: Parameters<Parameters<SignOutEnv['listen']>[0]>[0]) {
    const match = acceptMessage(frames, event);
    if (!match) return;
    if (match.kind === 'answer') {
      match.frame.settle(match.ok ? 'confirmed' : 'not-confirmed');
    } else if (!match.frame.ready) {
      match.frame.ready = true;
      if (!match.frame.hub) start(match.frame);
      else if (serversDone) startHubs();
    }
  }
  const stop = env.listen(onMessage);
  /* node:coverage ignore next 12 */
  // The 10 lines below run in every runSignOut test; Node's coverage maps never-run ranges of
  // the tsx (esbuild) output onto them.
  for (const frame of frames) {
    if (frame.hub) env.setTimeout(() => !frame.ready && frame.settle('no-answer'), READY_MS);
    else env.setTimeout(() => frame.settle('no-answer'), ANSWER_MS);
  }

  await Promise.all(frames.map((f) => f.done));
  stop();
  for (const frame of frames) {
    if (frame.server && frame.result === 'confirmed') servers.drop(frame.server);
  }

  // Step 2, and nothing else to the launchpad's host before location.replace.
  const controller = new AbortController();
  const answer = await Promise.race([
    env
      .fetch('/api/signout', {
        method: 'POST',
        credentials: 'same-origin',
        signal: controller.signal,
      })
      .then((res) => res.json())
      .then((body: { redirectUrl?: unknown }) =>
        typeof body?.redirectUrl === 'string' ? body.redirectUrl : null,
      )
      .catch(() => null),
    new Promise<null>((resolve) =>
      env.setTimeout(() => {
        controller.abort();
        resolve(null);
      }, SERVER_ANSWER_MS),
    ),
  ]);
  env.replace(answer || endAddress || NO_END_ADDRESS);
}

// The browser's side of SignOutEnv: `coverPage` comes from the shell, which renders the overlay.
export function browserSignOutEnv(
  w: Window & typeof globalThis,
  coverPage: () => void,
): SignOutEnv {
  return {
    coverPage,
    createFrame: (url) => createSignOutFrame(w.document, url),
    listen: (handler) => {
      w.addEventListener('message', handler);
      return () => w.removeEventListener('message', handler);
    },
    randomUUID: () => w.crypto.randomUUID(),
    now: () => Date.now(),
    setTimeout: (fn, ms) => void w.setTimeout(fn, ms),
    fetch: (url, init) => w.fetch(url, init),
    replace: (url) => w.location.replace(url),
    log: (line) => w.console.info(line),
    storage: w.localStorage,
  };
}

// A `scout:location` from the frame of a Notebooks chip (its host is a `jupyterhub` entry of
// the host list) may name a user server; any other chip's frame never adds one.
export function rememberNotebooksServer(
  storage: Pick<Storage, 'getItem' | 'setItem'>,
  hosts: SignOutHost[],
  chipHref: string,
  origin: string,
  href: string,
) {
  // new URL, not URL.parse: URL.parse is missing in browsers Next.js 16 supports.
  let chipHost: string;
  try {
    chipHost = new URL(chipHref).host;
  } catch {
    return;
  }
  if (hosts.some((h) => h.signOut === 'jupyterhub' && h.host === chipHost)) {
    rememberServer(storage, origin, href);
  }
}

// Back after Sign out: a page the browser restores from the back-forward cache loads again.
// The shell's effect; returns its cleanup.
export function reloadOnPageShow() {
  const onShow = (event: PageTransitionEvent) => onPageShow(event, () => window.location.reload());
  window.addEventListener('pageshow', onShow);
  return () => window.removeEventListener('pageshow', onShow);
}

// The shell's Sign out button: runs once per page. `overlay` renders the overlay and drops the
// app frames (flushSync) before any sign-out frame exists; then the three steps run.
export function shellSignOut(
  running: { current: boolean },
  hosts: SignOutHost[],
  endAddress: string,
  overlay: {
    flushSync: (render: () => void) => void;
    setMenu: (menu: null) => void;
    setSigningOut: (signingOut: boolean) => void;
  },
) {
  return () => {
    if (running.current) return;
    running.current = true;
    const cover = () =>
      overlay.flushSync(() => {
        overlay.setMenu(null);
        overlay.setSigningOut(true);
      });
    void runSignOut(browserSignOutEnv(window, cover), hosts, endAddress);
  };
}
