'use client';

import React, {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
} from 'react';
import { FaPlay, FaStop } from 'react-icons/fa';
import { HiChevronDown, HiOutlineCode } from 'react-icons/hi';
import { shellPath } from '@/lib/catalog/shell';
import {
  FOLLOW_MS,
  nextPoll,
  openOrder,
  serverView,
  stopsAt,
  UNKNOWN,
  type CodeServer,
  type Interface,
  type Phase,
  type ServerView,
} from '@/lib/codeServer/status';

// The server controls attach to the catalog chip with this id (ADR 0034).
export const CODE_CHIP = 'code';

const LINKS = {
  vscode: '/hub/user-redirect/vscode/',
  lab: '/hub/user-redirect/lab',
  terminal: '/hub/user-redirect/terminal/',
  start: '/hub/spawn',
};

const OPEN: Record<Interface, { label: string; path: string }> = {
  vscode: { label: 'Open VS Code', path: LINKS.vscode },
  jupyterlab: { label: 'Open JupyterLab', path: LINKS.lab },
  terminal: { label: 'Open Terminal', path: LINKS.terminal },
};

const STALE_MS = 15_000;

export function codeStartAddress(): string {
  return `${shellPath(CODE_CHIP)}${LINKS.start}`;
}
const TICK_MS = 30_000;
const CLOSE_DELAY_MS = 150;
const PANEL_MARGIN = 12;
const REAUTH_REQUIRED = 440;

export interface CodeServerControl {
  server: CodeServer | null;
  view: ServerView | null;
  now: number;
  refresh: (force?: boolean) => void;
  // Polls while the server starts or stops, for a while after something the user did.
  follow: () => void;
  askStop: () => void;
  open: (path: string) => void;
}

const CodeServerContext = createContext<CodeServerControl | null>(null);
export const CodeServerProvider = CodeServerContext.Provider;

export function useCodeServerControl(): CodeServerControl | null {
  return useContext(CodeServerContext);
}

// The user's Code server, from the launchpad's /api/code-server, and the Stop dialog.
export function useCodeServer({
  enabled,
  checkSession,
  openAddress,
  onStopped,
}: {
  enabled: boolean;
  checkSession: () => void;
  openAddress: (address: string) => void;
  onStopped: () => void;
}): [CodeServerControl, React.ReactNode] {
  const [server, setServer] = useState<CodeServer | null>(null);
  const [now, setNow] = useState(0);
  const [stop, setStop] = useState<{ pending: boolean; failed: boolean } | null>(null);
  const last = useRef(0);
  const busy = useRef(false);
  const followUntil = useRef(0);
  const stopTrigger = useRef<HTMLElement | null>(null);
  const check = useRef(checkSession);
  const stopped = useRef(onStopped);
  const lastState = useRef<CodeServer['state'] | null>(null);
  const deadlineChecked = useRef<string | null>(null);
  useEffect(() => {
    check.current = checkSession;
    stopped.current = onStopped;
  }, [checkSession, onStopped]);

  const refresh = useCallback(
    async (force = false) => {
      if (!enabled || busy.current) return;
      if (!force && Date.now() - last.current < STALE_MS) return;
      busy.current = true;
      last.current = Date.now();
      let next = UNKNOWN;
      try {
        const response = await fetch('/api/code-server', { cache: 'no-store' });
        if (response.status === REAUTH_REQUIRED) check.current();
        else if (response.ok) next = (await response.json()) as CodeServer;
      } catch {
        // Unreachable: the status shows as unknown.
      }
      busy.current = false;
      setServer(next);
      setNow(Date.now());
    },
    [enabled],
  );

  useEffect(() => {
    if (!enabled) return;
    const onVisible = () => {
      if (document.visibilityState === 'visible') refresh();
    };
    onVisible();
    document.addEventListener('visibilitychange', onVisible);
    window.addEventListener('focus', onVisible);
    return () => {
      document.removeEventListener('visibilitychange', onVisible);
      window.removeEventListener('focus', onVisible);
    };
  }, [enabled, refresh]);

  useEffect(() => {
    if (!enabled || !server) return;
    const wait = nextPoll(server, Date.now(), followUntil.current);
    if (wait === null) return;
    const timer = window.setTimeout(() => refresh(true), wait);
    return () => window.clearTimeout(timer);
  }, [enabled, server, refresh]);

  const follow = useCallback(() => {
    followUntil.current = Date.now() + FOLLOW_MS;
    refresh(true);
  }, [refresh]);

  useEffect(() => {
    const state = server?.state;
    if (!state || state === 'unknown') return;
    if (state === 'stopped' && lastState.current && lastState.current !== 'stopped') {
      stopped.current();
    }
    lastState.current = state;
  }, [server]);

  // The service stops the server at stopAt, so look once then and follow it to stopped.
  useEffect(() => {
    const stopAt = server?.state === 'running' ? server.stopAt : null;
    if (!stopAt || deadlineChecked.current === stopAt || now < Date.parse(stopAt)) return;
    deadlineChecked.current = stopAt;
    follow();
  }, [server, now, follow]);

  const running = server?.state === 'running';
  useEffect(() => {
    if (!enabled || !running) return;
    const timer = window.setInterval(() => setNow(Date.now()), TICK_MS);
    return () => window.clearInterval(timer);
  }, [enabled, running]);

  const askStop = useCallback(() => {
    stopTrigger.current = document.activeElement as HTMLElement | null;
    setStop({ pending: false, failed: false });
  }, []);

  const closeStop = useCallback(() => {
    setStop(null);
    const trigger = stopTrigger.current;
    if (trigger?.isConnected) trigger.focus();
  }, []);

  const confirmStop = useCallback(async () => {
    setStop({ pending: true, failed: false });
    try {
      const response = await fetch('/api/code-server/stop', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: '{}',
      });
      if (response.status === REAUTH_REQUIRED) {
        setStop(null);
        check.current();
        return;
      }
      if (!response.ok) throw new Error(String(response.status));
      const { state } = (await response.json()) as { state: CodeServer['state'] };
      setServer((current) => ({ ...(current ?? UNKNOWN), state }));
      setNow(Date.now());
      followUntil.current = Date.now() + FOLLOW_MS;
      closeStop();
      refresh(true);
    } catch {
      setStop({ pending: false, failed: true });
    }
  }, [closeStop, refresh]);

  const open = useCallback(
    (path: string) => {
      openAddress(`${shellPath(CODE_CHIP)}${path}`);
      if (path === LINKS.start) follow();
    },
    [openAddress, follow],
  );

  const control: CodeServerControl = {
    server,
    view: server ? serverView(server, now) : null,
    now,
    refresh,
    follow,
    askStop,
    open,
  };
  const dialog = stop && (
    <StopDialog
      pending={stop.pending}
      failed={stop.failed}
      onCancel={closeStop}
      onConfirm={confirmStop}
    />
  );
  return [control, dialog];
}

function StopDialog({
  pending,
  failed,
  onCancel,
  onConfirm,
}: {
  pending: boolean;
  failed: boolean;
  onCancel: () => void;
  onConfirm: () => void;
}) {
  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/30 p-4"
      onClick={(event) => {
        if (event.target === event.currentTarget && !pending) onCancel();
      }}
      onKeyDown={(event) => {
        if (event.key === 'Escape' && !pending) {
          event.stopPropagation();
          onCancel();
        }
      }}
    >
      <div
        role="alertdialog"
        aria-modal="true"
        aria-labelledby="stop-code-title"
        aria-describedby="stop-code-body"
        className="w-full max-w-sm rounded-2xl border border-slate-200 bg-white p-6 shadow-xl dark:border-slate-700 dark:bg-slate-900"
      >
        <h2
          id="stop-code-title"
          className="text-lg font-semibold text-slate-900 dark:text-slate-100"
        >
          Stop your Code server?
        </h2>
        <p id="stop-code-body" className="mt-2 text-sm text-slate-600 dark:text-slate-400">
          Unsaved work will be lost.
        </p>
        {failed && (
          <p role="alert" className="mt-2 text-sm text-red-700 dark:text-red-400">
            The server didn’t stop. Try again.
          </p>
        )}
        <div className="mt-5 flex justify-end gap-2">
          <button
            type="button"
            autoFocus
            onClick={onCancel}
            disabled={pending}
            className="h-10 rounded-lg border border-slate-200 bg-white px-4 text-sm font-medium text-slate-900 transition-colors hover:bg-slate-50 disabled:opacity-60 dark:border-slate-700 dark:bg-slate-900 dark:text-slate-100 dark:hover:bg-slate-800 cursor-pointer"
          >
            Cancel
          </button>
          <button
            type="button"
            onClick={onConfirm}
            disabled={pending}
            className="h-10 rounded-lg bg-red-600 px-4 text-sm font-semibold text-white transition-colors hover:bg-red-700 disabled:opacity-60 cursor-pointer"
          >
            {pending ? 'Stopping…' : 'Stop server'}
          </button>
        </div>
      </div>
    </div>
  );
}

// A link to a page of the user's server, opened in the Code frame. Modified clicks keep the
// browser's own handling of the launchpad address.
function codeLink(control: CodeServerControl, path: string, after?: () => void) {
  return {
    href: `${shellPath(CODE_CHIP)}${path}`,
    onClick: (event: React.MouseEvent) => {
      if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) {
        return;
      }
      event.preventDefault();
      after?.();
      control.open(path);
    },
  };
}

const DOT: Record<Phase, string> = {
  running: 'bg-emerald-500 dark:bg-emerald-400',
  soon: 'bg-amber-500 dark:bg-amber-400',
  starting: 'bg-indigo-300 dark:bg-indigo-400',
  stopping: 'bg-indigo-300 dark:bg-indigo-400',
  stopped: 'border-[1.5px] border-slate-400 dark:border-slate-500',
  unknown: 'border-[1.5px] border-slate-300 dark:border-slate-600',
};

const BADGE: Record<Phase, string> = {
  running: 'bg-emerald-50 text-emerald-700 dark:bg-emerald-950/50 dark:text-emerald-300',
  soon: 'bg-amber-50 text-amber-700 dark:bg-amber-950/50 dark:text-amber-300',
  starting: 'bg-indigo-50 text-indigo-800 dark:bg-indigo-950/50 dark:text-indigo-300',
  stopping: 'bg-slate-100 text-slate-600 dark:bg-slate-800 dark:text-slate-300',
  stopped: 'bg-slate-100 text-slate-600 dark:bg-slate-800 dark:text-slate-300',
  unknown: 'bg-slate-100 text-slate-600 dark:bg-slate-800 dark:text-slate-300',
};

const BAR: Record<Phase, string> = { ...DOT, stopped: '', unknown: '' };

const PRIMARY =
  'inline-flex h-9 items-center justify-center gap-1.5 whitespace-nowrap rounded-lg bg-indigo-600 px-3 text-[13px] font-semibold text-white no-underline transition-colors hover:bg-indigo-700 dark:bg-indigo-500 dark:hover:bg-indigo-600';
const STOP =
  'inline-flex h-9 flex-none items-center justify-center gap-1.5 whitespace-nowrap rounded-lg border border-slate-200 bg-white text-[13px] font-semibold text-red-700 transition-colors hover:bg-red-50 dark:border-slate-700 dark:bg-slate-900 dark:text-red-400 dark:hover:bg-red-950/40 cursor-pointer';

// The dot on the rail's Code icon: no dot while stopped or unknown.
export function RailDot({ phase, highlighted }: { phase: Phase; highlighted: boolean }) {
  if (phase === 'stopped' || phase === 'unknown') return null;
  return (
    <span
      aria-hidden="true"
      className={`absolute right-0.5 top-0.5 h-2.5 w-2.5 rounded-full ring-2 ${DOT[phase]} ${
        highlighted ? 'ring-slate-100 dark:ring-slate-800' : 'ring-white dark:ring-slate-900'
      }`}
    />
  );
}

function OpenSplitButton({ control, fill }: { control: CodeServerControl; fill: boolean }) {
  const [menu, setMenu] = useState(false);
  const wrapper = useRef<HTMLDivElement>(null);
  const toggle = useRef<HTMLButtonElement>(null);
  const items = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!menu) return;
    items.current?.querySelector<HTMLElement>('a')?.focus();
    const onPointerDown = (event: PointerEvent) => {
      if (!wrapper.current?.contains(event.target as Node)) setMenu(false);
    };
    document.addEventListener('pointerdown', onPointerDown);
    return () => document.removeEventListener('pointerdown', onPointerDown);
  }, [menu]);

  const onMenuKey = (event: React.KeyboardEvent) => {
    const links = [...(items.current?.querySelectorAll<HTMLElement>('a') ?? [])];
    const at = links.indexOf(document.activeElement as HTMLElement);
    if (event.key === 'Escape') {
      event.stopPropagation();
      setMenu(false);
      toggle.current?.focus();
    } else if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault();
      const step = event.key === 'ArrowDown' ? 1 : -1;
      links[(at + step + links.length) % links.length]?.focus();
    }
  };

  const close = () => setMenu(false);
  const [main, ...others] = openOrder(control.server?.interface ?? null);
  return (
    <div
      ref={wrapper}
      className={`relative flex ${fill ? 'min-w-0 flex-1' : ''}`}
      onBlur={(event) => {
        if (!wrapper.current?.contains(event.relatedTarget as Node)) setMenu(false);
      }}
    >
      <div className="flex min-w-0 flex-1 overflow-hidden rounded-lg bg-indigo-600 dark:bg-indigo-500">
        <a
          {...codeLink(control, OPEN[main].path)}
          className={`${PRIMARY} min-w-0 flex-1 rounded-none ${fill ? 'px-2.5' : ''}`}
        >
          <HiOutlineCode className="flex-none text-[15px]" aria-hidden="true" />
          {OPEN[main].label}
        </a>
        <button
          ref={toggle}
          type="button"
          aria-label="Other ways to open"
          aria-haspopup="menu"
          aria-expanded={menu}
          onClick={() => setMenu((open) => !open)}
          className="flex h-9 w-8 flex-none items-center justify-center border-l border-white/35 text-white transition-colors hover:bg-indigo-700 dark:hover:bg-indigo-600 cursor-pointer"
        >
          <HiChevronDown className="text-sm" />
        </button>
      </div>
      {menu && (
        <div
          ref={items}
          role="menu"
          aria-label="Other ways to open"
          onKeyDown={onMenuKey}
          className="absolute left-0 top-full z-40 mt-1.5 flex w-48 flex-col rounded-[10px] border border-slate-200 bg-white p-1 shadow-lg dark:border-slate-700 dark:bg-slate-900"
        >
          {others
            .map((id) => [OPEN[id].label, OPEN[id].path])
            .map(([label, path]) => (
              <a
                key={path}
                role="menuitem"
                {...codeLink(control, path, close)}
                className="flex h-10 items-center rounded-md px-2.5 text-[13px] text-slate-900 no-underline hover:bg-slate-100 focus:bg-slate-100 focus:outline-none dark:text-slate-100 dark:hover:bg-slate-800 dark:focus:bg-slate-800"
              >
                {label}
              </a>
            ))}
        </div>
      )}
    </div>
  );
}

function StartLink({ control }: { control: CodeServerControl }) {
  return (
    <a {...codeLink(control, LINKS.start)} className={PRIMARY}>
      <FaPlay className="text-[9px]" aria-hidden="true" />
      Start
    </a>
  );
}

function ProgressLink({ control }: { control: CodeServerControl }) {
  return (
    <a
      {...codeLink(control, LINKS.start)}
      className="p-2 text-[13px] font-medium text-indigo-700 no-underline hover:text-indigo-900 dark:text-indigo-300 dark:hover:text-indigo-200"
    >
      See progress
    </a>
  );
}

const ZONE_LABELS: Record<string, string> = { research: 'Research', clinical: 'Clinical' };

function ServerDetails({ server }: { server: CodeServer }) {
  const rows: [string, string][] = [];
  if (server.profile) rows.push(['Profile', server.profile]);
  if (server.size) rows.push(['Size', server.size]);
  if (server.zone) {
    const projects = server.researchProjects;
    const zone = ZONE_LABELS[server.zone] ?? server.zone;
    rows.push([
      'Data',
      projects ? `${zone} · ${projects} ${projects === 1 ? 'project' : 'projects'}` : zone,
    ]);
  }
  if (rows.length === 0) return null;
  return (
    <dl className="grid grid-cols-[5rem_1fr] gap-y-2 border-t border-slate-100 p-2.5 text-[13px] dark:border-slate-800">
      {rows.map(([term, value]) => (
        <React.Fragment key={term}>
          <dt className="text-slate-500 dark:text-slate-400">{term}</dt>
          <dd className="min-w-0 break-words text-slate-900 dark:text-slate-100">{value}</dd>
        </React.Fragment>
      ))}
    </dl>
  );
}

function PanelBody({ control, description }: { control: CodeServerControl; description?: string }) {
  const { server, view, now } = control;
  if (!server || !view) {
    return (
      <p className="px-2.5 pb-2.5 pt-1 text-[13px] text-slate-500 dark:text-slate-400">Checking…</p>
    );
  }
  if (view.phase === 'stopped') {
    return (
      <div className="flex flex-col gap-3 px-2.5 pb-2 pt-1">
        {description && (
          <p className="text-[13px] text-slate-600 dark:text-slate-300">{description}</p>
        )}
        <div className="flex justify-end">
          <StartLink control={control} />
        </div>
      </div>
    );
  }
  if (view.phase === 'starting') {
    return (
      <div className="flex px-0.5 pb-0.5">
        <ProgressLink control={control} />
      </div>
    );
  }
  if (view.phase === 'unknown') {
    return (
      <p className="px-2.5 pb-2.5 pt-1 text-[13px] text-slate-500 dark:text-slate-400">
        Status isn’t available right now.
      </p>
    );
  }
  if (view.phase !== 'running' && view.phase !== 'soon') return null;
  const soon = view.phase === 'soon';
  const stops = stopsAt(server.stopAt, now);
  return (
    <>
      {view.left && (
        <div className="flex flex-col gap-2 px-2.5 pb-3 pt-1.5">
          <span
            className={`text-[22px] font-bold tracking-tight ${
              soon ? 'text-amber-700 dark:text-amber-300' : 'text-slate-900 dark:text-slate-100'
            }`}
          >
            {view.left} left
          </span>
          {view.remaining !== null && (
            <div
              role="img"
              aria-label={`${view.left} left${server.stopAfter ? ` of ${server.stopAfter}` : ''}`}
              className="h-1.5 overflow-hidden rounded-full bg-slate-200 dark:bg-slate-700"
            >
              <div
                className={`h-1.5 rounded-full ${BAR[view.phase]}`}
                style={{ width: `${Math.max(2, Math.round(view.remaining * 100))}%` }}
              />
            </div>
          )}
          {stops && (
            <span
              className={`text-xs ${
                soon ? 'text-amber-800 dark:text-amber-300' : 'text-slate-500 dark:text-slate-400'
              }`}
            >
              {stops}
            </span>
          )}
        </div>
      )}
      <ServerDetails server={server} />
      <div className="flex items-center gap-2 border-t border-slate-100 px-2.5 pb-1.5 pt-3 dark:border-slate-800">
        <OpenSplitButton control={control} fill />
        <button type="button" onClick={control.askStop} className={`${STOP} px-3`}>
          <FaStop className="text-[10px]" aria-hidden="true" />
          Stop server
        </button>
      </div>
    </>
  );
}

// The panel beside the rail's Code item: opens on hover and on keyboard focus, closes on
// Escape or when the pointer or focus leaves. Not on phones, where the drawer shows the status.
export function CodeRailItem({
  control,
  description,
  children,
}: {
  control: CodeServerControl;
  description?: string;
  children: React.ReactNode;
}) {
  const [open, setOpen] = useState(false);
  const wrapper = useRef<HTMLDivElement>(null);
  const panel = useRef<HTMLDivElement>(null);
  const closeTimer = useRef<number | undefined>(undefined);
  const quietFocus = useRef(false);
  const { refresh } = control;

  const show = useCallback(() => {
    window.clearTimeout(closeTimer.current);
    if (window.matchMedia('(max-width: 639px)').matches) return;
    setOpen(true);
    refresh();
  }, [refresh]);

  const hideSoon = () => {
    window.clearTimeout(closeTimer.current);
    closeTimer.current = window.setTimeout(() => setOpen(false), CLOSE_DELAY_MS);
  };

  useEffect(() => () => window.clearTimeout(closeTimer.current), []);

  useLayoutEffect(() => {
    const element = panel.current;
    const item = wrapper.current?.querySelector('a');
    if (!open || !element || !item) return;
    const place = () => {
      const lowest = window.innerHeight - PANEL_MARGIN - element.offsetHeight;
      const top = item.getBoundingClientRect().top - PANEL_MARGIN;
      element.style.top = `${Math.max(PANEL_MARGIN, Math.min(top, lowest))}px`;
    };
    place();
    window.addEventListener('resize', place);
    return () => window.removeEventListener('resize', place);
  }, [open, control.view?.phase]);

  const soon = control.view?.phase === 'soon';
  return (
    <div
      ref={wrapper}
      className="w-16 max-sm:w-full"
      onMouseEnter={show}
      onMouseLeave={hideSoon}
      onClick={(event) => {
        if ((event.target as Element).closest('a') === wrapper.current?.querySelector('a')) {
          setOpen(false);
        }
      }}
      onFocus={(event) => {
        if (quietFocus.current) {
          quietFocus.current = false;
          return;
        }
        const target = event.target as Element;
        if (target === wrapper.current?.querySelector('a') && target.matches(':focus-visible')) {
          show();
        }
      }}
      onBlur={(event) => {
        if (!wrapper.current?.contains(event.relatedTarget as Node)) setOpen(false);
      }}
      onKeyDown={(event) => {
        if (event.key !== 'Escape' || !open) return;
        event.stopPropagation();
        setOpen(false);
        quietFocus.current = true;
        wrapper.current?.querySelector('a')?.focus();
      }}
    >
      {children}
      {open && (
        <div
          ref={panel}
          role="dialog"
          aria-label="Code server"
          className={`fixed left-[76px] z-30 flex w-80 flex-col rounded-xl border bg-white p-1.5 text-left shadow-lg dark:bg-slate-900 ${
            soon
              ? 'border-amber-200 dark:border-amber-900/60'
              : 'border-slate-200 dark:border-slate-700'
          }`}
        >
          <div className="flex items-center gap-2 px-2.5 pb-1 pt-2">
            <span className="mr-auto text-[11px] font-semibold uppercase tracking-wide text-slate-500 dark:text-slate-400">
              Code server
            </span>
            {control.view && (
              <span
                className={`inline-flex items-center gap-1.5 rounded-full px-2 py-0.5 text-xs font-medium ${BADGE[control.view.phase]}`}
              >
                {changing(control.view.phase) ? (
                  <ChangingSpinner small />
                ) : (
                  <span aria-hidden="true" className="h-1.5 w-1.5 rounded-full bg-current" />
                )}
                {control.view.badge}
              </span>
            )}
          </div>
          <PanelBody control={control} description={description} />
        </div>
      )}
    </div>
  );
}

// Under the rail's Code label on phones: the status line.
export function RailDetail({ view }: { view: ServerView | null }) {
  if (!view) return null;
  return (
    <span
      className={`hidden text-xs max-sm:block ${
        view.phase === 'soon'
          ? 'text-amber-700 dark:text-amber-300'
          : 'text-slate-500 dark:text-slate-400'
      }`}
    >
      {view.status}
    </span>
  );
}

// The Code card's footer on the home page.
function changing(phase: Phase): boolean {
  return phase === 'starting' || phase === 'stopping';
}

function ChangingSpinner({ small = false }: { small?: boolean }) {
  return (
    <span
      aria-hidden="true"
      className={`${small ? 'h-2.5 w-2.5 border-[1.5px]' : 'h-3.5 w-3.5 border-2'} animate-spin rounded-full border-slate-200 border-t-indigo-600 dark:border-slate-700 dark:border-t-indigo-400`}
    />
  );
}

export function CodeCardFooter({ control }: { control: CodeServerControl }) {
  const { view } = control;
  const phase = view?.phase;
  return (
    <div
      className={`flex min-h-14 flex-wrap items-center justify-between gap-x-3 gap-y-2 rounded-b-[13px] border-t py-2.5 pl-5 pr-3.5 ${
        phase === 'soon'
          ? 'border-amber-100 bg-amber-50 dark:border-amber-900/40 dark:bg-amber-950/30'
          : 'border-slate-100 bg-slate-50 dark:border-slate-800 dark:bg-slate-900/60'
      }`}
    >
      {view && (
        <span className="flex items-center gap-2 text-[13px]">
          {phase && changing(phase) ? (
            <ChangingSpinner />
          ) : (
            <span aria-hidden="true" className={`h-2 w-2 rounded-full ${DOT[view.phase]}`} />
          )}
          <span
            className={`font-semibold ${
              phase === 'soon'
                ? 'text-amber-700 dark:text-amber-300'
                : 'text-slate-700 dark:text-slate-300'
            }`}
          >
            {view.status}
          </span>
        </span>
      )}
      {(phase === 'running' || phase === 'soon') && (
        <span className="flex items-center gap-2">
          <OpenSplitButton control={control} fill={false} />
          <button
            type="button"
            onClick={control.askStop}
            aria-label="Stop server"
            title="Stop server"
            className={`${STOP} w-9`}
          >
            <FaStop className="text-[10px]" aria-hidden="true" />
          </button>
        </span>
      )}
      {phase === 'stopped' && <StartLink control={control} />}
      {phase === 'starting' && <ProgressLink control={control} />}
    </div>
  );
}
