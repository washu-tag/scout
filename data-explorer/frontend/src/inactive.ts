/* Inactive projects: the projects marked inactive in XNAT, shown as one. Each session keeps its XNAT
   project and subject for calls to XNAT. Subjects stay apart unless the site says the subject labels
   in these projects name the patient, as when they hold studies filed by patient ID; then a
   patient filed in several of them is one subject here. */
import type { Project, ProjectRole, Session } from './types';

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

export function foldInactive(
  projects: Project[],
  sessions: Session[],
  mergeSubjects = false,
): { projects: Project[]; sessions: Session[] } {
  const off = new Map(projects.filter((p) => p.inactive).map((p) => [p.id, p.role]));
  if (!off.size) return { projects, sessions };
  const counts = new Map<string, number>();
  const folded = sessions.map((s) => {
    if (!off.has(s.project)) return s;
    counts.set(s.project, (counts.get(s.project) || 0) + 1);
    return {
      ...s,
      project: INACTIVE,
      xnatProject: s.project,
      xnatSubject: s.subjectId,
      subjectId: mergeSubjects && s.subjectLabel ? 'label:' + s.subjectLabel : s.subjectId,
    };
  });
  const combined: Project = {
    id: INACTIVE,
    name: 'Inactive projects',
    description: 'Projects marked inactive',
    role: 'viewer',
    parts: [...off.keys()]
      .sort()
      .map((id) => ({ id, sessions: counts.get(id) || 0, role: off.get(id)! })),
    subjects: null,
    sessions: null,
  };
  return { projects: [...projects.filter((p) => !off.has(p.id)), combined], sessions: folded };
}
