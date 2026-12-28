import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { Timeline } from './charts';
import type { Session } from './types';

const session = (over: Partial<Session>): Session =>
  ({ id: 'E', label: 'S', date: '', modality: 'CT', type: '', ...over }) as Session;

describe("a subject's timeline", () => {
  it('names a session without a type by its label, and leaves out sessions without a date', () => {
    const ct = session({ id: 'E1', label: 'S1_CT', date: '2024-03-02', type: 'CT CHEST' });
    const pet = session({ id: 'E2', label: 'S1_PET', date: '2025-09-01', modality: 'PT' });
    const undated = session({ id: 'E3', label: 'S1_OT' });
    const onOpen = vi.fn();
    render(<Timeline sessions={[ct, pet, undated]} onOpen={onOpen} />);

    expect(screen.getAllByRole('button')).toHaveLength(2);
    fireEvent.click(screen.getByRole('button', { name: /, CT, CT CHEST$/ }));
    fireEvent.click(screen.getByRole('button', { name: /, PT, S1_PET$/ }));
    expect(onOpen.mock.calls.map(([s]) => s.id)).toEqual(['E1', 'E2']);
  });
});
