/* Inactive projects: the projects marked inactive in XNAT, shown as one. Each session keeps its XNAT
   project and subject for calls to XNAT. Subjects stay apart unless the site says the subject labels
   in these projects name the patient, as when they hold studies filed by patient ID; then a
   patient filed in several of them is one subject here. */
import type { ModalityCounts, Project, ProjectRole, Session } from './types';

/** Not a valid XNAT project ID, so it never names a real one. */
export const INACTIVE = '~inactive';

export const isInactive = (p: { id: string } | null | undefined) => p?.id === INACTIVE;

/** The XNAT project and subject a session belongs to, for paths sent to XNAT. */
export const xnatProject = (s: Session) => s.xnatProject || s.project;
export const xnatSubject = (s: Session) => s.xnatSubject || s.subjectId;

/** The user's role in each XNAT project, the ones inside Inactive projects too; look a session up by
    `xnatProject(s)`. */
export const projectRoles = (projects: Project[]) =>
  new Map<string, ProjectRole>(
    projects.flatMap(
      (p) =>
        [[p.id, p.role], ...(p.parts || []).map((x) => [x.id, x.role])] as [string, ProjectRole][],
    ),
  );

/** The ID the page shows a project under: Inactive projects for a project inside it. */
export const shownProject = (id: string, projects: Project[]) =>
  projects.find((p) => p.parts?.some((x) => x.id === id))?.id ?? id;

/** A project's counts, Inactive projects adding up the projects inside. */
export const countsOf = (
  p: Pick<Project, 'id' | 'parts'>,
  counts: Record<string, ModalityCounts> | null | undefined,
): ModalityCounts | null => {
  if (!counts) return null;
  if (!p.parts) return counts[p.id] || null;
  const sum: ModalityCounts = { MR: 0, CT: 0, PET: 0, other: 0, total: 0 };
  for (const x of p.parts) {
    const c = counts[x.id];
    if (c) (Object.keys(sum) as (keyof ModalityCounts)[]).forEach((k) => (sum[k] += c[k] || 0));
  }
  return sum;
};

/** The XNAT projects inside Inactive projects. */
export const inactiveParts = (projects: Project[]) =>
  new Set(projects.find(isInactive)?.parts?.map((x) => x.id) ?? []);

/** A session as the page shows it: under Inactive projects when its XNAT project is inside. */
export const foldSession = (s: Session, parts: Set<string>, mergeSubjects = false): Session =>
  !parts.has(s.project)
    ? s
    : {
        ...s,
        project: INACTIVE,
        xnatProject: s.project,
        xnatSubject: s.subjectId,
        subjectId: mergeSubjects && s.subjectLabel ? 'label:' + s.subjectLabel : s.subjectId,
      };

export function foldInactive(
  projects: Project[],
  sessions: Session[],
  mergeSubjects = false,
): { projects: Project[]; sessions: Session[] } {
  const off = new Map(projects.filter((p) => p.inactive).map((p) => [p.id, p.role]));
  if (!off.size) return { projects, sessions };
  const parts = new Set(off.keys());
  const combined: Project = {
    id: INACTIVE,
    name: 'Inactive projects',
    description: 'Projects marked inactive',
    role: 'viewer',
    parts: [...off.keys()].sort().map((id) => ({ id, role: off.get(id)! })),
  };
  return {
    projects: [...projects.filter((p) => !off.has(p.id)), combined],
    sessions: sessions.map((s) => foldSession(s, parts, mergeSubjects)),
  };
}
