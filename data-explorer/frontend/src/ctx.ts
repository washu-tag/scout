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
  quality: Record<string, string>;
  /** Writes a scan's quality to XNAT; `quiet` skips the toast when it saves. */
  /** Sets a scan's quality in XNAT; whether XNAT took it. */
  setQuality: (session: string, scan: string, value: string, quiet?: boolean) => Promise<boolean>;
  done: Set<string>;
  markDone: (key: string) => void;
  worklists: Worklists;
  openPalette: () => void;
  openDownload: (ids: string[], scanType?: string) => void;
  /** After a launch: look for its end, to tell the launchpad. */
  watchRuns: () => void;
}
