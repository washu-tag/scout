export type Tone =
  | 'indigo'
  | 'violet'
  | 'cyan'
  | 'emerald'
  | 'amber'
  | 'rose'
  | 'slate'
  | 'sky'
  | 'orange';
export type ProjectRole = 'owner' | 'member' | 'collaborator' | 'viewer' | 'none';

export interface Me {
  username: string;
  /** The XNAT login the openid plugin made from username, as XNAT's member lists name it. */
  xnatLogin?: string;
  name: string;
  xnatUrl: string;
  launchpadUrl: string;
  showDownloads: boolean;
  /** Subjects that share a label across inactive projects are one subject. */
  mergeInactiveSubjects?: boolean;
  /** Names data that isn't the site's own, such as sample data, in the top bar. */
  dataLabel?: string;
  /** Holds the legacy-xnat role, so sees links to XNAT's own pages. */
  legacyXnat?: boolean;
}

export interface Project {
  id: string;
  name: string;
  description?: string;
  role: ProjectRole;
  access?: string | null;
  pi?: string;
  /** Marked inactive in XNAT, so shown inside Inactive projects. */
  inactive?: boolean;
  /** For Inactive projects: the XNAT projects it shows. */
  parts?: { id: string; role: ProjectRole }[];
}

/** A project's sessions by XNAT session type; "other" is XNAT's other DICOM sessions. */
export interface ModalityCounts {
  MR: number;
  CT: number;
  PET: number;
  other: number;
  total: number;
}

export interface Session {
  id: string;
  label: string;
  project: string;
  subjectId: string;
  subjectLabel: string;
  date: string;
  modality: string;
  accession: string;
  type: string;
  inserted: string;
  xsiType: string;
  scanner?: string;
  /** In Inactive projects: the XNAT project and subject the session is filed under. */
  xnatProject?: string;
  xnatSubject?: string;
}

export interface Facet {
  value: string;
  count: number;
}

export type SessionSort = 'date' | 'label' | 'subject' | 'modality' | 'inserted';
export type Dir = 'asc' | 'desc';

export interface SessionQuery {
  q?: string;
  modality?: string[];
  from?: string;
  to?: string;
  sort?: SessionSort;
  dir?: Dir;
  page?: number;
  size?: number;
}

export interface SessionPage {
  total: number;
  page: number;
  size: number;
  rows: Session[];
  facets?: { modality: Facet[]; year: Facet[]; project?: Facet[] };
  /** The session types XNAT failed to search, whose sessions the page leaves out. */
  partial?: string[];
  /** When the server built the search the page reads, in milliseconds since the epoch. */
  asOf?: number;
}

export interface Subject {
  id: string;
  label: string;
  inserted?: string;
  /** How many sessions, where XNAT gives it without listing them. */
  sessions?: number;
  sex?: string;
  age?: number | null;
}

export interface SubjectQuery {
  q?: string;
  sort?: 'label' | 'inserted';
  dir?: Dir;
  page?: number;
  size?: number;
}

export interface SubjectPage {
  total: number;
  page: number;
  size: number;
  rows: Subject[];
}

/** What Find sends: at least one criterion. */
export interface FindRequest {
  projects?: string[];
  modalities?: string[];
  from?: string;
  to?: string;
  q?: string;
  accession?: 'present' | 'missing' | string;
  scan?: string[];
  scanAll?: boolean;
  addedSince?: string;
  sort?: SessionSort;
  dir?: Dir;
  size?: number;
}

export interface Found extends SessionPage {
  token: string;
  facets: { modality: Facet[]; project: Facet[]; year: Facet[] };
}

export interface Quick {
  projects: { id: string; name: string }[];
  subjects: { id: string; label: string; project: string }[];
  sessions: Session[];
  /** The session types XNAT failed to search. */
  partial?: string[];
}

export interface Scan {
  id: string;
  desc: string;
  type: string;
  quality: string;
  frames: number | null;
  modality: string;
  note: string;
  uid: string;
  // XNAT's scan type, such as xnat:mrScanData.
  xsiType?: string;
  live?: boolean;
  kind?: string;
  seed?: number;
  files?: number;
  size?: number;
}

/** One element of a DICOM header. */
export interface DicomTag {
  tag: string;
  vr: string;
  value: string;
  name: string;
  /** A sequence's items, each the elements inside it; absent where the source did not list them. */
  items?: DicomTag[][];
  /** The named fields XNAT decodes from a Siemens CSA private header. */
  fields?: DicomTag[];
}

/** A scan's DICOM files to fetch, or sample mode's synthetic ones made on demand. */
export type ImageSource = { urls: string[] } | { count: number; image: (i: number) => ArrayBuffer };

export interface Resource {
  label: string;
  format: string;
  count: number | null;
  size: number | null;
}

export interface Assessor {
  id: string;
  label: string;
  type: string;
  detail: string;
  by?: string;
  date: string;
  tone: Tone;
}

export interface Extras {
  assessors: Assessor[];
  resources: Resource[];
}

export interface ProjectPerson {
  login: string;
  name: string;
  email: string;
  role: string;
  group?: string;
  since?: string;
}

export interface AccessRequest {
  login: string;
  name: string;
  email: string;
  asked: string;
  when: string;
  note: string;
}

export interface Prearchived {
  project: string;
  name: string;
  subject: string;
  status: string;
  uploaded: string;
  scanDate: string;
  timestamp: string;
  scans: number | null;
  message: string;
  /** The prearchive folder, when it differs from the session's name. */
  folder?: string;
}

export interface FileEntry {
  name: string;
  size: number;
  path: string;
}

export interface FileText {
  text: string;
  tooLarge: boolean;
}

export interface FileGroup {
  key: string;
  kind: string;
  owner: string;
  label: string;
  base: string;
  size: number;
  files: FileEntry[];
}

export interface Filter {
  projects: string[];
  roles: string[];
  modalities: string[];
  yearFrom: number | null;
  yearTo: number | null;
  addedWithinDays: number | null;
  accession: 'with' | 'without' | null;
  /** Each a scan's type: the words typed together are all in one scan's type. */
  scanTerms: string[];
  /** A scan for every one of scanTerms, not for any one of them. */
  scanAll?: boolean;
  /** Words a session label, subject label or accession number contains. */
  q?: string;
  unmapped?: string[];
}

export interface Vocabulary {
  projects: [string, string][];
  modalities: string[];
}

export interface Interpreted {
  filter: Partial<Filter>;
  model: string | null;
}

export interface Recent {
  id: string;
  at: string;
}

/* ---------- worklists ---------- */

export type WorklistKind = 'qc' | 'annotate';
export type ItemState = 'todo' | 'done' | 'skipped';

export interface Counts {
  total: number;
  todo: number;
  done: number;
  skipped: number;
  mine: number;
}

export interface WorklistSummary {
  id: string;
  name: string;
  kind: WorklistKind;
  role: 'owner' | 'reader';
  createdBy: string;
  createdByName: string;
  created: string;
  people: number;
  counts: Counts;
}

export interface QcResult {
  verdict?: 'pass' | 'fail';
  scans?: Record<string, string>;
  note?: string;
  at?: string;
}

export type ItemResult = (QcResult & { found?: unknown }) | null;

export interface WorklistItem {
  id: string;
  project?: string;
  state: ItemState;
  assignee: string | null;
  doneBy: string | null;
  doneAt: string | null;
  result: ItemResult;
}

export interface ScanTypeCount {
  type: string;
  sessions: number;
  scans: number;
}

export interface Member {
  username: string;
  name: string;
  role: 'owner' | 'reader';
}

export interface Activity {
  actor: string;
  action: string;
  session: string | null;
  detail: Record<string, unknown> | null;
  at: string;
}

export interface Worklist {
  id: string;
  name: string;
  kind: WorklistKind;
  ask: string;
  filter: Partial<Filter>;
  createdBy: string;
  created: string;
  role: 'owner' | 'reader';
  members: Member[];
  hidden: number;
  counts: Counts;
  items: WorklistItem[];
  activity: Activity[];
}

export interface NewWorklist {
  name: string;
  kind: WorklistKind;
  ask?: string;
  filter?: Partial<Filter>;
  items: { session: string; state?: ItemState; result?: ItemResult }[];
}

export interface WorklistPatch {
  name?: string;
  kind?: WorklistKind;
}

export interface Person {
  username: string;
  /** Their XNAT account, as Me.xnatLogin. */
  login?: string;
  name: string;
  /** XNAT has answered as them, so they have an account a project owner can add. */
  xnat?: boolean;
}

/** The worklist's projects someone shared it with may not be able to open, as its owner sees. */
export interface ShareAccess {
  /** XNAT has answered as them, so a project owner can add them. */
  account: boolean;
  /** The project role that lets them do the worklist's task. */
  role: 'member' | 'collaborator';
  projects: { id: string; name: string; canAdd: boolean; owners: string[] }[];
  /** Projects whose people XNAT didn't show the owner, or past the number checked. */
  unchecked: number;
}

export interface ListStore {
  lists(): Promise<WorklistSummary[]>;
  list(id: string): Promise<Worklist>;
  createList(body: NewWorklist): Promise<{ id: string }>;
  updateList(id: string, patch: WorklistPatch): Promise<unknown>;
  deleteList(id: string): Promise<unknown>;
  addItems(id: string, sessions: string[]): Promise<{ added: number }>;
  setItem(
    id: string,
    session: string,
    body: { state: ItemState; result?: ItemResult },
  ): Promise<{ assignee: string | null; doneBy: string | null; doneAt: string | null }>;
  next(id: string, after?: string | null): Promise<string | null>;
  assign(
    id: string,
    body: { split: true } | { sessions: string[]; assignee: string | null },
  ): Promise<{ assigned: number }>;
  share(id: string, who: string, role: Member['role']): Promise<unknown>;
  shareAccess(id: string, who: string): Promise<ShareAccess>;
  unshare(id: string, who: string): Promise<unknown>;
  findPeople(q: string): Promise<Person[]>;
}

/* ---------- downloads ---------- */

export type DownloadMode = 'folder' | 'parts' | 'zip' | 'part';
export type DownloadStatus =
  | 'started'
  | 'listing'
  | 'ready'
  | 'running'
  | 'paused'
  | 'done'
  | 'cancelled'
  | 'failed';

export interface DownloadPlan {
  sessions: string[];
  scanTypes: string[];
  formats: string[];
  layout: string;
  simplified: boolean;
}

export interface DownloadProgress {
  status?: DownloadStatus;
  filesTotal?: number | null;
  filesDone?: number | null;
  bytesTotal?: number | null;
  bytesDone?: number | null;
  failed?: number | null;
}

export interface DownloadRecord extends DownloadPlan, DownloadProgress {
  id: string;
  mode: DownloadMode;
  size?: number | null;
  created: string;
  updated?: string;
}

export interface Archive {
  id: string;
  size: number;
}

/* ---------- the API every view reads through ---------- */

export interface Api extends ListStore {
  /** The address names what the page shows, so a link or a new tab opens it again. */
  routed: boolean;
  me(): Promise<Me>;
  /** With ``renew``, read from XNAT now rather than from the server's copy. */
  projects(renew?: boolean): Promise<Project[]>;
  projectCounts(): Promise<Record<string, ModalityCounts>>;
  projectSessions(project: string, query: SessionQuery): Promise<SessionPage>;
  /** The first ``limit`` sessions of a project view, in its order, by ID. */
  projectSessionIds(project: string, query: SessionQuery, limit: number): Promise<string[]>;
  projectSubjects(project: string, query: SubjectQuery): Promise<SubjectPage>;
  /** A subject's sessions, and the session types XNAT failed to search for them. */
  subjectSessions(
    project: string,
    subject: string,
  ): Promise<{ rows: Session[]; partial: string[] }>;
  /** The sessions the user can read, of those asked for; a missing one is not visible or gone. */
  lookup(ids: string[]): Promise<Session[]>;
  session(id: string): Promise<Session | null>;
  find(request: FindRequest): Promise<Found>;
  /** A page of a search Find built; an expired search fails with status 410. */
  findPage(token: string, page: number, sort: SessionSort, dir: Dir): Promise<SessionPage>;
  findIds(token: string, limit: number): Promise<string[]>;
  quick(q: string): Promise<Quick>;
  scans(session: string): Promise<Scan[]>;
  scanResources(session: string, scan: string): Promise<Resource[]>;
  dicomHeader(session: Session, scan: Scan): Promise<DicomTag[]>;
  setScanQuality(session: string, scan: string, quality: string): Promise<unknown>;
  /** Where a scan's DICOM images come from; null when it has none. */
  images(session: string, scan: Scan): Promise<ImageSource | null>;
  extras(session: string): Promise<Extras>;
  people(project: string): Promise<ProjectPerson[]>;
  requests(project: string): Promise<AccessRequest[]>;
  /** With `add`, refused for someone already in the project. */
  setMember(project: string, login: string, role: ProjectRole, add?: boolean): Promise<unknown>;
  removeMember(project: string, login: string): Promise<unknown>;
  requestAccess(project: string, role: ProjectRole, note: string): Promise<unknown>;
  answerRequest(
    project: string,
    login: string,
    approve: boolean,
    role?: ProjectRole,
  ): Promise<unknown>;
  prearchive(): Promise<Prearchived[]>;
  /** XNAT's last log entry for a waiting session: why it is in conflict or failed. */
  incomingReason(row: Prearchived): Promise<string>;
  archiveIncoming(row: Prearchived, how: { merge: boolean; subject?: string }): Promise<unknown>;
  deleteIncoming(row: Prearchived): Promise<unknown>;
  files(session: string): Promise<FileGroup[]>;
  refresh(session: string): void;
  annotated?(session: string): void;
  downloadUrl(path: string, zip?: boolean): string | null;
  /** A small file from the Files listing, decoded as UTF-8 text. */
  text(path: string): Promise<FileText>;
  prepareArchive(plan: DownloadPlan & { part?: boolean }): Promise<Archive>;
  archiveSize?(plan: DownloadPlan): Promise<{ size: number }>;
  /** Every scan type among these sessions, with how many sessions and scans hold it, and the
   session types XNAT failed to search. */
  scanTypes?(ids: string[]): Promise<{ types: ScanTypeCount[]; partial: string[] }>;
  archiveUrl(id: string, name: string): string | null;
  downloadId(): string;
  createDownload(
    plan: DownloadPlan & { mode: DownloadMode; id?: string; size?: number | null },
  ): Promise<{ id: string }>;
  getDownload(id: string): Promise<DownloadRecord>;
  listDownloads(): Promise<DownloadRecord[]>;
  updateDownload(id: string, patch: DownloadProgress): Promise<unknown>;
  recordsZips(): boolean;
  interpret(q: string): Promise<Interpreted>;
  thumb(session: string, scan: Scan): string;
  snapshot(session: string, scan: Scan): string | null;
  recent(): Recent[];
  xnatUrl(): string;
}
