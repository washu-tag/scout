'use client';

import React, { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import Link from 'next/link';
import { usePathname, useRouter } from 'next/navigation';
import { useSession, signIn } from 'next-auth/react';
import { FaBars, FaBook, FaMoon, FaSignOutAlt, FaSun, FaTimes } from 'react-icons/fa';
import { HiArrowRight, HiOutlineExternalLink } from 'react-icons/hi';
import { ChipIcon } from '@/components/catalog/CatalogSections';
import { ChipAnchor } from '@/components/shell/ChipAnchor';
import { NoticeBell, NoticesPanel, useNoticeSummary } from '@/components/shell/Notices';
import { clearFlow, onClearing } from '@/lib/browserClearFlow';
import { DEFAULT_ICON, ICONS } from '@/lib/catalog/icons';
import {
  chipTarget,
  currentChip,
  deepPath,
  frameUrl,
  isChipOrigin,
  isCurrentChip,
  isHeadingLink,
  openRequest,
  railBlocks,
  railSections,
  recentApps,
  shellApp,
  shellLocation,
  shellPath,
  type ShellSection,
} from '@/lib/catalog/shell';
import type { Origin } from '@/lib/catalog/assemble';
import { TONES, type ToneName } from '@/lib/catalog/tones';
import { EVERY_APP, type OpenResult } from '@/lib/clearFlow';
import type { RenderChip } from '@/lib/catalog/types';
import { edgeSessionGone, sessionGate, sessionRecovery } from '@/lib/sessionRecovery';
import {
  accessAfter,
  accessOnRetry,
  chipAccess,
  claimOnce,
  flowQueue,
  unclearedPage,
  type ShellAccess,
} from '@/lib/shellAccess';

interface ShellClientProps {
  sections: ShellSection[];
  origin: Origin;
  unframed: string[];
  siteName: string;
  docsUrl: string;
  notices: boolean;
  clearsAppLogins: boolean;
  children: React.ReactNode;
}

const ACCOUNT_MENU = '@account';
const MENU_PANEL = 'scout-rail-menu';
const NOTICES_MENU = '@notices';
const SESSION_CHECK_MS = 60_000;
const RECOVERY_KEY = 'scout-shell-session-recovery';
const RECOVERY_BACKOFF_MS = 60_000;
const SIGN_OUT_KEY = 'scout-shell-mismatch-sign-out';
const EDGE_SIGN_IN_KEY = 'scout-shell-edge-sign-in';
const ARRIVAL_SIGN_IN_KEY = 'scout-shell-arrival-sign-in';
// One automatic sign-in and one automatic Sign out per tab in this time, in case the launchpad's
// session keeps failing right after one.
const AUTOMATIC_STEP_BACKOFF_MS = 5 * 60_000;
const LEAVING_TTL_MS = 30_000;
const MAX_OPEN_APPS = 3;
// A sandboxed app keeps scripts, its own origin, forms, dialogs and downloads, but
// can't open popups or navigate the launchpad window.
const FRAME_SANDBOX = 'allow-scripts allow-same-origin allow-forms allow-modals allow-downloads';
const FRAME_ALLOW = 'clipboard-read; clipboard-write; fullscreen';
// Chrome ignores wildcard origins here, so an app whose frame moves to per-user
// subdomains needs '*'; the CSP's frame-src still keeps it on Scout's subdomains.
const CROSS_ORIGIN_FRAME_ALLOW = 'clipboard-read *; clipboard-write *; fullscreen *';

const MENU =
  'fixed left-[76px] z-30 w-80 max-h-[calc(100vh-24px)] overflow-y-auto rounded-xl border border-slate-200 bg-white p-1.5 shadow-lg dark:border-slate-700 dark:bg-slate-900 max-sm:left-2 max-sm:right-2 max-sm:w-auto';
const MENU_ITEM =
  'flex w-full items-center gap-3 rounded-lg px-2.5 py-2 text-left text-sm text-slate-700 no-underline hover:bg-slate-100 dark:text-slate-200 dark:hover:bg-slate-800 cursor-pointer max-sm:min-h-11';
const MENU_ICON = 'text-base text-slate-500 dark:text-slate-400';
const MENU_MARGIN = 12;

const claimStep = (key: string) =>
  claimOnce(() => sessionStorage, key, AUTOMATIC_STEP_BACKOFF_MS, Date.now());

function railItemClass(highlighted: boolean) {
  return `flex w-16 flex-col items-center gap-1 rounded-xl px-1 py-1.5 no-underline transition-colors cursor-pointer max-sm:w-full max-sm:flex-row max-sm:gap-3 max-sm:px-2 ${
    highlighted ? 'bg-slate-100 dark:bg-slate-800' : 'hover:bg-slate-100 dark:hover:bg-slate-800'
  }`;
}

// Shown when Scout's session ends while the launchpad is open. Sign-in starts on the click, so
// an attempt never sits waiting on a sign-in page until it has expired.
function SessionEnded({ siteName, onSignIn }: { siteName: string; onSignIn: () => void }) {
  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/30 p-4 backdrop-blur-[1px]"
      role="dialog"
      aria-modal="true"
      aria-labelledby="session-ended-title"
    >
      <div className="w-full max-w-sm rounded-2xl border border-slate-200 bg-white p-6 shadow-xl dark:border-slate-700 dark:bg-slate-900">
        <h2
          id="session-ended-title"
          className="text-lg font-semibold text-slate-900 dark:text-slate-100"
        >
          Your {siteName} session ended
        </h2>
        <p className="mt-2 text-sm text-slate-600 dark:text-slate-400">
          Sign in again to keep working. Open apps reload afterwards.
        </p>
        <button
          type="button"
          autoFocus
          onClick={onSignIn}
          className="mt-5 inline-flex w-full items-center justify-center gap-2 rounded-lg bg-indigo-600 px-4 py-2 text-sm font-semibold text-white transition-colors hover:bg-indigo-700"
        >
          Sign in again
        </button>
      </div>
    </div>
  );
}

// Shown in place of the launchpad, with no app on the page, after a clear failed and ended the
// sign-in. `signedOut` is undefined while the sign-out runs.
function SignInEnded({
  siteName,
  hosts,
  signedOut,
}: {
  siteName: string;
  hosts: string[];
  signedOut?: boolean;
}) {
  const signingOut = signedOut === undefined;
  const status = signedOut ? 'You are signed out.' : 'You may still be signed in.';
  return (
    <div
      role="alert"
      className="flex min-h-screen w-full flex-col items-center justify-center gap-4 bg-slate-50 p-4 text-center dark:bg-slate-950"
    >
      <p className="text-sm text-slate-600 dark:text-slate-400">
        {signingOut ? 'Signing you out…' : status} {siteName} could not clear an earlier sign-in
        from {hosts.join(', ')}. Close every other tab that shows one of these apps, then try again.
      </p>
      <button
        type="button"
        disabled={signingOut}
        onClick={() => window.location.reload()}
        className="rounded-lg bg-indigo-600 px-4 py-2 text-sm font-semibold text-white transition-colors hover:bg-indigo-700 disabled:opacity-50"
      >
        Try again
      </button>
    </div>
  );
}

function AppNotReady({
  siteName,
  app,
  onRetry,
}: {
  siteName: string;
  app: string;
  onRetry: () => void;
}) {
  return (
    <div
      role="alert"
      className="absolute inset-0 flex flex-col items-center justify-center gap-4 bg-slate-50 p-4 text-center dark:bg-slate-950"
    >
      <p className="text-sm text-slate-600 dark:text-slate-400">
        {siteName} couldn&apos;t prepare {app}. Try again.
      </p>
      <button
        type="button"
        onClick={onRetry}
        className="rounded-lg bg-indigo-600 px-4 py-2 text-sm font-semibold text-white transition-colors hover:bg-indigo-700"
      >
        Retry
      </button>
    </div>
  );
}

function RailLabel({
  icon,
  label,
  active,
  tone,
}: {
  icon: React.ReactNode;
  label: string;
  active: boolean;
  tone?: ToneName;
}) {
  const colors = !tone
    ? 'border-transparent text-slate-500 dark:text-slate-400'
    : active
      ? `${TONES[tone].iconBg} ${TONES[tone].icon}`
      : `border-transparent ${TONES[tone].icon}`;
  return (
    <>
      <span
        className={`flex h-9 w-9 items-center justify-center rounded-lg border text-xl ${colors}`}
      >
        {icon}
      </span>
      <span
        className={`line-clamp-3 w-full break-words text-center text-[11px] font-medium leading-tight max-sm:flex-1 max-sm:text-left max-sm:text-sm ${
          active ? 'text-slate-900 dark:text-white' : 'text-slate-500 dark:text-slate-400'
        }`}
      >
        {label}
      </span>
    </>
  );
}

function Spinner() {
  return (
    <div className="animate-spin rounded-full h-6 w-6 border-b-2 border-slate-400 dark:border-slate-500" />
  );
}

// One frame of an app: its chip id and how many times it has been replaced, as in its key.
function frameKey(id: string, load: number): string {
  return `${id}:${load}`;
}

function appOfFrame(key: string): string {
  return key.slice(0, key.lastIndexOf(':'));
}

export default function ShellClient({
  sections,
  origin,
  unframed,
  siteName,
  docsUrl,
  notices,
  clearsAppLogins,
  children,
}: ShellClientProps) {
  const pathname = usePathname();
  const router = useRouter();
  const { data: session, status } = useSession();
  const railRef = useRef<HTMLDivElement>(null);
  const menuRef = useRef<HTMLDivElement>(null);
  const menuTrigger = useRef<HTMLElement | null>(null);
  const signingOut = useRef(false);
  const signOutRef = useRef<() => void>(() => {});
  const lastSession = useRef(session);
  if (session) lastSession.current = session;
  const [ended, setEnded] = useState(false);
  const endedRef = useRef(false);
  const askToSignIn = useCallback(() => {
    endedRef.current = true;
    setEnded(true);
  }, []);
  const [menu, setMenu] = useState<{ id: string; top: number } | null>(null);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const navRef = useRef<HTMLElement>(null);
  const drawerButtonRef = useRef<HTMLButtonElement>(null);
  const [dark, setDark] = useState(false);

  const appId = pathname.startsWith('/app/')
    ? decodeURIComponent(pathname.split('/')[2] ?? '')
    : null;
  const appFor = useCallback(
    (id: string) => shellApp(sections, id, origin, unframed),
    [sections, origin, unframed],
  );
  const active = appId ? appFor(appId) : undefined;
  const headingLink = active ? isHeadingLink(sections, active.id) : false;

  // The rail's chips come from the layout, which client navigation doesn't re-render,
  // so an app added to the catalog since the page loaded needs a refresh to open. The
  // app page sends an id the catalog doesn't have home.
  const refreshedFor = useRef<string | null>(null);
  useEffect(() => {
    if (appId && !active && refreshedFor.current !== appId) {
      refreshedFor.current = appId;
      router.refresh();
    }
  }, [appId, active, router]);

  // The page each framed app last reported, so the address bar can follow it.
  const [locations, setLocations] = useState<Record<string, string>>({});
  const frames = useRef(new Map<string, HTMLIFrameElement>());
  // Where a frame said it is navigating; used if the frame then loads a page that
  // can't report itself.
  const leaving = useRef(new Map<string, { address: string; at: number }>());

  // A deep link (/app/<id>/<path>) opens the app at that page. Read from the
  // browser's URL, which during a rail click may still be the previous app's. An
  // app that was unloaded reopens at the page it last reported.
  const remembered = active && !headingLink ? locations[active.id] : undefined;
  const deep =
    active && typeof window !== 'undefined'
      ? (deepPath(active.id, window.location) ??
        (remembered ? deepPath(active.id, new URL(remembered, window.location.origin)) : null))
      : null;
  const activeSrc = active && deep ? frameUrl(active, deep) : active?.href;

  // The most recently used apps keep their frames, so switching back resumes them;
  // older ones are unloaded to bound memory. Frames are only appended or removed,
  // never moved, since moving an iframe reloads it.
  // `host`: the page in the frame moved to this host, which was not cleared for the user.
  const [opened, setOpened] = useState<
    { chip: RenderChip; src: string; load: number; host?: string }[]
  >(active && activeSrc ? [{ chip: active, src: activeSrc, load: 0 }] : []);
  const [recent, setRecent] = useState<string[]>(active ? [active.id] : []);
  // The frames (frameKey) whose page has loaded or reported itself. Kept per frame, not per app,
  // so a late report or load from a frame that has since been replaced can't uncover its
  // replacement.
  const [loaded, setLoaded] = useState<string[]>([]);
  const markLoaded = useCallback(
    (key: string) => setLoaded((keys) => (keys.includes(key) ? keys : [...keys, key])),
    [],
  );
  // A kept frame sent to another page is replaced, not navigated: navigating it would show its
  // old page until the new one loads and add a step to the tab's history, so Back would return
  // to that old page instead of the app the person came from.
  const reopen = useCallback((id: string, src: string, host?: string) => {
    setOpened((current) =>
      current.map((entry) =>
        entry.chip.id === id ? { ...entry, src, load: entry.load + 1, host } : entry,
      ),
    );
    setLoaded((keys) => keys.filter((key) => appOfFrame(key) !== id));
  }, []);
  // Keys go to the app that's showing as soon as it's ready, not to the page around it, unless
  // the person is typing or choosing in the launchpad itself.
  const activeId = active?.id;
  const activeFrame = opened.find((entry) => entry.chip.id === activeId);
  const activeReady =
    !!activeFrame && loaded.includes(frameKey(activeFrame.chip.id, activeFrame.load));
  useEffect(() => {
    if (!activeId || !activeReady) return;
    const typing = document.activeElement?.closest(
      'input, textarea, select, [contenteditable], [role="dialog"], [role="menu"]',
    );
    if (!typing) frames.current.get(activeId)?.focus();
  }, [activeId, activeReady]);
  if (active && activeSrc && recent[recent.length - 1] !== active.id) {
    const keep = recentApps(recent, active.id, MAX_OPEN_APPS);
    const kept = opened.filter((entry) => keep.includes(entry.chip.id));
    setRecent(keep);
    setOpened(
      kept.some((entry) => entry.chip.id === active.id)
        ? kept
        : [...kept, { chip: active, src: activeSrc, load: 0 }],
    );
    setLoaded((keys) => keys.filter((key) => keep.includes(appOfFrame(key))));
  }

  const skipAuth =
    process.env.NODE_ENV === 'development' && process.env.NEXT_PUBLIC_SKIP_AUTH === 'true';

  // A reload goes through the edge's sign-in when its session is gone. The page that comes back
  // finishes the launchpad's own sign-in too, instead of asking a second time. So does the first
  // check while the tab is seen: whoever opened it is there, and has just come through the edge.
  const afterEdgeSignIn = useRef(false);
  const firstLook = useRef(true);
  const reloadThroughEdge = useCallback(() => {
    try {
      sessionStorage.setItem(EDGE_SIGN_IN_KEY, '1');
    } catch {
      // Storage blocked: the launchpad asks again after the edge's sign-in.
    }
    window.location.reload();
  }, []);

  // The edge's sign-in when its session is gone, else the launchpad's.
  const signInAgain = useCallback(async () => {
    try {
      const response = await fetch('/api/session', { cache: 'no-store', redirect: 'manual' });
      if (edgeSessionGone(response)) {
        reloadThroughEdge();
        return;
      }
    } catch {
      reloadThroughEdge();
      return;
    }
    signIn('keycloak', { callbackUrl: window.location.href });
  }, [reloadThroughEdge]);

  // Scout's sessions can end while an app is open in a frame, where the sign-in
  // pages cannot render, so the top window checks and recovers (sessionRecovery).
  const checkSession = useCallback(async () => {
    if (skipAuth || signingOut.current || endedRef.current) return;
    const seen = document.visibilityState === 'visible';
    const justArrived = afterEdgeSignIn.current || (firstLook.current && seen);
    afterEdgeSignIn.current = false;
    if (seen) firstLook.current = false;
    let response: Response;
    try {
      response = await fetch('/api/session', { cache: 'no-store', redirect: 'manual' });
    } catch {
      return;
    }
    if (endedRef.current || signingOut.current) return;
    const recovery = sessionRecovery(response, justArrived);
    if (recovery === 'none') return;
    if (recovery === 'sign-out') {
      if (claimStep(SIGN_OUT_KEY)) signOutRef.current();
      else askToSignIn();
      return;
    }
    if (recovery === 'ask' || (recovery === 'sign-in' && !claimStep(ARRIVAL_SIGN_IN_KEY))) {
      askToSignIn();
      return;
    }
    if (recovery === 'sign-in') {
      endedRef.current = true;
      signIn('keycloak', { callbackUrl: window.location.href });
      return;
    }
    try {
      const last = Number(sessionStorage.getItem(RECOVERY_KEY) ?? 0);
      if (Date.now() - last < RECOVERY_BACKOFF_MS) return;
      sessionStorage.setItem(RECOVERY_KEY, String(Date.now()));
    } catch {
      // Without storage there is no loop guard; recover anyway.
    }
    reloadThroughEdge();
  }, [skipAuth, askToSignIn, reloadThroughEdge]);

  useEffect(() => {
    try {
      if (sessionStorage.getItem(EDGE_SIGN_IN_KEY) === null) return;
      sessionStorage.removeItem(EDGE_SIGN_IN_KEY);
    } catch {
      return;
    }
    afterEdgeSignIn.current = true;
  }, []);

  // Sign-in has to happen at the top level: identity-provider login pages
  // refuse to render inside a frame. Opening the launchpad signs in at once; a
  // session that ends while the page is open waits for a click (SessionEnded). A page that is
  // seen as it loads checks at once, before an app's frame can find the session stale; one
  // loaded out of sight checks when it is first shown.
  const gate = skipAuth
    ? 'shell'
    : sessionGate(status, Boolean(session), Boolean(lastSession.current));
  useEffect(() => {
    if (signingOut.current) return;
    if (gate === 'sign-in') signIn('keycloak', { callbackUrl: window.location.href });
    else if (
      gate === 'verify' ||
      (gate === 'shell' && (afterEdgeSignIn.current || document.visibilityState === 'visible'))
    )
      checkSession();
  }, [gate, checkSession]);

  // An app opens only on a host that holds no login or storage of an earlier sign-in (ADR 0051).
  const guarded = clearsAppLogins && !skipAuth;
  const [access, setAccess] = useState<ShellAccess>(guarded ? 'pending' : EVERY_APP);
  const closeApps = useCallback(() => {
    setAccess('pending');
    setLoaded([]);
  }, []);
  const settledRef = useRef<(result: OpenResult) => void>(() => {});
  const [queue] = useState(() => flowQueue((result) => settledRef.current(result)));
  useEffect(() => {
    settledRef.current = (result) => {
      if (signingOut.current) return;
      setAccess((current) => accessAfter(current, result));
      if (result === 'session') checkSession();
    };
  }, [checkSession]);
  // The hosts of a failed clear, which ended the sign-in.
  const [uncleared, setUncleared] = useState<{ hosts: string[]; signedOut?: boolean } | null>(null);
  const signInEnded = useCallback((hosts: string[], signedOut?: boolean) => {
    signingOut.current = true;
    setUncleared({ hosts, signedOut });
  }, []);
  const openApps = useCallback(() => clearFlow.openApps(signInEnded), [signInEnded]);
  const followApps = useCallback(() => clearFlow.followApps(signInEnded), [signInEnded]);
  useEffect(() => {
    if (guarded && gate === 'shell') queue.run(openApps);
  }, [guarded, gate, queue, openApps]);
  useEffect(() => {
    if (!guarded) return;
    return onClearing(closeApps, () => {
      closeApps();
      if (!signingOut.current && !endedRef.current) queue.restart(followApps);
    });
  }, [guarded, closeApps, queue, followApps]);

  const openFrames = opened.filter(
    ({ chip, host }) => chipAccess(access, chip.href, host) === 'open',
  );
  const activeAccess = active ? chipAccess(access, active.href, activeFrame?.host) : 'open';
  const notReady = activeAccess === 'blocked' || activeAccess === 'failed';
  const unknownHost =
    active && activeAccess === 'unknown'
      ? (activeFrame?.host ?? new URL(active.href).hostname)
      : undefined;
  useEffect(() => {
    if (unknownHost) queue.run(() => clearFlow.openHost(unknownHost));
  }, [unknownHost, access, queue]);

  // next-auth refetches its session in every tab when another tab signs in. A tab still asking
  // to sign in checks again then, and reloads with its apps once the launchpad's session works.
  useEffect(() => {
    if (!ended || !session) return;
    let current = true;
    fetch('/api/session', { cache: 'no-store', redirect: 'manual' })
      .then((response) => {
        if (current && response.ok) window.location.reload();
      })
      .catch(() => {});
    return () => {
      current = false;
    };
  }, [ended, session]);
  const [noticeSummary, setNoticeSummary] = useNoticeSummary(
    notices && !skipAuth && !ended && Boolean(lastSession.current),
    checkSession,
  );

  useEffect(() => {
    const onVisible = () => {
      if (document.visibilityState === 'visible') checkSession();
    };
    const interval = window.setInterval(onVisible, SESSION_CHECK_MS);
    document.addEventListener('visibilitychange', onVisible);
    return () => {
      window.clearInterval(interval);
      document.removeEventListener('visibilitychange', onVisible);
    };
  }, [checkSession]);

  useEffect(() => {
    const saved = localStorage.getItem('theme');
    const prefersDark =
      saved === 'dark' || (!saved && window.matchMedia('(prefers-color-scheme: dark)').matches);
    setDark(prefersDark);
    document.documentElement.classList.toggle('dark', prefersDark);
  }, []);

  // Opens a Scout page in the frame of the app that owns it, for `scout:open` and
  // for notices; false when the sender may not ask or no app owns the page.
  const openInShell = useCallback(
    (origin: string, target: unknown): boolean => {
      const request = openRequest(sections, new URL(window.location.href), origin, target);
      if (!request) return false;
      const { chip, address, href } = request;
      setLocations((current) => ({ ...current, [chip.id]: address }));
      reopen(chip.id, href, new URL(href).hostname);
      router.push(address);
      return true;
    },
    [sections, router, reopen],
  );

  // Apps report their own address with a `scout:location` message, and where a
  // navigation is headed with `scout:leaving`. Only the app's own frame, from the
  // chip's origin, is believed; content an app nests inside its frame has a
  // different source and is ignored. Any Scout frame, nested ones included, can
  // ask with `scout:open` to open a Scout page here instead of in a new tab,
  // except a sandboxed app's. An app's `scout:location` also uncovers its frame, so the
  // page shows as it renders, not once everything it loads has arrived. A frame that
  // reports from a Scout host that was not cleared for the user closes until it is.
  useEffect(() => {
    const onMessage = (event: MessageEvent) => {
      const type = event.data?.type;
      if (type === 'scout:open') {
        if (!openInShell(event.origin, event.data.href)) return;
        (event.source as Window | null)?.postMessage(
          { type: 'scout:opened', href: event.data.href },
          event.origin,
        );
        return;
      }
      if (type !== 'scout:location' && type !== 'scout:leaving') return;
      for (const [id, frame] of frames.current) {
        if (frame.contentWindow !== event.source) continue;
        const chip = appFor(id);
        const moved = chip && unclearedPage(access, origin, event.origin, event.data.href);
        if (moved) reopen(id, moved.href, moved.host);
        if (!chip || moved || !isChipOrigin(chip, event.origin)) return;
        const address = shellLocation(chip, event.data.href);
        if (!address) return;
        if (type === 'scout:leaving') {
          leaving.current.set(id, { address, at: Date.now() });
        } else {
          leaving.current.delete(id);
          setLocations((current) => ({ ...current, [id]: address }));
          markLoaded(frameKey(id, Number(frame.dataset.load)));
        }
        return;
      }
    };
    window.addEventListener('message', onMessage);
    return () => window.removeEventListener('message', onMessage);
  }, [sections, origin, access, openInShell, appFor, markLoaded, reopen]);

  // Going to a heading link's own address takes its frame back to the link's page, wherever
  // the person had gone in it since. Decided while rendering, so the spinner covers the frame
  // before the page it had left is ever shown.
  const [arrivedAt, setArrivedAt] = useState(pathname);
  const arrived = pathname !== arrivedAt;
  if (arrived) setArrivedAt(pathname);
  const strayed =
    arrived && active && headingLink && pathname === shellPath(active.id) ? active : null;
  if (strayed && locations[strayed.id] && locations[strayed.id] !== shellPath(strayed.id)) {
    setLocations((current) => ({ ...current, [strayed.id]: shellPath(strayed.id) }));
    reopen(strayed.id, strayed.href);
  }

  const activeLocation = active ? locations[active.id] : undefined;
  useEffect(() => {
    if (!activeLocation) return;
    const current = window.location.pathname + window.location.search + window.location.hash;
    if (current !== activeLocation) window.history.replaceState(null, '', activeLocation);
  }, [activeLocation, pathname]);

  const menuOpen = menu !== null;
  useEffect(() => {
    if (!menuOpen) return;
    const close = () => setMenu(null);
    const onPointerDown = (event: PointerEvent) => {
      if (!railRef.current?.contains(event.target as Node)) close();
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== 'Escape') return;
      close();
      menuTrigger.current?.focus();
    };
    const onFocusIn = (event: FocusEvent) => {
      if (!railRef.current?.contains(event.target as Node)) close();
    };
    document.addEventListener('pointerdown', onPointerDown);
    document.addEventListener('keydown', onKeyDown);
    document.addEventListener('focusin', onFocusIn);
    // A click inside an app's frame never reaches this document; it blurs the window.
    window.addEventListener('blur', close);
    return () => {
      document.removeEventListener('pointerdown', onPointerDown);
      document.removeEventListener('keydown', onKeyDown);
      document.removeEventListener('focusin', onFocusIn);
      window.removeEventListener('blur', close);
    };
  }, [menuOpen]);

  // A section menu starts level with its rail button and moves up as far as it must to fit the
  // window; one taller than the window scrolls.
  useLayoutEffect(() => {
    const element = menuRef.current;
    if (!element || !menu || menu.id === ACCOUNT_MENU) return;
    const place = () => {
      element.style.maxHeight = `${window.innerHeight - 2 * MENU_MARGIN}px`;
      const lowest = window.innerHeight - MENU_MARGIN - element.offsetHeight;
      element.style.top = `${Math.max(MENU_MARGIN, Math.min(menu.top, lowest))}px`;
    };
    place();
    window.addEventListener('resize', place);
    return () => window.removeEventListener('resize', place);
  }, [menu]);

  const menuId = menu?.id;
  useLayoutEffect(() => {
    if (menuId) menuRef.current?.querySelector<HTMLElement>('a[href], button')?.focus();
  }, [menuId]);

  // Escape with a section menu open closes only that menu (its own handler does).
  const sectionMenuOpen = useRef(false);
  useEffect(() => {
    sectionMenuOpen.current = menuOpen;
  }, [menuOpen]);

  useEffect(() => {
    if (!drawerOpen) return;
    const button = drawerButtonRef.current;
    [...(navRef.current?.querySelectorAll<HTMLElement>('a, button') ?? [])]
      .find((element) => element.getClientRects().length > 0)
      ?.focus();
    const close = () => {
      setMenu(null);
      setDrawerOpen(false);
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape' && !sectionMenuOpen.current) close();
    };
    document.addEventListener('keydown', onKeyDown);
    window.addEventListener('popstate', close);
    return () => {
      document.removeEventListener('keydown', onKeyDown);
      window.removeEventListener('popstate', close);
      button?.focus();
    };
  }, [drawerOpen]);

  const closeMenus = () => {
    setMenu(null);
    setDrawerOpen(false);
  };

  const toggleMenu = (id: string, event: React.MouseEvent<HTMLElement>) => {
    menuTrigger.current = event.currentTarget;
    const top = event.currentTarget.getBoundingClientRect().top;
    setMenu((current) => (current?.id === id ? null : { id, top }));
  };

  const toggleTheme = () => {
    const next = !dark;
    setDark(next);
    localStorage.setItem('theme', next ? 'dark' : 'light');
    document.documentElement.classList.toggle('dark', next);
  };

  const signOutOfScout = async () => {
    setMenu(null);
    signingOut.current = true;
    window.location.assign((await clearFlow.signOut()) ?? '/');
  };

  useEffect(() => {
    signOutRef.current = signOutOfScout;
  });

  if (uncleared) return <SignInEnded siteName={siteName} {...uncleared} />;

  if (gate === 'wait' || gate === 'sign-in') {
    return (
      <div className="min-h-screen w-full bg-slate-50 dark:bg-slate-950 flex items-center justify-center">
        <Spinner />
      </div>
    );
  }

  const user = lastSession.current?.user;
  const { pinned: primary, rest, admin } = railSections(sections);
  const openSection = [...rest, ...admin].find((section) => section.id === menu?.id);
  const isCurrent = (chip: RenderChip) => isCurrentChip(chip, pathname);

  const railChip = (chip: RenderChip, current = isCurrent(chip)) => {
    return (
      <ChipAnchor
        key={chip.id}
        chip={chip}
        onClick={closeMenus}
        title={chip.description || chip.title}
        aria-current={current ? 'page' : undefined}
        className={railItemClass(current)}
      >
        <RailLabel
          icon={<ChipIcon chip={chip} className="text-xl" />}
          label={chip.title}
          active={current}
          tone={chip.tone}
        />
      </ChipAnchor>
    );
  };

  const menuBlocks = (section: ShellSection) => [...(section.nested ?? []), section];

  // A section of one chip shows as that chip, current while its heading link is open too.
  const sectionChip = (section: ShellSection) =>
    railChip(section.chips[0], currentChip([section], pathname) !== undefined);

  const listedChips = (section: ShellSection) =>
    section.chips.length === 1 ? sectionChip(section) : section.chips.map((chip) => railChip(chip));

  // Under the block's rule on the rail; in the phone drawer, a rule follows the label instead.
  const railHeading = (section: ShellSection) =>
    section.railTitle && (
      <p
        aria-hidden="true"
        className="w-full px-1 pt-2 pb-1 text-center text-[10px] font-semibold leading-tight tracking-[0.06em] text-slate-500 dark:text-slate-400 max-sm:flex max-sm:items-center max-sm:gap-2.5 max-sm:px-2 max-sm:pt-0 max-sm:pb-1 max-sm:text-left max-sm:text-[13px] max-sm:tracking-normal max-sm:text-slate-600 dark:max-sm:text-slate-400 max-sm:after:h-px max-sm:after:flex-1 max-sm:after:bg-slate-300 max-sm:after:content-[''] dark:max-sm:after:bg-slate-700"
      >
        {section.railTitle}
      </p>
    );

  const groupButton = (section: ShellSection) => {
    const current = currentChip(menuBlocks(section), pathname);
    const isOpen = menu?.id === section.id;
    const GroupIcon = ICONS[section.icon] ?? ICONS[DEFAULT_ICON];
    return (
      <button
        key={section.id}
        type="button"
        aria-expanded={isOpen}
        aria-controls={isOpen ? MENU_PANEL : undefined}
        title={section.title}
        onClick={(event) => toggleMenu(section.id, event)}
        className={railItemClass(isOpen || current !== undefined)}
      >
        <RailLabel
          icon={<GroupIcon />}
          label={section.title}
          active={current !== undefined}
          tone={current?.tone}
        />
      </button>
    );
  };

  return (
    <div className="flex h-dvh w-full overflow-hidden bg-slate-50 dark:bg-slate-950 max-sm:flex-col">
      <div ref={railRef} className="flex-shrink-0">
        <div className="flex h-12 items-center gap-1 border-b border-slate-200 bg-white px-1 dark:border-slate-800 dark:bg-slate-900 sm:hidden">
          <button
            ref={drawerButtonRef}
            type="button"
            aria-label="Menu"
            aria-expanded={drawerOpen}
            aria-controls="scout-nav"
            onClick={() => {
              setMenu(null);
              setDrawerOpen((open) => !open);
            }}
            className="flex h-11 w-11 items-center justify-center rounded-lg text-lg text-slate-600 transition-colors hover:bg-slate-100 dark:text-slate-300 dark:hover:bg-slate-800 cursor-pointer"
          >
            {drawerOpen ? <FaTimes /> : <FaBars />}
          </button>
          <Link
            href="/"
            title={`${siteName} home`}
            aria-label={`${siteName} home`}
            aria-current={pathname === '/' ? 'page' : undefined}
            onClick={closeMenus}
            className="flex h-11 min-w-0 items-center gap-2 rounded-lg px-1 no-underline hover:opacity-80 transition-opacity"
          >
            {/* eslint-disable-next-line @next/next/no-img-element */}
            <img src="/scout.svg" alt="" className="h-8 w-8 block dark:hidden" />
            {/* eslint-disable-next-line @next/next/no-img-element */}
            <img src="/scout-dark.svg" alt="" className="h-8 w-8 hidden dark:block" />
            <span className="truncate text-xs text-slate-400 dark:text-slate-500">{siteName}</span>
          </Link>
        </div>
        <nav
          id="scout-nav"
          ref={navRef}
          aria-label={siteName}
          className={`flex h-full w-[72px] flex-col items-center gap-1 overflow-y-auto border-r [scrollbar-width:none] [&::-webkit-scrollbar]:hidden border-slate-200 bg-white py-3 dark:border-slate-800 dark:bg-slate-900 max-sm:fixed max-sm:top-12 max-sm:bottom-0 max-sm:left-0 max-sm:z-30 max-sm:h-auto max-sm:w-72 max-sm:items-stretch max-sm:px-3 max-sm:shadow-xl ${
            drawerOpen ? '' : 'max-sm:hidden'
          }`}
        >
          <Link
            href="/"
            title={`${siteName} home`}
            aria-label={`${siteName} home`}
            aria-current={pathname === '/' ? 'page' : undefined}
            onClick={closeMenus}
            className="mb-2 flex flex-col items-center gap-1 rounded-md no-underline hover:opacity-80 transition-opacity max-sm:hidden"
          >
            {/* eslint-disable-next-line @next/next/no-img-element */}
            <img src="/scout.svg" alt="" className="h-9 w-9 block dark:hidden" />
            {/* eslint-disable-next-line @next/next/no-img-element */}
            <img src="/scout-dark.svg" alt="" className="h-9 w-9 hidden dark:block" />
            <span className="line-clamp-2 w-16 px-1 text-center text-[10px] leading-tight text-slate-400 dark:text-slate-500">
              {siteName}
            </span>
          </Link>

          {primary && (
            <div
              role={primary.railTitle ? 'group' : undefined}
              aria-label={primary.railTitle}
              className={`flex w-full flex-col items-center gap-1 border-t pt-2 max-sm:border-t-0 max-sm:pt-0 ${
                primary.railTitle
                  ? 'border-slate-300 dark:border-slate-700'
                  : 'border-slate-200 dark:border-slate-800'
              }`}
            >
              {railHeading(primary)}
              {listedChips(primary)}
            </div>
          )}

          {[...railBlocks(rest), ...railBlocks(admin)].map((block) =>
            'listed' in block ? (
              <div
                key={block.listed.id}
                role="group"
                aria-label={block.listed.railTitle}
                className="flex w-full flex-col items-center gap-1 border-t border-slate-300 pt-2 dark:border-slate-700 max-sm:border-t-0 max-sm:pt-4"
              >
                {railHeading(block.listed)}
                {listedChips(block.listed)}
              </div>
            ) : (
              <div
                key={block.entries[0].id}
                className="flex w-full flex-col items-center gap-1 border-t border-slate-200 pt-2 dark:border-slate-800"
              >
                {block.entries.map((section) =>
                  section.chips.length === 1 && !section.nested
                    ? sectionChip(section)
                    : groupButton(section),
                )}
              </div>
            ),
          )}

          <div className="mt-auto flex w-full flex-col items-center gap-1 border-t border-slate-200 pt-2 dark:border-slate-800">
            {notices && (
              <button
                type="button"
                aria-haspopup="dialog"
                aria-expanded={menu?.id === NOTICES_MENU}
                aria-label={
                  noticeSummary?.unseen ? `Activity, ${noticeSummary.unseen} new` : 'Activity'
                }
                title="Activity"
                onClick={(event) => toggleMenu(NOTICES_MENU, event)}
                className={railItemClass(menu?.id === NOTICES_MENU)}
              >
                <RailLabel
                  icon={<NoticeBell unseen={noticeSummary?.unseen ?? 0} />}
                  label="Activity"
                  active={menu?.id === NOTICES_MENU}
                />
              </button>
            )}
            <button
              type="button"
              aria-expanded={menu?.id === ACCOUNT_MENU}
              aria-controls={menu?.id === ACCOUNT_MENU ? MENU_PANEL : undefined}
              title={user?.name || user?.username || 'Account'}
              onClick={(event) => toggleMenu(ACCOUNT_MENU, event)}
              className={railItemClass(menu?.id === ACCOUNT_MENU)}
            >
              <RailLabel
                icon={
                  <span className="flex h-8 w-8 items-center justify-center rounded-full bg-slate-200 text-sm font-semibold text-slate-700 dark:bg-slate-700 dark:text-slate-200">
                    {(user?.name || user?.username || 'U').charAt(0).toUpperCase()}
                  </span>
                }
                label={user?.name?.split(' ')[0] || user?.username || 'Account'}
                active={false}
              />
            </button>
          </div>
        </nav>

        {openSection && menu && (
          <div
            ref={menuRef}
            id={MENU_PANEL}
            className={`${MENU} overflow-y-auto overscroll-contain [scrollbar-color:var(--color-slate-300)_transparent] [scrollbar-width:thin] dark:[scrollbar-color:var(--color-slate-600)_transparent]`}
          >
            {menuBlocks(openSection).map((block, index) => (
              <div
                key={block.id}
                role="group"
                aria-label={block.title}
                className={
                  index > 0 ? 'mt-1 border-t border-slate-200 pt-1 dark:border-slate-700' : ''
                }
              >
                <div className="sticky -top-1.5 z-10 flex items-baseline justify-between gap-3 bg-white px-2.5 pb-1 pt-1.5 dark:bg-slate-900">
                  <p className="min-w-0 truncate text-[11px] font-semibold uppercase tracking-wide text-slate-400 dark:text-slate-500">
                    {block.title}
                  </p>
                  {block.footer && (
                    <ChipAnchor
                      chip={block.footer.chip}
                      onClick={closeMenus}
                      aria-current={isCurrent(block.footer.chip) ? 'page' : undefined}
                      className="inline-flex flex-shrink-0 items-center gap-1 text-xs font-medium text-indigo-700 no-underline hover:text-indigo-900 dark:text-indigo-300 dark:hover:text-indigo-200"
                    >
                      {block.footer.text}
                      <HiArrowRight />
                    </ChipAnchor>
                  )}
                </div>
                {block.chips.map((chip) => {
                  const tone = TONES[chip.tone];
                  const current = isCurrent(chip);
                  return (
                    <ChipAnchor
                      key={chip.id}
                      chip={chip}
                      onClick={closeMenus}
                      aria-current={current ? 'page' : undefined}
                      className={`${MENU_ITEM} ${current ? 'bg-slate-100 dark:bg-slate-800' : ''}`}
                    >
                      <span
                        className={`flex h-8 w-8 flex-shrink-0 items-center justify-center rounded-lg border text-base ${tone.iconBg} ${tone.icon}`}
                      >
                        <ChipIcon chip={chip} className="text-base" />
                      </span>
                      <span className="min-w-0 flex-1">
                        <span className="block truncate font-medium">{chip.title}</span>
                        {chip.description && (
                          <span className="line-clamp-2 text-xs text-slate-500 dark:text-slate-400">
                            {chip.description}
                          </span>
                        )}
                      </span>
                      {!chipTarget(chip).internal && (
                        <HiOutlineExternalLink
                          className={MENU_ICON}
                          aria-label="Opens in a new tab"
                        />
                      )}
                    </ChipAnchor>
                  );
                })}
              </div>
            ))}
          </div>
        )}

        {menu?.id === NOTICES_MENU && (
          <NoticesPanel
            summary={noticeSummary}
            onSummary={setNoticeSummary}
            onOpen={(href) => openInShell(window.location.origin, href)}
            onClose={closeMenus}
          />
        )}

        {menu?.id === ACCOUNT_MENU && (
          <div ref={menuRef} id={MENU_PANEL} className={`${MENU} bottom-3`}>
            <div className="mb-1 border-b border-slate-200 px-2.5 pb-2 pt-1 dark:border-slate-700">
              <p className="truncate text-sm font-semibold text-slate-900 dark:text-white">
                {user?.name || user?.username || 'User'}
              </p>
              {user?.username && (
                <p className="truncate text-xs text-slate-500 dark:text-slate-400">
                  {user.username}
                </p>
              )}
              {user?.email && (
                <p className="truncate text-xs text-slate-500 dark:text-slate-400">{user.email}</p>
              )}
            </div>
            <button type="button" onClick={toggleTheme} className={MENU_ITEM}>
              {dark ? <FaSun className={MENU_ICON} /> : <FaMoon className={MENU_ICON} />}
              {dark ? 'Light mode' : 'Dark mode'}
            </button>
            <a
              href={docsUrl}
              target="_blank"
              rel="noopener noreferrer"
              onClick={closeMenus}
              className={MENU_ITEM}
            >
              <FaBook className={MENU_ICON} />
              Documentation
            </a>
            <button type="button" onClick={signOutOfScout} className={MENU_ITEM}>
              <FaSignOutAlt className={MENU_ICON} />
              Sign out
            </button>
          </div>
        )}
      </div>

      {drawerOpen && (
        <div
          aria-hidden="true"
          onClick={closeMenus}
          className="fixed inset-x-0 top-12 bottom-0 z-20 bg-slate-900/30 sm:hidden"
        />
      )}

      <main className="relative flex-1 overflow-hidden">
        {openFrames.map(({ chip, src, load }) => (
          <iframe
            key={frameKey(chip.id, load)}
            ref={(element) => {
              if (element) frames.current.set(chip.id, element);
              else frames.current.delete(chip.id);
            }}
            src={src}
            data-load={load}
            title={chip.title}
            sandbox={chip.sandbox ? FRAME_SANDBOX : undefined}
            allow={chip.crossOriginClipboard ? CROSS_ORIGIN_FRAME_ALLOW : FRAME_ALLOW}
            aria-hidden={chip.id !== active?.id}
            onLoad={() => {
              const next = leaving.current.get(chip.id);
              leaving.current.delete(chip.id);
              if (next && Date.now() - next.at < LEAVING_TTL_MS) {
                setLocations((current) => ({ ...current, [chip.id]: next.address }));
              }
              markLoaded(frameKey(chip.id, load));
              checkSession();
            }}
            className={`absolute inset-0 h-full w-full border-0 bg-white ${
              chip.id === active?.id ? 'visible' : 'invisible'
            }`}
          />
        ))}
        {active && notReady && (
          <AppNotReady
            siteName={siteName}
            app={activeAccess === 'blocked' ? active.title : 'your apps'}
            onRetry={() => {
              setAccess(accessOnRetry);
              queue.restart(openApps);
            }}
          />
        )}
        {active && !notReady && (!activeReady || activeAccess !== 'open') && (
          <div className="absolute inset-0 flex items-center justify-center bg-slate-50 dark:bg-slate-950">
            <Spinner />
          </div>
        )}
        <div className={`h-full overflow-y-auto ${appId ? 'hidden' : ''}`}>{children}</div>
      </main>
      {ended && <SessionEnded siteName={siteName} onSignIn={signInAgain} />}
    </div>
  );
}
