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
  canLaunch: boolean;
  showDownloads: boolean;
  /** The launchpad's bell takes this app's notices. */
  notices?: boolean;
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

export interface Command {
  wrapperId: number;
  /** The command the wrapper belongs to, where XNAT says. */
  commandId?: number | null;
  name: string;
  label: string;
  description: string;
  image: string;
  root: string;
}

/** One of a command's wrappers: its names and the XNAT types it runs on. */
export interface CommandWrapper {
  wrapperId: number;
  name: string;
  label: string;
  contexts?: string[];
}

/** An input a user may set on a command. A password's value is never read back. */
export interface CommandInput {
  name: string;
  label: string;
  description: string;
  type: 'text' | 'password' | 'boolean' | 'select-one' | 'select-many' | 'other';
  required: boolean;
  advanced: boolean;
  options: string[];
  default: string;
  hasDefault: boolean;
}

/** Input values by name, as Container Service takes them. */
export type InputValues = Record<string, string>;

/** What a command runs on: a session, or one of its scans. */
export type CommandLevel = 'session' | 'scan';
/** Where one run goes: a session, or a scan in it. */
export interface Target {
  session: string;
  scan?: string;
}

export interface Run {
  id: number | string;
  session: string;
  /** Over or not, as the server reads the status; a status it doesn't know is not over. */
  phase: 'live' | 'final';
  /** How a run that is over ended. */
  outcome: 'complete' | 'cancelled' | 'failed' | null;
  /** The scan a scan command ran on. */
  scan?: string | null;
  wrapperId: number;
  at: number | string;
  status: string;
  /** Who launched it. */
  user?: string;
  /** When XNAT made it, soon after the launch that queued it. */
  launched?: number | string | null;
  /** Container Service's ID for the launch that queued it, shared by that launch's runs. */
  launch?: string;
  /** On the Runs page: the launch from Data Explorer its bulk launch was made in, if any. */
  madeIn?: string;
  commandId?: number | null;
  /** The command input it ran on, as session or scan. */
  root?: string;
  image?: string;
  /** Container Service's backend for the run, such as kubernetes. */
  backend?: string;
  /** The run's XNAT workflow. */
  workflow?: string;
}

/** Part of a run's log: all of it when ``whole``, else what came after the last poll. */
export interface RunLog {
  text: string;
  /** Where to poll from next; null once the run is over. */
  since: string | null;
  done: boolean;
  whole: boolean;
  tooLarge: boolean;
}
export type LogFile = 'stdout' | 'stderr';

/** What a run ran with and made, as XNAT shows it to the reader: to anyone but its launcher and
    the project's owners, XNAT gives the status alone (``redacted``). */
export interface RunDetail {
  id: Run['id'];
  status: string;
  at: number | string | null;
  user: string;
  image: string;
  exitCode: string | null;
  redacted: boolean;
  inputs: { name: string; value: string }[];
  outputs: { name: string; label: string; type: string }[];
  history: { status: string; at: number | string | null; message: string; by: string | null }[];
}

export interface Launched {
  launched: number;
  failed: number;
  messages: string[];
  /** The sessions XNAT took a run for. */
  sessions?: string[];
  /** The launch ID of the bulk launch that took each session, and why XNAT took none for those
   it didn't. */
  launchIds?: Record<string, string>;
  refused?: Record<string, string>;
  /** For scan targets, each session's scans XNAT took and refused. */
  scans?: Record<string, LaunchTargets>;
  /** Scans the choice picked whose type XNAT doesn't take the command for, left out. */
  skipped?: number;
  /** Said where Data Explorer couldn't record a launch whose runs started. */
  unrecorded?: string;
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

export type WorklistKind = 'qc' | 'annotate' | 'process';
export type ItemState = 'todo' | 'done' | 'skipped';

export interface WorklistCommand {
  wrapperId: number;
  label: string;
  root: string;
  name?: string;
  description?: string;
  image?: string;
  level?: CommandLevel;
  /** Values that differ from the project's defaults. Never a password. */
  inputs?: InputValues;
  /** For a scan command: the words a scan's type or series description holds to be run on, comma
      separated; every scan when empty. */
  scans?: string;
}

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
  command: WorklistCommand | null;
  role: 'owner' | 'reader';
  createdBy: string;
  createdByName: string;
  created: string;
  launchedAt: string | null;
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
  /** On a processing worklist: who last launched the command on it from here, and when. */
  launchedBy?: string | null;
  launchedAt?: string | null;
  /** The bulk launch it went to XNAT in, whose runs carry it as `launch`, or why XNAT started
   nothing. */
  launchId?: string | null;
  launchError?: string | null;
  /** For a scan command, the scans of that launch XNAT took and those it refused, with why. */
  launchTargets?: LaunchTargets | null;
  /** On the page: what XNAT made of that launch's targets on this session, once read. */
  targets?: LaunchTarget[];
}

export interface ScanTypeCount {
  type: string;
  sessions: number;
  scans: number;
}

export interface LaunchTargets {
  launched: string[];
  refused: Record<string, string>;
}

/** A project's answer to a launch from Data Explorer: its bulk launch ('' where XNAT took
 nothing) and how many targets XNAT took in it. */
export interface Answer {
  launch: string;
  taken: number;
}
/** What a launch from Data Explorer expects in each of its projects the reader can read: the
 project's answer, or null while it is still to answer. */
export interface FromHere {
  projects: Record<string, Answer | null>;
}
/** Every target of some bulk launches that XNAT made a workflow for, and what each launch from
 Data Explorer they were made in expects, by its ID. */
export interface LaunchesRead {
  targets: LaunchTarget[];
  fromHere: Record<string, FromHere>;
}

/** A target of a bulk launch that XNAT made a workflow for: going or ended, as a run's state
 reads, whether its container was made, and, for one that ended without, XNAT's reason. */
export interface LaunchTarget {
  launch: string;
  workflow: string;
  session: string;
  project: string;
  status: string;
  phase: 'live' | 'final';
  outcome: 'complete' | 'cancelled' | 'failed' | null;
  made: boolean;
  reason: string;
  /** In the Runs page's listing: who launched it and when, its pipeline, and the launch from
   Data Explorer its bulk launch was made in, if any. */
  user?: string;
  at?: string;
  pipeline?: string;
  madeIn?: string;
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
  command: WorklistCommand | null;
  ask: string;
  filter: Partial<Filter>;
  createdBy: string;
  created: string;
  launchedAt: string | null;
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
  command?: WorklistCommand | null;
  ask?: string;
  filter?: Partial<Filter>;
  items: { session: string; state?: ItemState; result?: ItemResult }[];
}

export interface WorklistPatch {
  name?: string;
  kind?: WorklistKind;
  command?: WorklistCommand | null;
  inputs?: InputValues;
  scans?: string;
}

export interface Person {
  username: string;
  /** Their XNAT account, as Me.xnatLogin. */
  login?: string;
  name: string;
  /** XNAT has answered as them, so they have an account a project owner can add. */
  xnat?: boolean;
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
  unshare(id: string, who: string): Promise<unknown>;
  findPeople(q: string): Promise<Person[]>;
  /** Launches a processing worklist's command on some of its sessions or scans, as the reader,
      and records on each session who launched it and when, with its launch ID in XNAT or why
      XNAT started nothing on it. */
  launchList(id: string, targets: Target[], inputs: InputValues): Promise<ListLaunched>;
}

export type ListLaunched = Launched & { launchedAt: string | null; launchedBy: string };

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
  setMember(project: string, login: string, role: ProjectRole): Promise<unknown>;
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
  commands(project: string, xsiType: string): Promise<Command[]>;
  /** The inputs of a command, with the project's defaults, read for one sample session. */
  commandInputs(
    project: string,
    wrapperId: number,
    root: string,
    session: string,
    scan?: string,
  ): Promise<CommandInput[]>;
  runs(project: string): Promise<Run[]>;
  /** The user's runs, or every run they may see, in every project, the projects XNAT didn't list,
   and whether XNAT's listing left older runs out. */
  allRuns(mine: boolean): Promise<{
    runs: (Run & { project: string })[];
    /** Every workflow of those launches, run or not. */
    targets?: LaunchTarget[];
    /** What each launch from Data Explorer among them expects, by its ``madeIn``. */
    fromHere?: Record<string, FromHere>;
    failed: string[];
    truncated?: boolean;
  }>;
  /** Every target of these bulk launches XNAT made a workflow for, of anyone's in projects the
   user can read, and what each launch from Data Explorer among them expects, found by launch ID
   whether XNAT lists a workflow of it yet or not. */
  launchTargets(launches: string[], since?: string): Promise<LaunchesRead>;
  /** Sends the notices of the user's launches that have ended: how many launches are still
   going, how many ended ones weren't sent this time, and how many were. */
  notifyRuns(): Promise<{ going: number; unsent: number; sent: number }>;
  /** The names of a command's wrappers, to label its runs. */
  commandWrappers(commandId: number): Promise<CommandWrapper[]>;
  runDetail(id: Run['id']): Promise<RunDetail>;
  runLog(id: Run['id'], file: LogFile, since?: string | null): Promise<RunLog>;
  /** Stops a run; XNAT lets its launcher, the project's owners and site data admins. */
  kill(project: string, id: Run['id']): Promise<unknown>;
  /** Sets a project's defaults for a command's inputs; XNAT lets the project's owners. */
  saveCommandDefaults(project: string, wrapperId: number, inputs: InputValues): Promise<unknown>;
  launch(
    wrapperId: number,
    root: string,
    targets: Target[],
    inputs?: InputValues,
  ): Promise<Launched>;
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
  recent(): Recent[];
  xnatUrl(): string;
}
