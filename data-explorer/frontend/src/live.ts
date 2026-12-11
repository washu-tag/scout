/* Live XNAT, read through the app's own proxy as the signed-in user. */
import { vocabulary, parseAsk } from './filters';
import { INACTIVE, foldInactive, foldSession, inactiveParts, xnatProject } from './inactive';
import { ApiError, getJson, send, uuid } from './http';
import { LIST_CALLS, localDownload, localLists, readRecent, remoteLists } from './lists';
import type {
  AccessRequest,
  Api,
  Command,
  CommandInput,
  DicomTag,
  DownloadRecord,
  FileGroup,
  FileText,
  Found,
  Interpreted,
  ListStore,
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
  Subject,
  SubjectPage,
  SubjectQuery,
} from './types';

// XNAT's own project groups; a site's custom group shows as its name, with viewing rights.
const PROJECT_GROUPS = ['owner', 'member', 'collaborator'] as const;
// Annotations made in XNAT's viewer.
const ROI_COLLECTION = 'icr:roiCollectionData';
/** How long, in ms, a page of sessions or a session looked up is used again without asking. */
export const FRESH_MS = 30_000;
/** The most sessions one lookup asks about. */
export const LOOKUP_MAX = 1000;

type Row = Record<string, string | undefined>;

const rows = (data: unknown): Row[] => {
  const result = (data as { ResultSet?: { Result?: unknown } } | null)?.ResultSet?.Result;
  return Array.isArray(result) ? result : [];
};
const xnat = (path: string, params?: Record<string, string>) =>
  getJson(`/api/xnat${path}${params ? '?' + new URLSearchParams(params) : ''}`).then(rows);

const resource = (x: Row): Resource => ({
  label: x.label || 'Files',
  format: x.format || '',
  count: x.file_count != null ? +x.file_count : null,
  size: x.file_size != null ? +x.file_size : null,
});

const DICOM_TAG = /^\([0-9A-F]{4},[0-9A-F]{4}\)$/i;

// A textarea's content is text only, so this decodes character references and never builds markup.
const unescapeHtml = (s: string) => {
  if (!s.includes('&')) return s;
  const text = document.createElement('textarea');
  text.innerHTML = s;
  return text.value;
};

/** XNAT's dicomdump rows, which go one sequence deep: the sequence's own row, tag2 repeating tag1,
    opens each of its items, and the item's elements follow with the sequence in tag1. A sequence
    inside an item comes as one row without its items. A Siemens CSA header's fields carry the
    field name in tag2. Values and descriptions arrive HTML-escaped. */
export function dicomTags(list: Row[]): DicomTag[] {
  const tags: DicomTag[] = [];
  const parents = new Map<string, DicomTag>();
  for (const x of list) {
    const tag1 = x.tag1 || '';
    const tag2 = x.tag2 || '';
    const el: DicomTag = {
      tag: tag2 || tag1,
      vr: x.vr || '',
      value: unescapeHtml(x.value || ''),
      name: unescapeHtml(x.desc || ''),
    };
    if (!tag2) {
      tags.push(el.vr === 'SQ' ? { ...el, items: [] } : el);
      continue;
    }
    const csa = !DICOM_TAG.test(tag2);
    let parent = parents.get(tag1);
    if (!parent) {
      parent = csa
        ? { tag: tag1, vr: '', value: '', name: el.name, fields: [] }
        : { ...el, items: [] };
      parents.set(tag1, parent);
      tags.push(parent);
    }
    if (csa) parent.fields!.push({ ...el, tag: '', name: tag2 });
    else if (tag2 === tag1) parent.items!.push([]);
    else parent.items!.at(-1)!.push(el);
  }
  return tags;
}

const KIND_RANK: Record<string, number> = { scan: 0, session: 1, reconstruction: 2, assessor: 3 };

/** XNAT's all-files listing, grouped by the resource each file belongs to. */
export function groupFiles(list: Row[]): FileGroup[] {
  const groups = new Map<string, FileGroup>();
  for (const f of list) {
    const uri = String(f.URI || '');
    const m = uri.match(
      /\/experiments\/[^/]+\/(?:(scans|assessors|reconstructions)\/([^/]+)\/(?:(?:in|out)\/)?)?resources\/([^/]+)\/files\/(.+)$/,
    );
    if (!m) continue;
    const base =
      '/data' +
      uri.slice(uri.indexOf('/experiments/'), uri.lastIndexOf('/files/', uri.length - m[4].length));
    if (!groups.has(base))
      groups.set(base, {
        key: base,
        kind: m[1] ? m[1].replace(/s$/, '') : 'session',
        owner: m[2] ? decodeURIComponent(m[2]) : '',
        label: f.collection || decodeURIComponent(m[3]),
        base,
        size: 0,
        files: [],
      });
    const g = groups.get(base)!;
    const size = Number(f.Size) || 0;
    g.files.push({ name: decodeURIComponent(m[4]), size, path: `${base}/files/${m[4]}` });
    g.size += size;
  }
  return [...groups.values()].sort(
    (a, b) =>
      KIND_RANK[a.kind] - KIND_RANK[b.kind] ||
      (parseFloat(a.owner) || 0) - (parseFloat(b.owner) || 0) ||
      a.owner.localeCompare(b.owner) ||
      a.label.localeCompare(b.label),
  );
}

interface ReportRow {
  report_text?: string;
  report_section_findings?: string;
  report_section_impression?: string;
}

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
  const shared = () => !!me?.sharedWorklists;

  const remote = remoteLists();
  let local: ListStore | null = null;
  const store = () =>
    shared()
      ? remote
      : (local = local || localLists(me || { username: 'you', name: 'You' }, [], null));
  const lists = Object.fromEntries(
    LIST_CALLS.map((k) => [
      k,
      (...a: unknown[]) => (store()[k] as (...b: unknown[]) => unknown)(...a),
    ]),
  ) as unknown as ListStore;

  const api: Api = {
    ...lists,
    mode: 'live',
    me: () => once('me', async () => (me = await getJson<Me>('/api/me'))),
    projects: (renew) => {
      if (renew) cache.delete('projects');
      return fresh('projects', async () => {
        const read = await getJson<{ projects: Project[] }>(
          `/api/projects${renew ? '?fresh=true' : ''}`,
        );
        return foldInactive(read.projects, []).projects;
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
      return fresh('subjp:' + url, async () => {
        const page = await getJson<SubjectPage>(url);
        if (pid !== INACTIVE || !me?.mergeInactiveSubjects) return page;
        const rows = new Map<string, Subject>();
        for (const s of page.rows) {
          const id = 'label:' + s.label;
          if (!rows.has(id)) rows.set(id, { ...s, id });
        }
        return { ...page, rows: [...rows.values()] };
      });
    },
    subjectSessions: (pid, sid) =>
      fresh(`subjs:${pid}/${sid}`, async () => {
        const { rows } = await getJson<{ rows: Session[] }>(
          `/api/projects/${enc(pid)}/subjects/${enc(sid)}/sessions`,
        );
        return fold(rows || []);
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
      once('scans:' + eid, async () => {
        let list: Row[];
        try {
          list = await xnat(`/data/experiments/${eid}/scans`, {
            columns: 'ID,type,series_description,quality,frames,modality,note,UID,xsiType',
          });
        } catch {
          list = await xnat(`/data/experiments/${eid}/scans`);
        }
        return list
          .map(
            (x): Scan => ({
              id: x.ID!,
              desc: x.series_description || x.type || `Scan ${x.ID}`,
              type: x.type || '',
              quality: x.quality || '',
              frames: x.frames ? +x.frames : null,
              modality: x.modality || '',
              note: x.note || '',
              uid: x.UID || '',
              xsiType: x.xsiType || '',
              live: true,
            }),
          )
          .sort((a, b) => (parseFloat(a.id) || 0) - (parseFloat(b.id) || 0));
      }),
    scanResources: (eid, sid) =>
      once(`res:${eid}:${sid}`, async () =>
        (await xnat(`/data/experiments/${eid}/scans/${enc(sid)}/resources`)).map(resource),
      ),
    dicomHeader: (s, scan) =>
      once(`dicom:${s.id}:${scan.id}`, async () =>
        dicomTags(
          await xnat('/data/services/dicomdump', {
            src: `/archive/projects/${xnatProject(s)}/experiments/${s.id}/scans/${scan.id}`,
          }),
        ),
      ),
    setScanQuality: (eid, sid, quality) =>
      send('PUT', `/api/scans/${enc(eid)}/${enc(sid)}/quality`, { quality }),
    prepareViewer: (s) => send('POST', `/api/viewer/${enc(s.id)}`, {}),
    extras: (eid) =>
      once('extras:' + eid, async () => {
        const [assessors, resources] = await Promise.all([
          xnat(`/data/experiments/${eid}/assessors`).catch(() => [] as Row[]),
          xnat(`/data/experiments/${eid}/resources`).catch(() => [] as Row[]),
        ]);
        return {
          assessors: assessors.map((a) => ({
            id: a.ID!,
            label: a.label || '',
            type: (a.xsiType || '')
              .replace(/^\w+:/, '')
              .replace(/Data$/, '')
              .replace(/([a-z])([A-Z])/g, '$1 $2'),
            detail: a.xsiType || '',
            date: a.date || a.insert_date || '',
            tone: a.xsiType === ROI_COLLECTION ? 'rose' : 'emerald',
            roi: a.xsiType === ROI_COLLECTION,
          })),
          resources: resources.map(resource),
        };
      }),
    people: (pid) =>
      once('people:' + pid, async () =>
        (await xnat(`/data/projects/${enc(pid)}/users`)).map(
          (u): ProjectPerson => ({
            login: u.login || '',
            name: [u.firstname, u.lastname].filter(Boolean).join(' ') || u.login || '',
            email: u.email || '',
            role: PROJECT_GROUPS.find((g) => u.GROUP_ID === `${pid}_${g}`) || 'viewer',
            group: u.displayname,
          }),
        ),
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
      once('prearc', async () =>
        (await xnat('/data/prearchive/projects')).map(
          (x): Prearchived => ({
            project: x.project || '',
            name: x.name || '',
            subject: x.subject || '',
            status: String(x.status || '').replace(/^_/, ''),
            uploaded: x.uploaded || x.lastmod || '',
            scanDate: x.scan_date || '',
            timestamp: x.timestamp || '',
            scans: null,
            message: '',
            folder: (x.url || '').split('/').pop() || x.folderName || x.name || '',
          }),
        ),
      ),
    incomingReason: async (x) => {
      const logs = await xnat(
        `/data/prearchive/projects/${enc(x.project)}/${enc(x.timestamp)}/${enc(x.folder || x.name)}/logs`,
      );
      const last = logs
        .sort((a, b) => String(a.date || '').localeCompare(String(b.date || '')))
        .pop();
      return String(last?.entry || '').trim();
    },
    archiveIncoming: (x, { merge, subject }) =>
      waiting(send('POST', `${incoming(x)}/archive`, { merge, subject: subject || null })),
    deleteIncoming: (x) => waiting(send('DELETE', incoming(x))),
    report: (eid) =>
      once('report:' + eid, async () => {
        let body: { report?: ReportRow | null };
        try {
          body = await getJson(`/api/report?session=${enc(eid)}`);
        } catch (e) {
          if (e instanceof ApiError && e.status === 404) return null;
          throw e;
        }
        const r = body && body.report;
        if (!r) return null;
        return {
          text: r.report_text || '',
          findings: r.report_section_findings || '',
          impression: r.report_section_impression || '',
        };
      }),
    files: (eid) =>
      once('files:' + eid, async () =>
        groupFiles(await xnat(`/data/experiments/${eid}/files`, { all: 'true' })),
      ),
    refresh: (eid) => ['files:', 'extras:', 'scans:'].forEach((k) => cache.delete(k + eid)),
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
    commandWrappers: (commandId) =>
      once(
        `wrappers:${commandId}`,
        async () =>
          (
            await getJson<{ wrappers: { wrapperId: number; name: string; label: string }[] }>(
              `/api/process/commands/${commandId}`,
            )
          ).wrappers,
      ),
    runDetail: (id) => getJson<RunDetail>(`/api/process/runs/${enc(String(id))}`),
    runLog: (id, file, since) =>
      getJson<RunLog>(
        `/api/process/runs/${enc(String(id))}/log/${file}${since ? `?${qs({ since })}` : ''}`,
      ),
    kill: (project, id) => send('POST', `/api/process/runs/${enc(String(id))}/kill`, { project }),
    setCommandEnabled: async (project, wrapperId, enabled) => {
      await send('PUT', `/api/process/settings/${enc(project)}/${wrapperId}/enabled`, { enabled });
      forget(`cmd:${project}:`);
    },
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
    listsWhere: () => (shared() ? 'server' : 'browser'),
    downloadUrl: (path, zip) => `/api/download${path}${zip ? '?format=zip' : ''}`,
    text: (path) => getJson<FileText>(`/api/text${path}`),
    prepareArchive: (body) => send('POST', '/api/archive/prepare', body),
    // The page names a download before saving it, so the tab can open within the click.
    downloadId: () => (shared() ? uuid() : 'local-' + uuid()),
    createDownload: (plan) =>
      shared() ? send('POST', '/api/downloads', plan) : localDownload.create(plan),
    listDownloads: async () =>
      shared()
        ? (await getJson<{ downloads: DownloadRecord[] }>('/api/downloads')).downloads
        : localDownload.list(),
    updateDownload: (id, patch) =>
      id.startsWith('local-')
        ? localDownload.update(id, patch)
        : send('PATCH', `/api/downloads/${enc(id)}`, patch),
    archiveSize: (plan) => send('POST', '/api/archive/size', plan),
    recordsZips: () => !shared(),
    // The tab can ask before the page that opened it has finished saving the plan.
    getDownload: async (id) => {
      if (id.startsWith('local-')) return localDownload.get(id);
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
    interpret: async (q) => {
      try {
        return await getJson<Interpreted>(`/api/find/interpret?q=${enc(q)}`);
      } catch (e) {
        if (e instanceof ApiError && e.status === 404)
          return { filter: parseAsk(q, vocabulary(await api.projects())), model: null };
        throw e;
      }
    },
    thumb: (eid, scan) => `/api/xnat/xapi/experiments/${eid}/scan/${enc(scan.id)}/thumbnail`,
    montage: (eid, scan) => `/api/xnat/xapi/experiments/${eid}/scan/${enc(scan.id)}/snapshot/4X4`,
    recent: () => readRecent(),
    xnatUrl: () => me?.xnatUrl || '',
  };
  return api;
}
