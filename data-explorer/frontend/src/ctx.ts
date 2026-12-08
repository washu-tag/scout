import type { Go, Route } from './route';
import type { Api, Index, Me, NewWorklist, Session, WorklistSummary } from './types';

export interface Worklists {
  all: WorklistSummary[];
  reload: () => Promise<void>;
  get: (id: string | undefined) => WorklistSummary | undefined;
  create: (body: NewWorklist) => Promise<string>;
}

/** What every page is handed: the API, the session index, the route and the app's shared state. */
export interface Ctx {
  api: Api;
  me: Me;
  index: Index | null;
  indexError: unknown;
  route: Route & { k: number };
  nav: (to: Go, replace?: boolean) => void;
  href: (to: Go) => string;
  byId: Map<string, Session>;
  sel: Set<string>;
  toggleSel: (ids: string[], on?: boolean) => void;
  toast: (text: string) => void;
  quality: Record<string, string>;
  /** Writes a scan's quality to XNAT; `quiet` skips the toast when it saves. */
  setQuality: (session: string, scan: string, value: string, quiet?: boolean) => void;
  done: Set<string>;
  markDone: (key: string) => void;
  worklists: Worklists;
  openPalette: () => void;
  openDownload: (ids: string[], scanType?: string) => void;
  openViewer: (session: Session, after?: () => void) => void;
}
