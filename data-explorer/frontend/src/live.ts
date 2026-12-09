/* Live XNAT, read through the app's own proxy as the signed-in user. */
import { vocabulary, parseAsk } from './filters';
import { INACTIVE, foldInactive, xnatProject } from './inactive';
import { summarize } from './format';
import { ApiError, getJson, send, uuid } from './http';
import { LIST_CALLS, localDownload, localLists, readRecent, remoteLists } from './lists';
import type {
  AccessRequest,
  Api,
  Command,
  DicomTag,
  DownloadRecord,
  FileGroup,
  FileText,
  Interpreted,
  ListStore,
  Me,
  Prearchived,
  Project,
  ProjectPerson,
  Resource,
  Run,
  Scan,
  Session,
  Subject,
} from './types';

// XNAT's own project groups; a site's custom group shows as its name, with viewing rights.
const PROJECT_GROUPS = ['owner', 'member', 'collaborator'] as const;
// Annotations made in XNAT's viewer.
const ROI_COLLECTION = 'icr:roiCollectionData';
/** How long, in ms, pages show the session index before the next page reads it again; the server
    keeps its copy as long. */
export const INDEX_TTL = 60_000;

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
  let indexAt = 0;
  let freshQuery = '';
  const indexed = <T>(key: string, fn: () => Promise<T>): Promise<T> => {
    if (Date.now() - indexAt >= INDEX_TTL) {
      indexAt = Date.now();
      for (const k of cache.keys())
        if (k === 'projects' || k === 'index' || k.startsWith('subj:')) cache.delete(k);
    }
    return once(key, fn);
  };
  // The server may answer with a copy it built earlier; date ours from when it was built.
  const builtAgo = (seconds: number | undefined) => {
    indexAt = Math.min(indexAt, Date.now() - (seconds || 0) * 1000);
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
      indexAt = 0;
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
    projects: () =>
      indexed('projects', async () => {
        const read = await getJson<{ projects: Project[]; age?: number }>(
          `/api/projects${freshQuery}`,
        );
        builtAgo(read.age);
        return read.projects.map((p) => ({
          ...p,
          subjects: null,
          sessions: null,
          months: null,
          modalities: [],
          lastAdded: null,
        }));
      }),
    index: (fresh?: boolean) => {
      if (fresh) {
        indexAt = 0;
        freshQuery = '?fresh=true';
      }
      return indexed('index', async () => {
        const projectsRead = api.projects();
        const sessionsRead = getJson<{ fields: (keyof Session)[]; rows: string[][]; age?: number }>(
          `/api/sessions${freshQuery}`,
        );
        freshQuery = '';
        const [projects, idx] = await Promise.all([projectsRead, sessionsRead]);
        builtAgo(idx.age);
        const read = idx.rows.map((r) => {
          const s = {} as Session;
          idx.fields.forEach((f, i) => {
            s[f] = r[i];
          });
          return s;
        });
        const { projects: shown, sessions } = foldInactive(
          projects,
          read,
          !!me?.mergeInactiveSubjects,
        );
        const byProject: Record<string, Session[]> = {};
        for (const s of sessions) (byProject[s.project] = byProject[s.project] || []).push(s);
        const list = shown.map((p) => {
          const ss = byProject[p.id] || [];
          if (p.role === 'none') return p;
          return ss.length
            ? { ...p, ...summarize(ss, new Set(ss.map((s) => s.subjectId)).size) }
            : { ...p, subjects: 0, sessions: 0, months: new Array(12).fill(0) };
        });
        return { projects: list, sessions };
      });
    },
    subjects: (pid) =>
      indexed('subj:' + pid, async () => {
        const [{ sessions }, subj] = await Promise.all([
          api.index(),
          pid === INACTIVE
            ? Promise.resolve([])
            : xnat(`/data/projects/${enc(pid)}/subjects`, { columns: 'ID,label,gender,age,yob' }),
        ]);
        const mine = sessions
          .filter((s) => s.project === pid)
          .sort((a, b) => (b.date || '').localeCompare(a.date || ''));
        const map = new Map<string, Subject>(
          subj.map((x) => [
            x.ID!,
            {
              id: x.ID!,
              label: x.label || '',
              sex: (x.gender || '').charAt(0).toUpperCase(),
              age: x.age ? +x.age : null,
              yob: x.yob || null,
              sessions: [],
            },
          ]),
        );
        for (const s of mine) {
          if (!map.has(s.subjectId))
            map.set(s.subjectId, { id: s.subjectId, label: s.subjectLabel, sessions: [] });
          const x = map.get(s.subjectId)!;
          x.sessions.push(s.id);
          if (s.xnatProject && !x.projects?.includes(s.xnatProject))
            x.projects = [...(x.projects || []), s.xnatProject];
        }
        return [...map.values()];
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
        const s = (await api.index()).sessions.find((x) => x.id === eid);
        if (!s || !s.accession) return null;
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
    runs: async (project) =>
      (await getJson<{ runs: Run[] }>(`/api/process/runs?${qs({ project })}`)).runs,
    launch: (wrapperId, root, sessions) =>
      send('POST', '/api/process/launch', { wrapperId, root, sessions }),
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
          return { filter: parseAsk(q, vocabulary(await api.index())), model: null };
        throw e;
      }
    },
    scanMatches: async (terms) => {
      const params = new URLSearchParams(terms.map((t) => ['term', t]));
      return new Set((await getJson<{ sessions: string[] }>(`/api/find/scans?${params}`)).sessions);
    },
    thumb: (eid, scan) => `/api/xnat/xapi/experiments/${eid}/scan/${enc(scan.id)}/thumbnail`,
    montage: (eid, scan) => `/api/xnat/xapi/experiments/${eid}/scan/${enc(scan.id)}/snapshot/4X4`,
    recent: () => readRecent(),
    xnatUrl: () => me?.xnatUrl || '',
  };
  return api;
}
