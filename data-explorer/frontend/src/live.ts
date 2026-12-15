/* Live XNAT, read through the app's backend as the signed-in user. */
import { foldSession, inactiveParts, xnatProject } from './inactive';
import { ApiError, getJson, send, uuid } from './http';
import { readRecent, remoteLists } from './lists';
import type {
  AccessRequest,
  Api,
  Assessor,
  Command,
  CommandInput,
  CommandWrapper,
  DicomTag,
  DownloadRecord,
  FileGroup,
  FileText,
  Found,
  Interpreted,
  Me,
  ModalityCounts,
  Prearchived,
  Project,
  ProjectPerson,
  Quick,
  Resource,
  Run,
  RunDetail,
  RunLog,
  Scan,
  Session,
  SessionPage,
  SessionQuery,
  SubjectPage,
  SubjectQuery,
  LaunchTarget,
  ScanTypeCount,
} from './types';

// ROI collections, from XNAT's own viewer.
const ROI_COLLECTION = 'icr:roiCollectionData';
/** How long, in ms, a page of sessions or a session looked up is used again without asking. */
export const FRESH_MS = 30_000;
/** The most rows the server puts on one page. */
const MAX_PAGE = 100;
/** The most sessions one lookup asks about. */
export const LOOKUP_MAX = 1000;
/** The most launches one ask about their targets names. */
export const LAUNCHES_MAX = 200;

export function liveApi(): Api {
  const cache = new Map<string, Promise<unknown>>();
  const once = <T>(key: string, fn: () => Promise<T>): Promise<T> => {
    if (!cache.has(key))
      cache.set(
        key,
        fn().catch((e) => {
          cache.delete(key);
          throw e;
        }),
      );
    return cache.get(key) as Promise<T>;
  };
  const born = new Map<string, number>();
  const fresh = <T>(key: string, fn: () => Promise<T>): Promise<T> => {
    if (Date.now() - (born.get(key) ?? 0) >= FRESH_MS) {
      cache.delete(key);
      born.set(key, Date.now());
    }
    return once(key, fn);
  };
  const forget = (prefix: string) => {
    for (const k of cache.keys()) if (k.startsWith(prefix)) cache.delete(k);
  };
  // Sessions the server has just shown this user, so a lookup asks only about the others.
  const seen = new Map<string, { s: Session | null; at: number }>();
  const fold = async (list: Session[]) => {
    const parts = inactiveParts(await api.projects());
    const now = Date.now();
    const out = list.map((s) => foldSession(s, parts, !!me?.mergeInactiveSubjects));
    for (const s of out) seen.set(s.id, { s, at: now });
    return out;
  };
  const query = (o: Record<string, string | number | string[] | undefined>) => {
    const q = new URLSearchParams();
    for (const [k, v] of Object.entries(o))
      if (Array.isArray(v)) v.forEach((x) => q.append(k, x));
      else if (k === 'page' && typeof v === 'number')
        q.set(k, String(Math.max(1, Math.trunc(v) || 1)));
      else if (k === 'size' && typeof v === 'number')
        q.set(k, String(Math.min(MAX_PAGE, Math.max(1, Math.trunc(v) || 1))));
      else if (v !== undefined && v !== '') q.set(k, String(v));
    const t = q.toString();
    return t ? '?' + t : '';
  };
  const sessionPage = async (url: string): Promise<SessionPage> => {
    const page = await getJson<SessionPage>(url);
    return { ...page, rows: await fold(page.rows || []) };
  };
  const changed = <T>(pid: string, done: Promise<T>) =>
    done.then((v) => {
      cache.delete('people:' + pid);
      return v;
    });
  const incoming = (x: Prearchived) =>
    `/api/incoming/${enc(x.project)}/${enc(x.timestamp)}/${enc(x.folder || x.name)}`;
  const waiting = <T>(done: Promise<T>) =>
    done.then((v) => {
      cache.delete('prearc');
      forget('ps:');
      forget('subj');
      return v;
    });
  const qs = (o: Record<string, string>) => new URLSearchParams(o).toString();
  const enc = encodeURIComponent;
  let me: Me | null = null;

  const api: Api = {
    ...remoteLists(),
    routed: true,
    me: () => once('me', async () => (me = await getJson<Me>('/api/me'))),
    projects: (renew) => {
      if (renew) cache.delete('projects');
      return fresh('projects', async () => {
        const read = await getJson<{ projects: Project[] }>(
          `/api/projects${renew ? '?fresh=true' : ''}`,
        );
        return read.projects;
      });
    },
    projectCounts: () =>
      fresh('counts', async () => {
        const { counts } = await getJson<{ counts: Record<string, ModalityCounts> }>(
          '/api/projects/counts',
        );
        return counts;
      }),
    projectSessions: (pid, q: SessionQuery) => {
      const url = `/api/projects/${enc(pid)}/sessions${query({ ...q })}`;
      return fresh('ps:' + url, () => sessionPage(url));
    },
    projectSessionIds: async (pid, q, limit) => {
      const { q: text, modality, from, to, sort, dir } = q;
      const url = `/api/projects/${enc(pid)}/sessions/ids${query({ q: text, modality, from, to, sort, dir, limit })}`;
      return (await getJson<{ ids: string[] }>(url)).ids;
    },
    projectSubjects: (pid, q: SubjectQuery) => {
      const url = `/api/projects/${enc(pid)}/subjects${query({ ...q })}`;
      return fresh('subjp:' + url, () => getJson<SubjectPage>(url));
    },
    subjectSessions: (pid, sid) =>
      fresh(`subjs:${pid}/${sid}`, async () => {
        const { rows, partial } = await getJson<{ rows: Session[]; partial?: string[] }>(
          `/api/projects/${enc(pid)}/subjects/${enc(sid)}/sessions`,
        );
        return { rows: await fold(rows || []), partial: partial || [] };
      }),
    lookup: async (ids) => {
      const now = Date.now();
      const want = [...new Set(ids)].filter((id) => {
        const k = seen.get(id);
        return !k || now - k.at >= FRESH_MS;
      });
      for (let i = 0; i < want.length; i += LOOKUP_MAX) {
        const chunk = want.slice(i, i + LOOKUP_MAX);
        const { sessions } = await send<{ sessions: Session[] }>('POST', '/api/sessions/lookup', {
          ids: chunk,
        });
        const found = new Set((await fold(sessions || [])).map((s) => s.id));
        for (const id of chunk) if (!found.has(id)) seen.set(id, { s: null, at: Date.now() });
      }
      return ids.map((id) => seen.get(id)?.s).filter((s): s is Session => !!s);
    },
    session: async (id) => {
      const k = seen.get(id);
      if (k && Date.now() - k.at < FRESH_MS) return k.s;
      try {
        return (await fold([await getJson<Session>(`/api/sessions/${enc(id)}`)]))[0];
      } catch (e) {
        if (e instanceof ApiError && e.status === 404) {
          seen.set(id, { s: null, at: Date.now() });
          return null;
        }
        throw e;
      }
    },
    find: async (body) => {
      const found = await send<Found>('POST', '/api/find', body);
      return { ...found, rows: await fold(found.rows || []) };
    },
    findPage: (token, page, sort, dir) =>
      sessionPage(`/api/find/${enc(token)}${query({ page, sort, dir })}`),
    findIds: async (token, limit) =>
      (await getJson<{ ids: string[] }>(`/api/find/${enc(token)}/ids?limit=${limit}`)).ids,
    quick: (q) =>
      fresh('quick:' + q, async () => {
        const r = await getJson<Quick>(`/api/quick?q=${enc(q)}`);
        return { ...r, sessions: await fold(r.sessions || []) };
      }),
    scans: (eid) =>
      fresh('scans:' + eid, async () =>
        (await getJson<{ scans: Scan[] }>(`/api/sessions/${enc(eid)}/scans`)).scans.map((s) => ({
          ...s,
          live: true,
        })),
      ),
    scanResources: (eid, sid) =>
      once(
        `res:${eid}:${sid}`,
        async () =>
          (
            await getJson<{ resources: Resource[] }>(
              `/api/sessions/${enc(eid)}/scans/${enc(sid)}/resources`,
            )
          ).resources,
      ),
    dicomHeader: (s, scan) =>
      once(
        `dicom:${s.id}:${scan.id}`,
        async () =>
          (
            await getJson<{ tags: DicomTag[] }>(
              `/api/sessions/${enc(s.id)}/scans/${enc(scan.id)}/dicom?${qs({ project: xnatProject(s) })}`,
            )
          ).tags,
      ),
    setScanQuality: (eid, sid, quality) =>
      send('PUT', `/api/scans/${enc(eid)}/${enc(sid)}/quality`, { quality }),
    images: (eid, scan) =>
      once(`images:${eid}:${scan.id}`, async () => {
        const { urls } = await getJson<{ urls: string[] }>(
          `/api/sessions/${enc(eid)}/scans/${enc(scan.id)}/images`,
        );
        return urls.length ? { urls } : null;
      }),
    extras: (eid) =>
      fresh('extras:' + eid, async () => {
        const x = await getJson<{ assessors: Omit<Assessor, 'tone'>[]; resources: Resource[] }>(
          `/api/sessions/${enc(eid)}/extras`,
        );
        return {
          assessors: x.assessors.map((a) => ({
            ...a,
            tone: a.detail === ROI_COLLECTION ? 'rose' : 'emerald',
          })),
          resources: x.resources,
        };
      }),
    people: (pid) =>
      fresh(
        'people:' + pid,
        async () =>
          (await getJson<{ people: ProjectPerson[] }>(`/api/projects/${enc(pid)}/people`)).people,
      ),
    requests: async (pid) =>
      (
        await getJson<{
          requests: {
            username: string;
            name: string;
            role: string;
            note: string;
            askedAt: string;
          }[];
        }>(`/api/projects/${enc(pid)}/access`)
      ).requests.map(
        (r): AccessRequest => ({
          login: r.username,
          name: r.name,
          email: '',
          asked: r.role,
          when: r.askedAt,
          note: r.note,
        }),
      ),
    setMember: (pid, login, role) =>
      changed(pid, send('PUT', `/api/projects/${enc(pid)}/members/${enc(login)}`, { role })),
    removeMember: (pid, login) =>
      changed(pid, send('DELETE', `/api/projects/${enc(pid)}/members/${enc(login)}`)),
    requestAccess: (pid, role, note) =>
      send('POST', `/api/projects/${enc(pid)}/access`, { role, note }),
    answerRequest: (pid, login, approve, role) =>
      changed(
        pid,
        send('POST', `/api/projects/${enc(pid)}/access/${enc(login)}`, { approve, role }),
      ),
    prearchive: () =>
      fresh('prearc', async () =>
        (
          await getJson<{ sessions: Omit<Prearchived, 'scans' | 'message'>[] }>('/api/incoming')
        ).sessions.map((x): Prearchived => ({ ...x, scans: null, message: '' })),
      ),
    incomingReason: async (x) => (await getJson<{ reason: string }>(`${incoming(x)}/log`)).reason,
    archiveIncoming: (x, { merge, subject }) =>
      waiting(send('POST', `${incoming(x)}/archive`, { merge, subject: subject || null })),
    deleteIncoming: (x) => waiting(send('DELETE', incoming(x))),
    files: (eid) =>
      fresh(
        'files:' + eid,
        async () =>
          (await getJson<{ groups: FileGroup[] }>(`/api/sessions/${enc(eid)}/files`)).groups,
      ),
    refresh: (eid) => {
      for (const k of ['files:', 'extras:', 'scans:']) cache.delete(k + eid);
      for (const k of ['res:', 'images:', 'dicom:']) forget(`${k}${eid}:`);
    },
    commands: (project, xsiType) =>
      once(
        `cmd:${project}:${xsiType}`,
        async () =>
          (
            await getJson<{ commands: Command[] }>(
              `/api/process/commands?${qs({ project, xsiType })}`,
            )
          ).commands,
      ),
    commandInputs: (project, wrapperId, root, session, scan) =>
      fresh(`inputs:${project}:${wrapperId}:${session}:${scan ?? ''}`, async () => {
        const q = { project, wrapperId: String(wrapperId), root, session };
        return (
          await getJson<{ inputs: CommandInput[] }>(
            `/api/process/inputs?${qs(scan === undefined ? q : { ...q, scan })}`,
          )
        ).inputs;
      }),
    runs: async (project) =>
      (await getJson<{ runs: Run[] }>(`/api/process/runs?${qs({ project })}`)).runs,
    allRuns: (mine) => getJson(`/api/process/runs?${qs({ mine: String(mine) })}`),
    launchTargets: async (launches, mine = true, sessions) => {
      const out: LaunchTarget[] = [];
      for (let i = 0; i < launches.length; i += LAUNCHES_MAX)
        for (let j = 0; j < (sessions?.length ?? 1); j += LOOKUP_MAX) {
          const body = {
            launches: launches.slice(i, i + LAUNCHES_MAX),
            ...(sessions ? { sessions: sessions.slice(j, j + LOOKUP_MAX) } : {}),
            mine,
          };
          out.push(
            ...(await send<{ targets: LaunchTarget[] }>('POST', '/api/process/launches', body))
              .targets,
          );
        }
      return out;
    },
    notifyRuns: () => send('POST', '/api/process/notify', {}),
    commandWrappers: (commandId) =>
      once(
        `wrappers:${commandId}`,
        async () =>
          (await getJson<{ wrappers: CommandWrapper[] }>(`/api/process/commands/${commandId}`))
            .wrappers,
      ),
    runDetail: (id) => getJson<RunDetail>(`/api/process/runs/${enc(String(id))}`),
    runLog: (id, file, since) =>
      getJson<RunLog>(
        `/api/process/runs/${enc(String(id))}/log/${file}${since ? `?${qs({ since })}` : ''}`,
      ),
    kill: (project, id) => send('POST', `/api/process/runs/${enc(String(id))}/kill`, { project }),
    saveCommandDefaults: async (project, wrapperId, inputs) => {
      await send('PUT', `/api/process/settings/${enc(project)}/${wrapperId}/defaults`, { inputs });
      forget(`inputs:${project}:`);
    },
    launch: (wrapperId, root, targets, inputs) =>
      send('POST', '/api/process/launch', {
        wrapperId,
        root,
        sessions: targets.filter((t) => t.scan === undefined).map((t) => t.session),
        scans: targets.filter((t) => t.scan !== undefined),
        inputs: inputs || {},
      }),
    downloadUrl: (path, zip) => `/api/download${path}${zip ? '?format=zip' : ''}`,
    text: (path) => getJson<FileText>(`/api/text${path}`),
    prepareArchive: (body) => send('POST', '/api/archive/prepare', body),
    // The page names a download before saving it, so the tab can open within the click.
    downloadId: () => uuid(),
    createDownload: (plan) => send('POST', '/api/downloads', plan),
    listDownloads: async () =>
      (await getJson<{ downloads: DownloadRecord[] }>('/api/downloads')).downloads,
    scanTypes: async (ids) => {
      const counts = new Map<string, ScanTypeCount>();
      const partial = new Set<string>();
      for (let i = 0; i < ids.length; i += LOOKUP_MAX) {
        const r = await send<{ types: ScanTypeCount[]; partial: string[] }>(
          'POST',
          '/api/sessions/scan-types',
          { ids: ids.slice(i, i + LOOKUP_MAX) },
        );
        r.partial.forEach((t) => partial.add(t));
        for (const t of r.types) {
          const was = counts.get(t.type);
          counts.set(t.type, {
            type: t.type,
            sessions: (was?.sessions || 0) + t.sessions,
            scans: (was?.scans || 0) + t.scans,
          });
        }
      }
      return { types: [...counts.values()], partial: [...partial] };
    },
    updateDownload: (id, patch) =>
      send('PATCH', `/api/downloads/${enc(id)}`, patch, { quiet: true }),
    archiveSize: (plan) => send('POST', '/api/archive/size', plan),
    recordsZips: () => false,
    // The tab can ask before the page that opened it has finished saving the plan.
    getDownload: async (id) => {
      for (let i = 0; ; i++) {
        try {
          return await getJson<DownloadRecord>(`/api/downloads/${enc(id)}`);
        } catch (e) {
          if (!(e instanceof ApiError) || e.status !== 404 || i >= 10) throw e;
          await new Promise((r) => setTimeout(r, 800));
        }
      }
    },
    archiveUrl: (id, name) => `/api/archive/${enc(id)}?name=${enc(name)}`,
    interpret: (q) => getJson<Interpreted>(`/api/find/interpret?q=${enc(q)}`),
    thumb: (eid, scan) => `/api/sessions/${enc(eid)}/scans/${enc(scan.id)}/thumbnail`,
    recent: () => readRecent(),
    xnatUrl: () => me?.xnatUrl || '',
  };
  return api;
}
