import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { CSSProperties, ReactNode } from 'react';
import type { Ctx } from './ctx';
import { fmt } from './format';
import { endedSession, errorText } from './http';
import { xnatProject } from './inactive';
import type {
  DownloadMode,
  DownloadPlan,
  DownloadProgress,
  DownloadRecord,
  DownloadStatus,
  Session,
  Tone,
} from './types';
import { Failed, Icon, Loading, Notice, Pill, Tile, useLoad, useSessions } from './ui';

/* The download tab: large downloads run here, at the top level of their own tab, because browsers
 refuse a folder picker to a frame whose origin differs from the page around it, and the launchpad
 unloads frames it no longer keeps. Folder mode writes each file straight to a folder the user
 picks: real progress, retries per file, and a second run in the same folder skips what is
 already there. Browsers without folder access get zip parts of about 2 GB each, one XNAT catalog
 per part. */

type DirectoryPicker = (options?: {
  id?: string;
  mode?: 'read' | 'readwrite';
}) => Promise<FileSystemDirectoryHandle>;
const directoryPicker = () =>
  (window as Window & { showDirectoryPicker?: DirectoryPicker }).showDirectoryPicker;
type Grantable = FileSystemDirectoryHandle & {
  queryPermission?(o: { mode: 'readwrite' }): Promise<PermissionState>;
  requestPermission?(o: { mode: 'readwrite' }): Promise<PermissionState>;
};

// The folder each download saves into, kept in this origin's IndexedDB so a later tab for the same
// download can ask to write there again instead of asking for a folder.
function folderStore<T>(mode: IDBTransactionMode, fn: (s: IDBObjectStore) => IDBRequest<T>) {
  return new Promise<T>((resolve, reject) => {
    const open = indexedDB.open('data-explorer-folders', 1);
    open.onupgradeneeded = () => open.result.createObjectStore('folders');
    open.onerror = () => reject(open.error);
    open.onsuccess = () => {
      const db = open.result;
      const tx = db.transaction('folders', mode);
      const req = fn(tx.objectStore('folders'));
      tx.oncomplete = () => {
        db.close();
        resolve(req.result);
      };
      tx.onerror = tx.onabort = () => {
        db.close();
        reject(tx.error);
      };
    };
  });
}
const savedFolder = (id: string) =>
  folderStore<Grantable | undefined>('readonly', (s) => s.get(id)).catch(() => undefined);
const saveFolder = (id: string, dir: FileSystemDirectoryHandle) =>
  folderStore('readwrite', (s) => s.put(dir, id)).catch(() => undefined);

const PART_BYTES = 2e9;
const WORKERS = 6;
const RETRIES = [1000, 3000, 8000];
export const canPickFolder = () => typeof directoryPicker() === 'function';
export const ZIP_LIMIT = PART_BYTES;

const safe = (s: string | null | undefined) => {
  const v = String(s || '')
    .replace(/[<>:"/\\|?*\x00-\x1f]/g, '_')
    .replace(/[. ]+$/, '');
  return !v || v === '.' || v === '..' ? '_' : v;
};
// A download made again gets its attempt number, so it writes a folder of its own.
export const jobName = (job: DownloadRecord, sessions: Session[], attempt = 1) =>
  (job.sessions.length === 1 && sessions.length === 1
    ? safe(sessions[0].label)
    : `data-explorer-${job.sessions.length}-sessions-${String(job.created).slice(0, 10)}`) +
  (attempt > 1 ? `-${attempt}` : '');
async function pool<T>(
  items: T[],
  n: number,
  fn: (item: T, k: number) => Promise<void>,
  onEach?: () => void,
) {
  let next = 0;
  await Promise.all(
    Array.from({ length: Math.min(n, items.length) }, async () => {
      while (next < items.length) {
        const k = next++;
        await fn(items[k], k);
        if (onEach) onEach();
      }
    }),
  );
}

interface Entry {
  sid: string;
  url: string | null;
  path: string[];
  size: number;
}

interface Plan {
  entries: Entry[];
  perSession: Map<string, number>;
}

// Each session's folder, laid out the way XNAT lays out its zips. Sessions whose folders would have
// the same name on disk each get their ID added, so none writes over or skips another's files.
function sessionFolders(sessions: Session[], layout: string) {
  const folder = (s: Session) =>
    [...(layout === 'project' ? [xnatProject(s), s.subjectLabel] : []), s.label].map(safe);
  const key = (parts: string[]) => parts.join('/').toLowerCase();
  const seen = new Map<string, number>();
  for (const s of sessions) {
    const k = key(folder(s));
    seen.set(k, (seen.get(k) || 0) + 1);
  }
  return new Map(
    sessions.map((s) => {
      const parts = folder(s);
      if (seen.get(key(parts))! > 1) parts.push(safe(`${parts.pop()}-${s.id}`));
      return [s.id, [...parts, 'scans']];
    }),
  );
}

// Every file the plan covers, from each session's file listing: scan resources whose scan type
// and resource label were chosen.
export async function listFiles(
  ctx: Ctx,
  job: DownloadRecord,
  sessions: Session[],
  onProgress: (n: number) => void,
) {
  const types = new Set(job.scanTypes);
  const formats = new Set(job.formats);
  const entries: Entry[] = [];
  const perSession = new Map<string, number>();
  const heads = sessionFolders(sessions, job.layout);
  let listed = 0;
  await pool(
    sessions,
    WORKERS,
    async (s) => {
      const [scans, groups] = await Promise.all([ctx.api.scans(s.id), ctx.api.files(s.id)]);
      const scanOf = new Map(scans.map((x) => [x.id, x]));
      let bytes = 0;
      for (const g of groups) {
        const scan = g.kind === 'scan' && scanOf.get(g.owner);
        const type = scan && (scan.type || scan.desc);
        if (!scan || !type || !types.has(type) || !formats.has(g.label)) continue;
        const head = heads.get(s.id)!;
        const folder = job.simplified
          ? [safe(`${scan.id}-${type}`), safe(g.label)]
          : [safe(scan.id), 'resources', safe(g.label), 'files'];
        for (const f of g.files) {
          entries.push({
            sid: s.id,
            url: ctx.api.downloadUrl(f.path),
            path: [...head, ...folder, ...f.name.split('/').map(safe)],
            size: f.size,
          });
          bytes += f.size;
        }
      }
      perSession.set(s.id, bytes);
    },
    () => onProgress(++listed),
  );
  return { entries, perSession };
}

function useWakeLock(on: boolean) {
  useEffect(() => {
    if (!on || !navigator.wakeLock) return undefined;
    let lock: WakeLockSentinel | null = null;
    let gone = false;
    const take = () =>
      navigator.wakeLock.request('screen').then(
        (l) => {
          if (gone) l.release();
          else lock = l;
        },
        () => {},
      );
    const back = () => {
      if (document.visibilityState === 'visible') take();
    };
    take();
    document.addEventListener('visibilitychange', back);
    return () => {
      gone = true;
      document.removeEventListener('visibilitychange', back);
      if (lock) lock.release();
    };
  }, [on]);
}
function useLeaveGuard(on: boolean) {
  useEffect(() => {
    if (!on) return undefined;
    const f = (ev: BeforeUnloadEvent) => {
      ev.preventDefault();
      ev.returnValue = '';
    };
    window.addEventListener('beforeunload', f);
    return () => window.removeEventListener('beforeunload', f);
  }, [on]);
}

/* ---------- progress, shared across this browser's Data Explorer pages ---------- */
// A download tab tells every other Data Explorer page in this browser how it is going, so the page that
// opened it and the Downloads button can show progress; it also saves where it got to on the
// server, for the list of downloads. While its page is open it holds a Web Lock, which says it is
// alive even when the browser runs a hidden tab's timers only once a minute. A finished or
// cancelled download's last report is kept: nothing comes after it.
export interface Progress extends Omit<DownloadProgress, 'status'> {
  status: DownloadStatus;
  speed?: number;
  left?: number | null;
  parts?: boolean;
}
export interface FeedMessage extends Progress {
  id: string;
  heard: number;
}
export interface Feed {
  messages: Map<string, FeedMessage>;
  held: Set<string>;
}
type Report = (m: Progress, save?: boolean) => void;

const FEED = 'data-explorer-downloads';
const LOCK = 'data-explorer-download:';
const FINAL = new Set<DownloadStatus>(['done', 'cancelled']);
const openFeed = () => {
  try {
    return new BroadcastChannel(FEED);
  } catch {
    return null;
  }
};
// The downloads whose page is open in this tab.
const here = new Set<string>();

const heldNow = async () => {
  if (!navigator.locks) return new Set<string>();
  const { held = [] } = await navigator.locks.query();
  return new Set(
    held
      .map((l) => l.name || '')
      .filter((n) => n.startsWith(LOCK))
      .map((n) => n.slice(LOCK.length)),
  );
};
const same = (a: Set<string>, b: Set<string>) => a.size === b.size && [...a].every((x) => b.has(x));

const RECENT = 6000;
// With Web Locks, a report outlives its page's lock only until the next look at the locks.
const current = (m: FeedMessage, asked: number) =>
  navigator.locks ? m.heard >= asked : asked - m.heard < RECENT;

export function useDownloadFeed(): Feed {
  const [messages, setMessages] = useState<Map<string, FeedMessage>>(() => new Map());
  const [held, setHeld] = useState<Set<string>>(() => new Set());
  const check = useCallback(() => {
    const asked = Date.now();
    heldNow().then(
      (h) => {
        setHeld((prev) => (same(prev, h) ? prev : h));
        setMessages((f) => {
          const n = new Map(
            [...f].filter(([id, m]) => FINAL.has(m.status) || h.has(id) || current(m, asked)),
          );
          return n.size === f.size ? f : n;
        });
      },
      () => {},
    );
  }, []);
  useEffect(() => {
    const ch = openFeed();
    if (ch)
      ch.onmessage = (ev: MessageEvent<Omit<FeedMessage, 'heard'> | null>) => {
        const m = ev.data;
        if (m && m.id) setMessages((f) => new Map(f).set(m.id, { ...m, heard: Date.now() }));
      };
    check();
    return () => {
      if (ch) ch.close();
    };
  }, [check]);
  const watching = going({ messages, held }).length > 0;
  useEffect(() => {
    if (!watching) return undefined;
    const t = setInterval(check, 2000);
    return () => clearInterval(t);
  }, [watching, check]);
  return useMemo(() => ({ messages, held }), [messages, held]);
}
// The downloads whose page holds its lock, or has reported and not ended.
const going = (feed: Feed) =>
  [
    ...new Set([
      ...feed.held,
      ...[...feed.messages.values()].filter((m) => !FINAL.has(m.status)).map((m) => m.id),
    ]),
  ].sort();
export const isLive = (feed: Feed, id: string, now = Date.now()) => {
  const m = feed.messages.get(id);
  return feed.held.has(id) || (!!m && now - m.heard < RECENT);
};

// Held while a download's page may still write files. A second tab for the same download waits
// for it, and takes over when the first one closes, so two tabs never write the same files.
function useDownloadLock(id: string, on: boolean) {
  const [mine, setMine] = useState<boolean | null>(() => (navigator.locks ? null : true));
  useEffect(() => {
    const locks = navigator.locks;
    if (!on || !locks) return undefined;
    let gone = false;
    let release = () => {};
    const stop = new AbortController();
    const hold = () => {
      if (gone) return Promise.resolve();
      setMine(true);
      return new Promise<void>((r) => (release = r));
    };
    locks
      .request(LOCK + id, { ifAvailable: true }, (lock) => {
        if (lock) return hold();
        if (!gone) setMine(false);
        locks.request(LOCK + id, { signal: stop.signal }, hold).catch(() => {});
        return undefined;
      })
      .catch(() => {});
    return () => {
      gone = true;
      stop.abort();
      release();
    };
  }, [id, on]);
  return mine;
}
function useReporter(ctx: Ctx, id: string): Report {
  const ch = useRef<BroadcastChannel | null>(null);
  useEffect(() => {
    ch.current = openFeed();
    return () => {
      if (ch.current) ch.current.close();
    };
  }, []);
  const { api } = ctx;
  return useCallback(
    (m, save) => {
      if (ch.current) ch.current.postMessage({ id, ...m });
      if (save && api.updateDownload)
        api
          .updateDownload(id, {
            status: m.status,
            filesTotal: m.filesTotal,
            filesDone: m.filesDone,
            bytesTotal: m.bytesTotal,
            bytesDone: m.bytesDone,
            failed: m.failed,
          })
          .catch(() => {});
    },
    [api, id],
  );
}
const leftText = (sec: number | null | undefined) =>
  sec == null
    ? ''
    : sec < 90
      ? 'under 2 minutes left'
      : sec < 5400
        ? `about ${Math.round(sec / 60)} minutes left`
        : `about ${(sec / 3600).toFixed(1)} hours left`;
// Opens a download where it runs: a new tab or this one, or this page with sample data.
export const openDownloadTab = (ctx: Ctx, id: string, how: 'tab' | 'here' = 'tab') => {
  const go = { view: 'download', download: id } as const;
  if (ctx.api.mode === 'sample') ctx.nav(go);
  else if (how === 'here') location.assign(ctx.href(go));
  else window.open(ctx.href(go), '_blank', 'noopener');
};

/** Follows a link as the user's click would: a file to save, a new tab or the top window. */
export function clickLink(
  href: string,
  attrs: Partial<Pick<HTMLAnchorElement, 'download' | 'target' | 'rel'>> = {},
) {
  const a = Object.assign(document.createElement('a'), { href }, attrs);
  document.body.appendChild(a);
  a.click();
  a.remove();
}

/** A download record's plan, without its ID, mode and progress. */
export const planOf = (d: DownloadPlan): DownloadPlan => ({
  sessions: d.sessions,
  scanTypes: d.scanTypes,
  formats: d.formats,
  layout: d.layout,
  simplified: d.simplified,
});

/** Has XNAT build the zip, then saves it; with sample data there is no file. */
export async function downloadArchive(
  ctx: Ctx,
  plan: DownloadPlan & { part?: boolean },
  name: string,
) {
  const r = await ctx.api.prepareArchive(plan);
  const href = ctx.api.archiveUrl(r.id, name);
  if (href) clickLink(href, { download: name });
  return { size: r.size, href };
}

interface RunProps {
  ctx: Ctx;
  job: DownloadRecord;
  sessions: Session[];
  plan: Plan;
  name: string;
  report: Report;
}

const CANCEL = "Cancel this download? You won't be able to resume it.";

function Where({ label, dir, name }: { label: string; dir: string | null; name: string }) {
  return (
    <div className="dm-where">
      <span className="muted">{label}</span>
      <span className="dm-path mono">
        <Icon name="folder" />
        <span>
          {dir && <span className="muted">{dir}/</span>}
          {name}
        </span>
      </span>
    </div>
  );
}

function Saved(p: {
  files: number;
  sessions: number;
  bytes: number;
  skipped?: number;
  dir: string | null;
  name: string;
  children?: ReactNode;
}) {
  return (
    <div className="dm-run">
      <div className="dm-done">
        <Tile tone="emerald" icon="check" />
        <div>
          <h2>{`All ${fmt.plural(p.files, 'file')} saved`}</h2>
          <p className="muted num">
            {`${fmt.plural(p.sessions, 'session')} · ${fmt.bytes(p.bytes)}`}
            {p.skipped ? ` · ${fmt.plural(p.skipped, 'file')} already there` : ''}
          </p>
        </div>
      </div>
      <Where label="Saved to" dir={p.dir} name={p.name} />
      {p.children}
    </div>
  );
}

/* ---------- folder mode ---------- */
type RunState = 'ready' | 'running' | 'paused' | 'done' | 'stopped';

interface Transfer {
  done: Set<number>;
  skipped: number;
  bytes: number;
  inflight: Map<number, number>;
  failed: Map<number, string>;
  speed: number;
  abort: AbortController | null;
  auth: boolean;
  stopping: 'pause' | 'cancel' | null;
}

// What the page shows of a transfer, copied out of it as it runs.
interface Seen {
  moved: number;
  done: number;
  skipped: number;
  inflight: [number, number][];
  failed: [number, string][];
  speed: number;
  auth: boolean;
}
const UNSEEN: Seen = {
  moved: 0,
  done: 0,
  skipped: 0,
  inflight: [],
  failed: [],
  speed: 0,
  auth: false,
};
const inFlight = (s: Transfer) => [...s.inflight.values()].reduce((a, b) => a + b, 0);
const see = (s: Transfer): Seen => ({
  moved: s.bytes + inFlight(s),
  done: s.done.size,
  skipped: s.skipped,
  inflight: [...s.inflight],
  failed: [...s.failed],
  speed: s.speed,
  auth: s.auth,
});

function FolderRun({ ctx, job, sessions, plan, name, report }: RunProps) {
  const sample = ctx.api.mode === 'sample';
  const total = plan.entries.reduce((a, e) => a + e.size, 0);
  const [state, setState] = useState<RunState>('ready');
  const [folder, setFolder] = useState<{
    dir: FileSystemDirectoryHandle;
    root: FileSystemDirectoryHandle;
    label: string;
  } | null>(null);
  const [saved, setSaved] = useState<Grantable | null>(null);
  const [removed, setRemoved] = useState(false);
  const [seen, setSeen] = useState<Seen>(UNSEEN);
  const st = useRef<Transfer>({
    done: new Set(),
    skipped: 0,
    bytes: 0,
    inflight: new Map(),
    failed: new Map(),
    speed: 0,
    abort: null,
    auth: false,
    stopping: null,
  });
  useWakeLock(state === 'running');
  useLeaveGuard(state === 'running');
  useEffect(() => {
    if (state !== 'running') return undefined;
    const t = setInterval(() => setSeen(see(st.current)), 500);
    return () => clearInterval(t);
  }, [state]);
  // Bytes per second, smoothed over the last few seconds.
  useEffect(() => {
    if (state !== 'running') return undefined;
    const s = st.current;
    let last = s.bytes + inFlight(s);
    let at = Date.now();
    const t = setInterval(() => {
      const now = s.bytes + inFlight(s);
      const rate = ((now - last) * 1000) / Math.max(1, Date.now() - at);
      s.speed = s.speed ? s.speed * 0.7 + rate * 0.3 : rate;
      last = now;
      at = Date.now();
    }, 1000);
    return () => clearInterval(t);
  }, [state]);

  const status: DownloadStatus = state === 'stopped' ? 'cancelled' : state;
  const snapshot = (): Progress => {
    const s = st.current;
    const moved = s.bytes + inFlight(s);
    return {
      status,
      filesTotal: plan.entries.length,
      filesDone: s.done.size,
      bytesTotal: total,
      bytesDone: Math.round(moved),
      failed: s.failed.size,
      speed: s.speed,
      left: s.speed > 0 ? (total - moved) / s.speed : null,
    };
  };
  const snap = useRef(snapshot);
  const sent = useRef({ at: 0, saved: 0 });
  // Reports at most once a second, from the timer and from each file that lands: a hidden tab's
  // timers may run once a minute, but its transfers don't slow down.
  const beat = useRef(() => {});
  useEffect(() => {
    snap.current = snapshot;
    beat.current = () => {
      const now = Date.now();
      const s = sent.current;
      if (now - s.at < 900) return;
      const save = status === 'running' && now - s.saved >= 10000;
      s.at = now;
      if (save) s.saved = now;
      report(snap.current(), save);
    };
  });
  useEffect(() => {
    report(snap.current(), true);
  }, [status, report]);
  useEffect(() => {
    const t = setInterval(() => beat.current(), 1000);
    return () => clearInterval(t);
  }, []);
  useEffect(() => {
    if (sample) return undefined;
    let on = true;
    savedFolder(job.id)
      .then(async (dir) => {
        if (!dir) return;
        const granted =
          dir.queryPermission && (await dir.queryPermission({ mode: 'readwrite' })) === 'granted';
        if (!on) return;
        if (granted)
          setFolder({
            dir,
            root: await dir.getDirectoryHandle(name, { create: true }),
            label: dir.name,
          });
        else if (dir.requestPermission) setSaved(dir);
      })
      .catch(() => {});
    return () => {
      on = false;
    };
  }, [sample, job.id, name]);

  const into = async (dir: FileSystemDirectoryHandle) => {
    const f = { dir, root: await dir.getDirectoryHandle(name, { create: true }), label: dir.name };
    setFolder(f);
    saveFolder(job.id, dir);
    return f;
  };
  const pick = async () => {
    try {
      await into(await directoryPicker()!({ id: 'data-explorer-downloads', mode: 'readwrite' }));
    } catch (e) {
      if (!(e instanceof Error && e.name === 'AbortError')) ctx.toast(errorText(e));
    }
  };
  // Writing to the saved folder again needs the user's click when the browser asks.
  const reuse = async () => {
    try {
      if (!saved || (await saved.requestPermission!({ mode: 'readwrite' })) !== 'granted') return;
      run(undefined, (await into(saved)).root);
    } catch (e) {
      ctx.toast(errorText(e));
    }
  };
  type Dirs = Map<string, Promise<FileSystemDirectoryHandle>>;
  const dirOf = async (dirs: Dirs, root: FileSystemDirectoryHandle, parts: string[]) => {
    let h = root;
    let key = '';
    for (const p of parts) {
      key += '/' + p;
      if (!dirs.has(key)) dirs.set(key, h.getDirectoryHandle(p, { create: true }));
      h = await dirs.get(key)!;
    }
    return h;
  };
  const fetchOne = async (
    dirs: Dirs,
    root: FileSystemDirectoryHandle,
    e: Entry,
    k: number,
    signal: AbortSignal,
  ) => {
    const s = st.current;
    const dir = await dirOf(dirs, root, e.path.slice(0, -1));
    const leaf = e.path[e.path.length - 1];
    const have = await dir.getFileHandle(leaf).then(
      (h) => h.getFile(),
      () => null,
    );
    if (have && have.size === e.size) {
      s.skipped++;
      return;
    }
    const res = await fetch(e.url!, { credentials: 'same-origin', signal });
    if (endedSession(res.status)) {
      s.auth = true;
      throw new Error('Your session ended.');
    }
    if (!res.ok) throw new Error(`XNAT answered ${res.status}.`);
    const out = await (await dir.getFileHandle(leaf, { create: true })).createWritable();
    let got = 0;
    const count = new TransformStream<Uint8Array, Uint8Array>({
      transform(chunk, c) {
        got += chunk.byteLength;
        s.inflight.set(k, got);
        c.enqueue(chunk);
      },
    });
    try {
      await res.body!.pipeThrough(count).pipeTo(out);
    } finally {
      s.inflight.delete(k);
    }
  };
  // Sample data has no files: each one "arrives" after a moment.
  const simulate = async (e: Entry, k: number, signal: AbortSignal) => {
    const s = st.current;
    s.inflight.set(k, e.size / 2);
    await new Promise((r) => setTimeout(r, 4));
    s.inflight.delete(k);
    if (signal.aborted) throw new DOMException('stopped', 'AbortError');
  };
  const run = async (only?: Set<number>, root = folder?.root) => {
    const s = st.current;
    const abort = new AbortController();
    const dirs: Dirs = new Map();
    const one = sample
      ? simulate
      : (e: Entry, k: number, signal: AbortSignal) => fetchOne(dirs, root!, e, k, signal);
    s.abort = abort;
    s.auth = false;
    setSeen(see(s));
    setState('running');
    const todo = plan.entries
      .map((e, k) => [e, k] as const)
      .filter(([, k]) => !s.done.has(k) && (!only || only.has(k)));
    await pool(todo, sample ? 64 : WORKERS, async ([e, k]) => {
      if (abort.signal.aborted) return;
      for (let attempt = 0; ; attempt++) {
        try {
          await one(e, k, abort.signal);
          s.done.add(k);
          s.failed.delete(k);
          s.bytes += e.size;
          beat.current();
          return;
        } catch (err) {
          if (abort.signal.aborted || (err instanceof Error && err.name === 'AbortError')) return;
          if (s.auth || attempt >= RETRIES.length) {
            s.failed.set(k, errorText(err));
            if (s.auth) abort.abort();
            return;
          }
          await new Promise((r) => setTimeout(r, RETRIES[attempt]));
        }
      }
    });
    s.abort = null;
    setSeen(see(s));
    setState(
      abort.signal.aborted && !s.auth
        ? s.stopping === 'cancel'
          ? 'stopped'
          : 'paused'
        : s.done.size === plan.entries.length
          ? 'done'
          : 'paused',
    );
    s.stopping = null;
  };
  const stop = (how: 'pause' | 'cancel') => {
    const s = st.current;
    s.stopping = how;
    if (s.abort) s.abort.abort();
  };

  const moved = seen.moved;
  const pct = total
    ? Math.min(100, (moved / total) * 100)
    : (seen.done / Math.max(1, plan.entries.length)) * 100;
  const eta = leftText(seen.speed > 0 ? (total - moved) / seen.speed : null);
  const failed = seen.failed;
  const needFolder = !folder && !sample;
  const busy = state === 'running' || state === 'paused';
  const start = job.filesDone || job.bytesDone ? 'Resume' : 'Start download';
  const dir = folder ? folder.label : saved ? saved.name : null;
  // The buttons sit in the header row and keep their place; everything that comes and goes is below.
  const actions = needFolder ? (
    saved ? (
      <>
        <button className="btn" onClick={pick}>
          <Icon name="folder" />
          Choose another folder
        </button>
        <button className="btn primary" onClick={reuse}>
          <Icon name="download" />
          {start}
        </button>
      </>
    ) : (
      <button className="btn primary" onClick={pick}>
        <Icon name="folder" />
        Choose a folder
      </button>
    )
  ) : state === 'ready' ? (
    <>
      {!sample && (
        <button className="btn" onClick={pick}>
          <Icon name="folder" />
          Choose another folder
        </button>
      )}
      <button className="btn primary" onClick={() => run()}>
        <Icon name="download" />
        {start}
      </button>
    </>
  ) : state === 'running' ? (
    <>
      <button className="btn" onClick={() => stop('pause')}>
        Pause
      </button>
      <button
        className="btn"
        onClick={() => {
          if (confirm(CANCEL)) stop('cancel');
        }}
      >
        Cancel
      </button>
    </>
  ) : state === 'paused' ? (
    <>
      <button
        className="btn"
        onClick={() => {
          if (confirm(CANCEL)) setState('stopped');
        }}
      >
        Cancel
      </button>
      <button className="btn primary" onClick={() => run()}>
        <Icon name="download" />
        Resume
      </button>
    </>
  ) : null;
  // Cancelling ends the download; the folder Data Explorer made can go with it.
  const removeSaved = async () => {
    if (!confirm(`Delete the folder ${name} and everything Data Explorer saved in it?`)) return;
    try {
      await folder!.dir.removeEntry(name, { recursive: true });
      setRemoved(true);
    } catch (e) {
      ctx.toast(`The folder could not be deleted: ${errorText(e)}`);
    }
  };
  if (state === 'done' && !failed.length)
    return (
      <Saved
        files={plan.entries.length}
        sessions={sessions.length}
        bytes={total}
        skipped={seen.skipped}
        dir={dir}
        name={name}
      >
        <p className="muted">You can close this tab.</p>
      </Saved>
    );
  return (
    <div className="dm-run">
      <div className="dm-head">
        <div className="dm-amount">
          {state === 'ready' ? (
            <>
              <b className="num dm-big">{fmt.bytes(total)}</b>
              <span className="muted num">{fmt.plural(plan.entries.length, 'file')}</span>
            </>
          ) : (
            <>
              <b className="num dm-big">{fmt.bytes(moved)}</b>
              <span className="muted num">
                {'of '}
                {fmt.bytes(total)}
              </span>
            </>
          )}
        </div>
        <div className="actions dm-actions">{actions}</div>
      </div>
      {state !== 'ready' && (
        <>
          <span
            className="progress dm-bar"
            role="progressbar"
            aria-valuenow={Math.floor(pct)}
            aria-valuemin={0}
            aria-valuemax={100}
            aria-label="Download progress"
          >
            <i style={{ width: pct + '%' }} />
          </span>
          <div className="dm-row muted num">
            <span>
              {fmt.num(seen.done)}
              {' of '}
              {fmt.num(plan.entries.length)}
              {' files'}
              {seen.skipped ? ` · ${fmt.num(seen.skipped)} already there` : ''}
              {failed.length ? ` · ${failed.length} failed` : ''}
            </span>
            <span>
              <b className="dm-pct">{Math.floor(pct)}%</b>
              {state === 'running'
                ? ` · ${seen.speed ? fmt.bytes(seen.speed) + '/s' : 'starting…'}${eta ? ' · ' + eta : ''}`
                : state === 'paused'
                  ? ' · Paused'
                  : state === 'stopped'
                    ? ' · Cancelled'
                    : ''}
            </span>
          </div>
        </>
      )}
      {busy && (
        <div className="dm-active">
          {Array.from({ length: WORKERS }, (_, i) => {
            const it = seen.inflight[i];
            if (!it || state !== 'running')
              return (
                <div key={'e' + i} className="dm-file">
                  <span />
                </div>
              );
            const [k, got] = it;
            const e = plan.entries[k];
            return (
              <div key={k} className="dm-file">
                <span className="mono trunc">{e.path.slice(-3).join('/')}</span>
                <span className="progress">
                  <i style={{ width: Math.min(100, (got / Math.max(1, e.size)) * 100) + '%' }} />
                </span>
              </div>
            );
          })}
        </div>
      )}
      {state !== 'stopped' && (
        <Where
          label={
            busy
              ? 'Saving to'
              : dir || !needFolder
                ? 'Saves to'
                : 'Saves to a new folder inside the one you choose'
          }
          dir={dir}
          name={name}
        />
      )}
      {state === 'running' && (
        <Notice kind="info" icon="lock">
          Keep this tab open until the download finishes.
        </Notice>
      )}
      {seen.auth && (
        <Notice kind="warning">
          <span>
            {'Your session ended. '}
            <a href={`/auth/login?rd=${encodeURIComponent(location.pathname)}`}>Sign in again</a>,
            then Resume.
          </span>
        </Notice>
      )}
      {state === 'stopped' && (
        <div className="dm-ended">
          <div className="dm-ended-text">
            <h2>Download cancelled</h2>
            <p className="muted">
              {removed ? (
                `The folder ${name} was deleted.`
              ) : seen.done && folder ? (
                <>
                  {fmt.plural(seen.done, 'file')}
                  {' saved so far '}
                  {seen.done === 1 ? 'is' : 'are'}
                  {' in '}
                  <span className="mono">
                    {folder.label}/{name}
                  </span>
                  .
                </>
              ) : seen.done ? (
                `${fmt.plural(seen.done, 'file')} were saved before you cancelled.`
              ) : (
                'Nothing was saved.'
              )}
              {
                ' To download these sessions again, start over from Data Explorer or from Downloads.'
              }
            </p>
          </div>
          {folder && seen.done > 0 && !removed && (
            <button className="btn danger" onClick={removeSaved}>
              <Icon name="trash" />
              Delete saved files
            </button>
          )}
        </div>
      )}
      {failed.length > 0 && (state === 'paused' || state === 'done') && (
        <div className="panel dm-failed">
          <div className="p-row">
            <b>
              {fmt.plural(failed.length, 'file')}
              {' could not be saved'}
            </b>
            <button className="btn sm" onClick={() => run(new Set(failed.map(([k]) => k)))}>
              {'Retry '}
              {failed.length === 1 ? 'it' : 'them'}
            </button>
          </div>
          <div className="list">
            {failed.slice(0, 8).map(([k, reason]) => (
              <div key={k} className="li">
                <span className="row-main">
                  <span className="mono trunc">{plan.entries[k].path.slice(-3).join('/')}</span>
                  <span className="row-l2">{reason}</span>
                </span>
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}

/* ---------- zip parts ---------- */
type PartStatus = 'preparing' | 'started' | 'failed';

function PartsRun({ ctx, job, sessions, plan, name, report }: RunProps) {
  const parts: { ids: string[]; bytes: number }[] = [];
  let cur: { ids: string[]; bytes: number } | null = null;
  for (const s of sessions) {
    const b = plan.perSession.get(s.id) || 0;
    if (!b) continue;
    if (!cur || (cur.bytes + b > PART_BYTES && cur.ids.length)) {
      cur = { ids: [], bytes: 0 };
      parts.push(cur);
    }
    cur.ids.push(s.id);
    cur.bytes += b;
  }
  const [status, setStatus] = useState<Record<number, PartStatus>>({});
  const get = async (i: number) => {
    const fileName = `${name}-part-${String(i + 1).padStart(2, '0')}-of-${String(parts.length).padStart(2, '0')}.zip`;
    setStatus((x) => ({ ...x, [i]: 'preparing' }));
    try {
      await downloadArchive(ctx, { ...planOf(job), sessions: parts[i].ids, part: true }, fileName);
      setStatus((x) => ({ ...x, [i]: 'started' }));
    } catch (e) {
      setStatus((x) => ({ ...x, [i]: 'failed' }));
      ctx.toast(errorText(e));
    }
  };
  const next = parts.findIndex((_, i) => !status[i]);
  const started = Object.values(status).filter((x) => x === 'started').length;
  const bytes = parts.reduce((a, p) => a + p.bytes, 0);
  const state: DownloadStatus = started === parts.length ? 'done' : started ? 'running' : 'ready';
  const snapshot = (): Progress => ({
    status: state,
    filesTotal: parts.length,
    filesDone: started,
    bytesTotal: bytes,
    bytesDone: parts.filter((_, i) => status[i] === 'started').reduce((a, p) => a + p.bytes, 0),
    failed: Object.values(status).filter((x) => x === 'failed').length,
    parts: true,
  });
  const snap = useRef(snapshot);
  useEffect(() => {
    snap.current = snapshot;
  });
  useEffect(() => {
    report(snap.current(), true);
  }, [started, state, report]);
  useEffect(() => {
    const t = setInterval(() => report(snap.current()), 1000);
    return () => clearInterval(t);
  }, [report]);
  return (
    <div className="dm-run">
      <p className="muted" style={{ margin: 0 }}>
        {"This browser can't save into a folder, so the download is split into "}
        {fmt.plural(parts.length, 'zip')}
        {' of about 2 GB. Chrome or Edge can save to a folder instead.'}
      </p>
      <div className="dm-parts">
        {parts.map((p, i) => (
          <div key={i} className="dm-part">
            <span className="num dm-part-n">{i + 1}</span>
            <span className="row-main">
              <span>{fmt.plural(p.ids.length, 'session')}</span>
              <span className="row-l2 num">{fmt.bytes(p.bytes)}</span>
            </span>
            <span className="muted">
              {status[i] === 'preparing'
                ? 'Preparing…'
                : status[i] === 'started'
                  ? 'Downloading in your browser'
                  : status[i] === 'failed'
                    ? 'Could not start'
                    : ''}
            </span>
            <button
              className={`btn sm${i === next ? ' primary' : ''}`}
              disabled={status[i] === 'preparing'}
              onClick={() => get(i)}
            >
              {status[i] ? 'Again' : 'Download'}
            </button>
          </div>
        ))}
      </div>
    </div>
  );
}

/* ---------- the page ---------- */
// A finished download opens to what it saved. Downloading it again is a new download.
function Finished({ ctx, job, name }: { ctx: Ctx; job: DownloadRecord; name: string }) {
  const [dir, setDir] = useState<string | null>(null);
  const [starting, setStarting] = useState(false);
  useEffect(() => {
    let on = true;
    savedFolder(job.id).then((d) => {
      if (on && d) setDir(d.name);
    });
    return () => {
      on = false;
    };
  }, [job.id]);
  const again = async () => {
    setStarting(true);
    try {
      const { id } = await ctx.api.createDownload({
        ...planOf(job),
        mode: job.mode,
        id: ctx.api.downloadId(),
      });
      openDownloadTab(ctx, id, 'here');
    } catch (e) {
      setStarting(false);
      ctx.toast(errorText(e));
    }
  };
  const files = job.filesTotal ?? job.filesDone ?? 0;
  const bytes = job.bytesTotal ?? job.bytesDone ?? job.size ?? 0;
  const button = (
    <div className="actions">
      <button className="btn" disabled={starting} onClick={again}>
        <Icon name="download" />
        Download again
      </button>
    </div>
  );
  if (job.mode === 'parts')
    return (
      <div className="dm-run">
        <div className="dm-done">
          <Tile tone="emerald" icon="check" />
          <div>
            <h2>{`All ${fmt.plural(files, 'zip part')} sent to your browser`}</h2>
            <p className="muted num">
              {`${fmt.plural(job.sessions.length, 'session')} · ${fmt.bytes(bytes)}`}
            </p>
          </div>
        </div>
        {button}
      </div>
    );
  return (
    <Saved files={files} sessions={job.sessions.length} bytes={bytes} dir={dir} name={name}>
      {button}
    </Saved>
  );
}

export function DownloadManager({ ctx, id }: { ctx: Ctx; id: string }) {
  const framed = ctx.api.mode === 'live' && window.parent !== window;
  const job = useLoad(async () => {
    const d = await ctx.api.getDownload(id);
    return { ...d, attempt: attempts(await ctx.api.listDownloads()).get(id)?.[0] };
  }, [id]);
  const finished = job.data?.status === 'done';
  const [ended, setEnded] = useState(false);
  const mine = useDownloadLock(id, !framed && !!job.data && !finished && !ended);
  const report = useReporter(ctx, id);
  const reportRun = useCallback<Report>(
    (m, save) => {
      report(m, save);
      if (FINAL.has(m.status)) setEnded(true);
    },
    [report],
  );
  useEffect(() => {
    if (framed) return undefined;
    here.add(id);
    return () => {
      here.delete(id);
    };
  }, [id, framed]);
  const [plan, setPlan] = useState<Plan | null>(null);
  const [listed, setListed] = useState(0);
  const [error, setError] = useState<unknown>(null);
  const known = useSessions(ctx.api, job.data?.sessions ?? []);
  const sessions = job.data
    ? job.data.sessions.map((sid) => known.map.get(sid)).filter((s): s is Session => !!s)
    : [];
  const looked = !!job.data && !known.loading && !known.error;
  useEffect(() => {
    if (!job.data || !looked || plan || framed || finished || !mine) return;
    report({ status: 'listing', filesDone: 0, filesTotal: sessions.length }, true);
    listFiles(ctx, job.data, sessions, (n) => {
      setListed(n);
      report({ status: 'listing', filesDone: n, filesTotal: sessions.length });
    }).then(setPlan, setError);
    // Lists once, when the plan, its sessions and the lock are all in.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [job.data, looked, mine]);
  const folderMode =
    job.data && job.data.mode !== 'parts' && (canPickFolder() || ctx.api.mode === 'sample');
  // A reload or pasted link can land this page in the launchpad's frame, where the browser won't
  // open a folder picker and switching apps would end the transfer.
  if (framed) {
    return (
      <div className="wrap dm">
        <div className="panel dm-step">
          <Tile tone="indigo" icon="download" />
          <div>
            <h2>Downloads run in their own tab</h2>
            <a className="btn primary" href={location.pathname} target="_blank" rel="noopener">
              <Icon name="external" />
              Open in its own tab
            </a>
          </div>
        </div>
      </div>
    );
  }
  if (mine === false)
    return (
      <div className="wrap dm">
        <div className="panel dm-step">
          <Tile tone="indigo" icon="download" />
          <div>
            <h2>This download is open in another tab</h2>
            <p className="muted">Use that tab, or close it and this one takes over.</p>
          </div>
        </div>
      </div>
    );
  const name = job.data ? jobName(job.data, sessions, job.data.attempt) : '';
  const missing = looked ? known.missing.length : 0;
  return (
    <div className="wrap dm">
      {job.data && (
        <header className="dm-top">
          <h1>
            {job.data.sessions.length === 1 && sessions.length === 1
              ? `Download ${sessions[0].label}`
              : `Download ${fmt.plural(job.data.sessions.length, 'session')}`}
          </h1>
          <p className="muted">
            {[
              job.data.scanTypes.length > 3
                ? fmt.plural(job.data.scanTypes.length, 'scan type')
                : job.data.scanTypes.join(', '),
              job.data.formats.join(', '),
              job.data.layout === 'project'
                ? 'folders by project and subject'
                : 'a folder per session',
            ].join(' · ')}
          </p>
        </header>
      )}
      {job.loading && <Loading what="the download" />}
      {job.error && <Failed error={job.error} />}
      {job.data && finished && (
        <div className="panel">
          <Finished ctx={ctx} job={job.data} name={name} />
        </div>
      )}
      {job.data && !finished && !plan && !error && !known.error && (
        <div className="panel dm-step">
          <span className="spin" aria-hidden="true" />
          <div>
            <h2>Listing files</h2>
            <p className="muted num">
              {fmt.num(listed)}
              {' of '}
              {fmt.num(known.loading ? job.data.sessions.length : sessions.length)}
              {' sessions'}
            </p>
          </div>
        </div>
      )}
      {!!error && <Failed error={error} />}
      {known.error && <Failed error={known.error} />}
      {!finished && missing > 0 && (
        <Notice kind="warning">
          <span>
            {fmt.plural(missing, 'session')}
            {' in this download '}
            {missing === 1 ? 'is' : 'are'}
            {' no longer visible to you and will be left out.'}
          </span>
        </Notice>
      )}
      {plan &&
        job.data &&
        !finished &&
        (plan.entries.length ? (
          <div className="panel">
            {folderMode ? (
              <FolderRun
                ctx={ctx}
                job={job.data}
                sessions={sessions}
                plan={plan}
                name={name}
                report={reportRun}
              />
            ) : (
              <PartsRun
                ctx={ctx}
                job={job.data}
                sessions={sessions}
                plan={plan}
                name={name}
                report={reportRun}
              />
            )}
          </div>
        ) : (
          <div className="panel empty">
            <span>None of these sessions has files of the chosen scan types and formats.</span>
          </div>
        ))}
    </div>
  );
}

/* ---------- the user's downloads ---------- */
const MODES: Record<DownloadMode, [string, string, Tone]> = {
  folder: ['To a folder', 'folder', 'indigo'],
  parts: ['Zip parts', 'download', 'cyan'],
  zip: ['One zip', 'download', 'cyan'],
  part: ['Zip part', 'download', 'cyan'],
};
const STATES: Record<DownloadStatus, [string, Tone]> = {
  started: ['Started', 'slate'],
  listing: ['Listing files', 'indigo'],
  ready: ['Waiting to start', 'amber'],
  running: ['Downloading', 'indigo'],
  paused: ['Paused', 'amber'],
  done: ['Finished', 'emerald'],
  cancelled: ['Cancelled', 'slate'],
  failed: ['Failed', 'rose'],
};
type Row = DownloadRecord & Partial<FeedMessage> & { live?: boolean };

const isZip = (d: DownloadRecord) => d.mode === 'zip' || d.mode === 'part';
// What is known of a download: a zip is the browser's once handed over, and a folder or parts
// download with no page open has stopped, whatever it last reported.
export function rowStatus(d: DownloadRecord, live: boolean): [string, Tone] {
  if (isZip(d)) return ['Sent to your browser', 'slate'];
  const s = d.status || 'started';
  if (!live && (s === 'running' || s === 'listing')) return ['Stopped', 'amber'];
  if (!live && (s === 'started' || s === 'ready')) return ['Not started', 'slate'];
  return STATES[s] || STATES.started;
}
export const reopenLabel = (d: DownloadRecord) =>
  d.status === 'done'
    ? 'Open'
    : d.status === 'cancelled'
      ? 'Start again'
      : d.filesDone || d.bytesDone
        ? 'Resume'
        : 'Start';
// A finished or cancelled download is never live, even while its page is still open, and shows
// as ended once its page has said so.
export function withFeed(d: DownloadRecord, feed: Feed, now = Date.now()): Row {
  const m = feed.messages.get(d.id);
  if (!(m && FINAL.has(m.status)) && !isLive(feed, d.id, now)) return d;
  const r: Row = { ...d, ...m };
  return { ...r, live: !FINAL.has(r.status || 'started') };
}
// Downloads of the same sessions and choices, numbered oldest first, for those made more than once.
export function attempts(list: DownloadRecord[]) {
  const groups = new Map<string, DownloadRecord[]>();
  for (const d of list) {
    const k = JSON.stringify([
      isZip(d) ? 'zip' : d.mode,
      [...d.sessions].sort(),
      [...d.scanTypes].sort(),
      [...d.formats].sort(),
      d.layout,
      d.simplified,
    ]);
    groups.set(k, [...(groups.get(k) || []), d]);
  }
  const out = new Map<string, [number, number]>();
  for (const g of groups.values())
    if (g.length > 1)
      [...g]
        .sort((a, b) => String(a.created).localeCompare(String(b.created)))
        .forEach((d, i) => out.set(d.id, [i + 1, g.length]));
  return out;
}

export function DownloadsPage({ ctx }: { ctx: Ctx }) {
  const feed = useDownloadFeed();
  const [rev, setRev] = useState(0);
  // Loaded again whenever a download starts or stops, for what its tab saved.
  const list = useLoad(() => ctx.api.listDownloads(), [], { refresh: `${rev} ${going(feed)}` });
  useEffect(() => {
    const t = setInterval(() => setRev((n) => n + 1), 15000);
    return () => clearInterval(t);
  }, []);
  const again = async (d: Row) => {
    const name = `data-explorer-${d.sessions.length}-sessions.zip`;
    try {
      const { href } = await downloadArchive(ctx, planOf(d), name);
      ctx.toast(href ? 'The zip is downloading.' : 'Sample data has no files.');
      setRev((n) => n + 1);
    } catch (e) {
      ctx.toast(errorText(e));
    }
  };
  const rows = (list.data || []).map((d) => withFeed(d, feed));
  const tries = attempts(list.data || []);
  return (
    <div className="wrap dm-list">
      {list.loading && !list.data && <Loading what="your downloads" />}
      {list.error && <Failed error={list.error} />}
      {list.data &&
        (rows.length ? (
          <div className="panel dlr-list">
            {rows.map((d) => {
              const [modeLabel, icon, tone] = MODES[d.mode] || MODES.zip;
              const [label, stTone] = rowStatus(d, !!d.live);
              const pct =
                d.bytesTotal && d.status !== 'done'
                  ? Math.min(100, Math.floor((100 * (d.bytesDone || 0)) / d.bytesTotal))
                  : null;
              const left = d.live && d.status === 'running' ? leftText(d.left) : '';
              const n = (d.sessions || []).length;
              const attempt = tries.get(d.id);
              const meta = [
                modeLabel,
                fmt.rel(d.created),
                d.size ? fmt.bytes(d.size) : d.bytesTotal ? fmt.bytes(d.bytesTotal) : '',
                attempt ? `attempt ${attempt[0]} of ${attempt[1]}` : '',
                d.live && !here.has(d.id)
                  ? d.status === 'running' || d.status === 'listing'
                    ? 'running in another tab'
                    : 'open in another tab'
                  : '',
              ];
              return (
                <div key={d.id} className="dlr">
                  <Tile tone={tone} icon={icon} />
                  <span className="row-main">
                    <span className="dlr-title">
                      {fmt.plural(n, 'session')}
                      <span className="muted">
                        {' · '}
                        {(d.formats || []).join(', ')}
                        {' · '}
                        {(d.scanTypes || []).length > 2
                          ? fmt.plural(d.scanTypes.length, 'scan type')
                          : (d.scanTypes || []).join(', ')}
                      </span>
                    </span>
                    <span className="row-l2">{meta.filter(Boolean).join(' · ')}</span>
                  </span>
                  <span className="dlr-state">
                    <span className="dlr-line">
                      <Pill tone={stTone} dot>
                        {label}
                        {d.live && d.status === 'listing'
                          ? ` ${d.filesDone || 0} of ${d.filesTotal || 0}`
                          : ''}
                      </Pill>
                      {pct != null && (
                        <span className="muted num trunc">
                          {left ? `${pct}% · ${left}` : `${pct}%`}
                        </span>
                      )}
                    </span>
                    {pct != null && (
                      <span className="progress dlr-bar">
                        <i style={{ width: pct + '%' }} />
                      </span>
                    )}
                  </span>
                  <span className="actions dlr-actions">
                    {d.mode === 'folder' || d.mode === 'parts' ? (
                      here.has(d.id) ? (
                        <button
                          className="btn sm"
                          onClick={() => ctx.nav({ view: 'download', download: d.id })}
                        >
                          Show
                        </button>
                      ) : d.live ? null : (
                        <button className="btn sm" onClick={() => openDownloadTab(ctx, d.id)}>
                          {reopenLabel(d)}
                        </button>
                      )
                    ) : (
                      <button className="btn sm" onClick={() => again(d)}>
                        Download again
                      </button>
                    )}
                    <button
                      className="btn sm ghost"
                      title="Select these sessions"
                      onClick={() => {
                        ctx.toggleSel(d.sessions, true);
                        ctx.toast(`Selected ${fmt.plural(n, 'session')}.`);
                      }}
                    >
                      Select
                    </button>
                  </span>
                </div>
              );
            })}
          </div>
        ) : (
          <div className="panel empty">
            <Tile tone="slate" icon="download" />
            <span>
              No downloads yet. Select sessions anywhere in Data Explorer and choose Download.
            </span>
          </div>
        ))}
    </div>
  );
}

// Each download's last running report, kept until it ends or goes quiet for RECENT. A page that
// can't see the download tab's lock loses the download between reports, and a pause or retry
// reports without progress; neither should flip the top bar back to "Downloads".
type Kept = Map<string, { m: FeedMessage; at: number }>;
const keepRunning = (prev: Kept, feed: Feed): Kept => {
  const next = new Map(prev);
  for (const m of feed.messages.values()) {
    const k = next.get(m.id);
    if (FINAL.has(m.status)) next.delete(m.id);
    else if (m.status === 'running' && m.bytesTotal) next.set(m.id, { m, at: m.heard });
    else if (k) next.set(m.id, { m: k.m, at: m.heard });
  }
  return next;
};
function useSteadyRunning(feed: Feed) {
  const [seen, setSeen] = useState(feed);
  const [kept, setKept] = useState<Kept>(() => keepRunning(new Map(), feed));
  if (seen !== feed) {
    setSeen(feed);
    setKept(keepRunning(kept, feed));
  }
  useEffect(() => {
    if (!kept.size) return undefined;
    const due = Math.min(...[...kept.values()].map((k) => k.at)) + RECENT - Date.now();
    const t = setTimeout(
      () => {
        const now = Date.now();
        setKept((cur) => {
          const next = new Map([...cur].filter(([, k]) => now - k.at < RECENT));
          return next.size === cur.size ? cur : next;
        });
      },
      Math.max(0, due) + 1,
    );
    return () => clearTimeout(t);
  }, [kept]);
  return useMemo(() => [...kept.values()].map((k) => k.m), [kept]);
}

// In the top bar: shows progress while a download runs in another tab, and opens the list.
export function DownloadsButton({ ctx }: { ctx: Ctx }) {
  const feed = useDownloadFeed();
  const active = [...feed.messages.values()].filter(
    (m) => isLive(feed, m.id) && !FINAL.has(m.status),
  );
  const running = useSteadyRunning(feed);
  const pct = running.length
    ? Math.floor(
        (100 * running.reduce((a, m) => a + (m.bytesDone || 0), 0)) /
          running.reduce((a, m) => a + (m.bytesTotal || 0), 0),
      )
    : null;
  return (
    <button
      className={`btn dlbtn${active.length || running.length ? ' on' : ''}`}
      onClick={() => ctx.nav({ view: 'downloads' })}
      aria-label={pct != null ? `Downloads, ${pct}% done` : 'Downloads'}
      title="Downloads"
    >
      {pct != null ? (
        <>
          <span className="dl-ring" style={{ '--p': pct } as CSSProperties} aria-hidden="true" />
          <span className="num">{pct}%</span>
        </>
      ) : (
        <>
          <Icon name="download" />
          <span className="tl">Downloads</span>
        </>
      )}
    </button>
  );
}
