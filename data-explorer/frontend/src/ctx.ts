import type { Go, Route } from './route';
import type { Api, Me, ModalityCounts, NewWorklist, Project, WorklistSummary } from './types';

export interface Worklists {
  all: WorklistSummary[];
  reload: () => Promise<void>;
  get: (id: string | undefined) => WorklistSummary | undefined;
  create: (body: NewWorklist) => Promise<string>;
}

/** What every page is handed: the API, the user's projects, the route and the app's shared state. */
export interface Ctx {
  api: Api;
  me: Me;
  projects: Project[];
  /** Each project's sessions by type, once XNAT has counted them. */
  counts: Record<string, ModalityCounts> | null;
  route: Route & { k: number };
  nav: (to: Go, replace?: boolean) => void;
  href: (to: Go) => string;
  sel: Set<string>;
  toggleSel: (ids: string[], on?: boolean) => void;
  toast: (text: string) => void;
  /** Each scan's quality as rated here, by ``session/scan``: what was last asked of XNAT while
   it answers, else what it last took. */
  quality: Record<string, string>;
  /** The scans, by ``session/scan``, whose rating XNAT hasn't answered yet. */
  savingQuality: ReadonlySet<string>;
  /** Sets a scan's quality in XNAT, one write per scan at a time; whether XNAT took it. A
   refusal, or a write while one is out, restores what XNAT last took. `quiet` skips the toast
   when it saves. */
  setQuality: (session: string, scan: string, value: string, quiet?: boolean) => Promise<boolean>;
  done: Set<string>;
  markDone: (key: string) => void;
  worklists: Worklists;
  openPalette: () => void;
  openDownload: (ids: string[], scanType?: string) => void;
  /** After a launch: look for its end, to tell the launchpad. */
  watchRuns: () => void;
}
