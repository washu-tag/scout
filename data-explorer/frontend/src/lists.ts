/* Sample data's worklists and downloads, kept in this browser by the server's rules with sharing
   simulated, and the worklists a browser kept before the server did, to move there. */
import { iso } from './format';
import { ApiError, getJson, send, uuid } from './http';
import type {
  Activity,
  Counts,
  DownloadMode,
  DownloadPlan,
  DownloadProgress,
  DownloadRecord,
  ItemResult,
  ListStore,
  Me,
  Member,
  Person,
  Recent,
  Worklist,
  WorklistItem,
  WorklistKind,
} from './types';

const LISTS_KEY = 'scout-data-explorer-worklists';
const SEEDED_KEY = 'scout-data-explorer-sample-seeded';
const RECENT_KEY = 'scout-data-explorer-recent';
const NOT_SHARED = 'This worklist does not exist or is not shared with you.';

/** A worklist as this browser keeps it. */
export type StoredWorklist = Omit<Worklist, 'role' | 'hidden' | 'counts'>;

type LegacyItem = WorklistItem & { qc?: ItemResult; found?: unknown };
/** An item as kept before ``result`` held its QC result and annotation count. */
const upgradeItem = (i: LegacyItem): WorklistItem => ({
  ...i,
  result: i.result !== undefined ? i.result : i.qc || (i.found ? { found: i.found } : null),
});

function readLists(): StoredWorklist[] {
  try {
    const v: unknown = JSON.parse(localStorage.getItem(LISTS_KEY) || '[]');
    return Array.isArray(v) ? v : [];
  } catch {
    return [];
  }
}

const TASKS: readonly string[] = ['qc', 'annotate', 'process'] satisfies WorklistKind[];
const NOT_A_TASK = 'That is not a valid task.';

/** Worklists saved only in this browser. Ones without a current task are dropped from storage. */
export const legacyWorklists = () => {
  const all = readLists();
  const stale = all.filter((w) => !TASKS.includes(w.kind)).map((w) => w.id);
  if (stale.length) dropLegacyWorklists(stale);
  return all
    .filter((w) => !stale.includes(w.id))
    .map((w) => ({ ...w, items: w.items.map(upgradeItem) }));
};

export const dropLegacyWorklists = (ids: string[]) => {
  try {
    const left = readLists().filter((w) => !ids.includes(w.id));
    if (left.length) localStorage.setItem(LISTS_KEY, JSON.stringify(left));
    else localStorage.removeItem(LISTS_KEY);
  } catch {
    // Storage blocked.
  }
};

export function readRecent(): Recent[] {
  try {
    return JSON.parse(localStorage.getItem(RECENT_KEY) || '[]');
  } catch {
    return [];
  }
}

export const remember = (id: string) => {
  try {
    const list = [{ id, at: iso(new Date()) }, ...readRecent().filter((x) => x.id !== id)].slice(
      0,
      6,
    );
    localStorage.setItem(RECENT_KEY, JSON.stringify(list));
  } catch {
    // Storage blocked.
  }
};

/* A download plan for the download tab, kept in this browser, which the tab shares with the page
   that opened it. */
const DOWNLOAD_KEY = 'data-explorer-download-';
const readDownload = (id: string): DownloadRecord | null =>
  JSON.parse(localStorage.getItem(DOWNLOAD_KEY + id) || 'null');

export const localDownload = {
  async create(plan: DownloadPlan & { mode?: DownloadMode; id?: string; size?: number | null }) {
    const id = plan.id || 'local-' + uuid();
    try {
      localStorage.setItem(
        DOWNLOAD_KEY + id,
        JSON.stringify({
          status: 'started',
          ...plan,
          id,
          mode: plan.mode || 'folder',
          created: new Date().toISOString(),
        }),
      );
    } catch {
      throw new ApiError(
        500,
        'This browser blocked local storage, so the download tab cannot open.',
      );
    }
    return { id };
  },
  async list() {
    const out: DownloadRecord[] = [];
    try {
      for (let i = 0; i < localStorage.length; i++) {
        const k = localStorage.key(i);
        if (k && k.startsWith(DOWNLOAD_KEY)) {
          const v = readDownload(k.slice(DOWNLOAD_KEY.length));
          if (v && v.id) out.push(v);
        }
      }
    } catch {
      // Storage blocked.
    }
    return out.sort((a, b) => String(b.created).localeCompare(String(a.created))).slice(0, 50);
  },
  async update(id: string, patch: DownloadProgress) {
    try {
      const v = readDownload(id);
      const kept = Object.fromEntries(Object.entries(patch).filter(([, x]) => x != null));
      if (v) localStorage.setItem(DOWNLOAD_KEY + id, JSON.stringify({ ...v, ...kept }));
    } catch {
      // Storage blocked.
    }
    return { ok: true };
  },
  async get(id: string) {
    let v: DownloadRecord | null = null;
    try {
      v = readDownload(id);
    } catch {
      // Storage blocked.
    }
    if (!v) throw new ApiError(404, 'This download does not exist in this browser.');
    return v;
  },
};

export function localLists(
  me: Pick<Me, 'username' | 'name'>,
  directory: Person[],
  seed: StoredWorklist | null,
): ListStore {
  const now = () => new Date().toISOString();
  const fail = (status: number, message: string): never => {
    throw new ApiError(status, message);
  };
  const upgrade = (w: StoredWorklist): StoredWorklist => ({
    ...w,
    createdBy: w.createdBy ?? me.username,
    launchedAt: w.launchedAt ?? null,
    activity: w.activity || [],
    members: w.members || [{ username: me.username, name: me.name, role: 'owner' }],
    items: w.items.map((i) => ({
      ...upgradeItem(i),
      assignee: i.assignee ?? null,
      doneBy: i.doneBy ?? null,
      doneAt: i.doneAt ?? null,
    })),
  });
  let all = readLists()
    .filter((w) => TASKS.includes(w.kind))
    .map(upgrade);
  try {
    if (seed && !localStorage.getItem(SEEDED_KEY)) {
      all.push(seed);
      localStorage.setItem(SEEDED_KEY, '1');
    }
  } catch {
    if (seed) all.push(seed);
  }
  const save = () => {
    try {
      localStorage.setItem(LISTS_KEY, JSON.stringify(all));
    } catch {
      // Storage blocked.
    }
  };
  const isMember = (w: StoredWorklist) => w.members.some((m) => m.username === me.username);
  const get = (id: string) => all.find((w) => w.id === id && isMember(w)) || fail(404, NOT_SHARED);
  const roleOf = (w: StoredWorklist) => w.members.find((m) => m.username === me.username)!.role;
  const owner = (w: StoredWorklist) =>
    roleOf(w) === 'owner' || fail(403, 'Only an owner of this worklist can do that.');
  const log = (
    w: StoredWorklist,
    action: string,
    session: string | null,
    detail: Activity['detail'],
  ) => {
    w.activity = [
      { actor: me.username, action, session, detail, at: now() },
      ...(w.activity || []),
    ].slice(0, 20);
  };
  const counts = (w: StoredWorklist) => {
    const c: Counts = { total: w.items.length, todo: 0, done: 0, skipped: 0, mine: 0 };
    for (const i of w.items) {
      c[i.state]++;
      if (i.state === 'todo' && i.assignee === me.username) c.mine++;
    }
    return c;
  };
  const keepOwner = (w: StoredWorklist, leaving: string) =>
    w.members.some((m) => m.role === 'owner' && m.username !== leaving) ||
    fail(409, 'A worklist needs at least one owner.');
  // A copy after a short wait, as a server would answer.
  const later = <T>(v: T): Promise<T> =>
    new Promise((ok) =>
      setTimeout(() => ok(JSON.parse(JSON.stringify(v === undefined ? null : v))), 60),
    );
  const done = <T>(v: T) => {
    save();
    return later(v);
  };
  return {
    lists: async () =>
      later(
        all.filter(isMember).map((w) => ({
          id: w.id,
          name: w.name,
          kind: w.kind,
          command: w.command,
          role: roleOf(w),
          createdBy: w.createdBy,
          createdByName: w.members.find((m) => m.username === w.createdBy)?.name || '',
          created: w.created,
          launchedAt: w.launchedAt,
          people: w.members.length,
          counts: counts(w),
        })),
      ),
    list: async (id) => {
      const w = get(id);
      return later({ ...w, role: roleOf(w), hidden: 0, counts: counts(w) });
    },
    createList: async (body) => {
      if (!TASKS.includes(body.kind)) fail(400, NOT_A_TASK);
      const id = Date.now().toString(36) + Math.random().toString(36).slice(2, 6);
      const items = body.items.map((it): WorklistItem => {
        const fin = !!it.state && it.state !== 'todo';
        return {
          id: it.session,
          state: it.state || 'todo',
          assignee: fin ? me.username : null,
          doneBy: fin ? me.username : null,
          doneAt: fin ? now() : null,
          result: it.result || null,
        };
      });
      const w: StoredWorklist = {
        id,
        name: body.name,
        kind: body.kind,
        command: body.command || null,
        ask: body.ask || '',
        filter: body.filter || {},
        createdBy: me.username,
        created: now(),
        launchedAt: null,
        members: [{ username: me.username, name: me.name, role: 'owner' }],
        items,
        activity: [],
      };
      log(w, 'created', null, { items: items.length });
      all.unshift(w);
      return done({ id });
    },
    updateList: async (id, patch) => {
      const w = get(id);
      if (patch.launched) {
        w.launchedAt = now();
        for (const i of w.items)
          if (patch.sessions?.includes(i.id)) {
            i.launchedBy = me.username;
            i.launchedAt = now();
          }
        log(w, 'launched', null, { sessions: patch.count || 0 });
      }
      if (['name', 'kind', 'inputs', 'scans'].some((k) => k in patch)) owner(w);
      if (patch.name !== undefined) {
        w.name = patch.name;
        log(w, 'renamed', null, { name: patch.name });
      }
      if (patch.kind !== undefined) {
        if (!TASKS.includes(patch.kind)) fail(400, NOT_A_TASK);
        const command = patch.kind === 'process' ? patch.command || null : null;
        const started = !!w.launchedAt || w.items.some((i) => i.state !== 'todo' || i.result);
        if (started && (patch.kind !== w.kind || command?.wrapperId !== w.command?.wrapperId))
          fail(409, "Work has started on this worklist, so its task can't change.");
        w.kind = patch.kind;
        w.command = command;
        log(w, 'task', null, { kind: w.kind, command: w.command && w.command.label });
      }
      for (const key of ['inputs', 'scans'] as const) {
        if (patch[key] === undefined) continue;
        if (w.kind !== 'process' || !w.command)
          fail(400, 'Only a processing worklist has command inputs.');
        w.command = { ...w.command!, [key]: patch[key] };
        log(w, key, null, null);
      }
      return done({ ok: true });
    },
    deleteList: async (id) => {
      owner(get(id));
      all = all.filter((w) => w.id !== id);
      return done({ ok: true });
    },
    addItems: async (id, sessions) => {
      const w = get(id);
      owner(w);
      const have = new Set(w.items.map((i) => i.id));
      const fresh = [...new Set(sessions)].filter((s) => !have.has(s));
      w.items.push(
        ...fresh.map(
          (s): WorklistItem => ({
            id: s,
            state: 'todo',
            assignee: null,
            doneBy: null,
            doneAt: null,
            result: null,
          }),
        ),
      );
      if (fresh.length) log(w, 'added', null, { items: fresh.length });
      return done({ added: fresh.length });
    },
    setItem: async (id, sid, body) => {
      const w = get(id);
      const it =
        w.items.find((i) => i.id === sid) || fail(404, 'That session is not in this worklist.');
      if (it.assignee && it.assignee !== me.username && roleOf(w) !== 'owner')
        fail(409, `This session is assigned to ${it.assignee}.`);
      const fin = body.state !== 'todo';
      it.state = body.state;
      if ('result' in body) it.result = body.result ?? null;
      if (fin) {
        it.assignee = it.assignee || me.username;
        it.doneBy = me.username;
        it.doneAt = now();
      } else {
        it.doneBy = null;
        it.doneAt = null;
      }
      log(w, body.state, sid, body.result?.verdict ? { verdict: body.result.verdict } : null);
      return done({ assignee: it.assignee, doneBy: it.doneBy, doneAt: it.doneAt });
    },
    next: async (id, after) => {
      const w = get(id);
      const start = w.items.findIndex((i) => i.id === after);
      const order = (i: WorklistItem, n: number) => [i.assignee ? 0 : 1, n <= start ? 1 : 0, n];
      const pick = w.items
        .map((i, n) => [i, order(i, n)] as const)
        .filter(([i]) => i.state === 'todo' && (!i.assignee || i.assignee === me.username))
        .sort((a, b) => a[1][0] - b[1][0] || a[1][1] - b[1][1] || a[1][2] - b[1][2])[0];
      if (!pick) return later(null);
      pick[0].assignee = me.username;
      return done(pick[0].id);
    },
    assign: async (id, body) => {
      const w = get(id);
      owner(w);
      if ('split' in body) {
        let readers = w.members.filter((m) => m.role === 'reader').map((m) => m.username);
        if (!readers.length) readers = w.members.map((m) => m.username);
        const open = w.items.filter((i) => i.state === 'todo' && !i.assignee);
        open.forEach((i, n) => {
          i.assignee = readers[n % readers.length];
        });
        log(w, 'split', null, { items: open.length, among: readers });
        return done({ assigned: open.length });
      }
      if (body.assignee && !w.members.some((m) => m.username === body.assignee))
        fail(400, 'Share the worklist with that person first.');
      const hit = w.items.filter((i) => i.state === 'todo' && body.sessions.includes(i.id));
      hit.forEach((i) => {
        i.assignee = body.assignee || null;
      });
      log(w, 'assigned', null, { to: body.assignee || null, items: hit.length });
      return done({ assigned: hit.length });
    },
    share: async (id, who, role) => {
      const w = get(id);
      owner(w);
      if (!/^[A-Za-z][A-Za-z0-9_.'@-]{0,63}$/.test(who)) fail(400, 'That is not a valid username.');
      if (role !== 'owner') keepOwner(w, who);
      const known = directory.find((p) => p.username === who);
      const m = w.members.find((x) => x.username === who);
      if (m) m.role = role;
      else w.members.push({ username: who, name: known ? known.name : '', role } satisfies Member);
      log(w, 'shared', null, { with: who, role });
      return done({ ok: true });
    },
    unshare: async (id, who) => {
      const w = get(id);
      if (who !== me.username) owner(w);
      keepOwner(w, who);
      w.members = w.members.filter((m) => m.username !== who);
      w.items.forEach((i) => {
        if (i.state === 'todo' && i.assignee === who) i.assignee = null;
      });
      log(w, 'unshared', null, { with: who });
      return done({ ok: true });
    },
    findPeople: async (q) => {
      const s = q.trim().toLowerCase();
      return later(
        directory
          .filter(
            (p) =>
              p.username.toLowerCase().startsWith(s) ||
              p.name
                .toLowerCase()
                .split(/\s+/)
                .some((x) => x.startsWith(s)),
          )
          .slice(0, 8),
      );
    },
  };
}

export function remoteLists(): ListStore {
  const W = '/api/worklists';
  const enc = encodeURIComponent;
  return {
    lists: async () =>
      (await getJson<{ worklists: Awaited<ReturnType<ListStore['lists']>> }>(W)).worklists,
    list: (id) => getJson(`${W}/${enc(id)}`),
    createList: (body) => send('POST', W, body),
    updateList: (id, patch) => send('PATCH', `${W}/${enc(id)}`, patch),
    deleteList: (id) => send('DELETE', `${W}/${enc(id)}`),
    addItems: (id, sessions) => send('POST', `${W}/${enc(id)}/items`, { sessions }),
    setItem: (id, sid, body) => send('PUT', `${W}/${enc(id)}/items/${enc(sid)}`, body),
    next: async (id, after) =>
      (
        await send<{ session: string | null }>('POST', `${W}/${enc(id)}/next`, {
          after: after || null,
        })
      ).session,
    assign: (id, body) => send('POST', `${W}/${enc(id)}/assign`, body),
    share: (id, who, role) => send('PUT', `${W}/${enc(id)}/members/${enc(who)}`, { role }),
    unshare: (id, who) => send('DELETE', `${W}/${enc(id)}/members/${enc(who)}`),
    findPeople: async (q) =>
      (await getJson<{ people: Person[] }>(`/api/people?q=${enc(q)}`)).people,
  };
}
