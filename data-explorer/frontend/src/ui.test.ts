import { describe, expect, it } from 'vitest';
import { INACTIVE } from './inactive';
import { projectTile } from './ui';

describe('projectTile', () => {
  it('gives every project the user can open one colour, whatever its modality', () => {
    for (const role of ['owner', 'member', 'collaborator'] as const)
      expect(projectTile({ id: 'P1', role })).toEqual({ tone: 'indigo', icon: 'folder' });
  });

  it('shows a project the user cannot open as a gray lock', () => {
    expect(projectTile({ id: 'P1', role: 'none' })).toEqual({ tone: 'slate', icon: 'lock' });
  });

  it('shows Inactive projects as a stack in the same colour', () => {
    expect(projectTile({ id: INACTIVE, role: 'none' })).toEqual({ tone: 'indigo', icon: 'layers' });
  });
});
