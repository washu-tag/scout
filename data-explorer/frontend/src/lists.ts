/* Worklists kept on the server, and the sessions this browser opened lately. */
import { iso } from './format';
import { getJson, send } from './http';
import type { ListStore, Person, Recent, Target } from './types';

/** A launch's scans, by session, as the backend takes them. */
export const scansBySession = (targets: Target[]): Record<string, string[]> => {
  const out: Record<string, string[]> = {};
  for (const t of targets) if (t.scan !== undefined) (out[t.session] ||= []).push(t.scan);
  return out;
};

const RECENT_KEY = 'scout-data-explorer-recent';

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
    launchList: (id, targets, inputs) =>
      send('POST', `${W}/${enc(id)}/launch`, {
        sessions: targets.filter((t) => t.scan === undefined).map((t) => t.session),
        scans: scansBySession(targets),
        inputs,
      }),
  };
}
