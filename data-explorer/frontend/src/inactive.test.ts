import { describe, expect, it } from 'vitest';
import {
  INACTIVE,
  foldInactive,
  projectRoles,
  shownProject,
  xnatProject,
  xnatSubject,
} from './inactive';
import type { Project, Session } from './types';

const project = (id: string, inactive = false, role: Project['role'] = 'viewer'): Project => ({
  id,
  name: id,
  role,
  subjects: null,
  sessions: null,
  inactive,
});
const session = (id: string, project: string, subjectId: string, subjectLabel: string) =>
  ({ id, label: id, project, subjectId, subjectLabel }) as Session;
const projects = [project('LIVER'), project('202610', true, 'owner'), project('202609', true)];
const sessions = [
  session('E1', 'LIVER', 'S1', 'P-1'),
  session('E2', '202609', 'XNAT_S2', 'MRN7'),
  session('E3', '202610', 'XNAT_S3', 'MRN7'),
  session('E4', '202610', 'XNAT_S4', 'MRN8'),
];

describe('Inactive projects', () => {
  it("shows the inactive projects as one, keeping each session's XNAT project and subject apart", () => {
    const folded = foldInactive(projects, sessions);
    expect(folded.projects.map((p) => p.id)).toEqual(['LIVER', INACTIVE]);
    expect(folded.projects[1]).toMatchObject({
      name: 'Inactive projects',
      parts: [
        { id: '202609', sessions: 1, role: 'viewer' },
        { id: '202610', sessions: 2, role: 'owner' },
      ],
    });
    expect(folded.sessions[0]).toEqual(session('E1', 'LIVER', 'S1', 'P-1'));
    expect(
      folded.sessions.slice(1).map((s) => [s.project, s.subjectId, xnatProject(s), xnatSubject(s)]),
    ).toEqual([
      [INACTIVE, 'XNAT_S2', '202609', 'XNAT_S2'],
      [INACTIVE, 'XNAT_S3', '202610', 'XNAT_S3'],
      [INACTIVE, 'XNAT_S4', '202610', 'XNAT_S4'],
    ]);
  });

  it('makes one subject of a label filed in several inactive projects when the site asks', () => {
    const folded = foldInactive(projects, sessions, true);
    expect(folded.sessions.slice(1).map((s) => [s.subjectId, xnatSubject(s)])).toEqual([
      ['label:MRN7', 'XNAT_S2'],
      ['label:MRN7', 'XNAT_S3'],
      ['label:MRN8', 'XNAT_S4'],
    ]);
  });

  it("keeps the user's role in each project inside, and sends its links there", () => {
    const shown = foldInactive(projects, sessions).projects;
    const roles = projectRoles(shown);
    expect([
      roles.get('LIVER'),
      roles.get('202610'),
      roles.get('202609'),
      roles.get(INACTIVE),
    ]).toEqual(['viewer', 'owner', 'viewer', 'viewer']);
    expect([
      shownProject('202610', shown),
      shownProject('LIVER', shown),
      shownProject('GONE', shown),
    ]).toEqual([INACTIVE, 'LIVER', 'GONE']);
  });

  it('leaves a site without inactive projects alone', () => {
    const active = [project('LIVER')];
    const one = [session('E1', 'LIVER', 'S1', 'P-1')];
    expect(foldInactive(active, one, true)).toEqual({ projects: active, sessions: one });
  });
});
