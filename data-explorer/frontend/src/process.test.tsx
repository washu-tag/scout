import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import App from './App';
import { sampleApi } from './sample';
import type { Api, Session } from './types';

beforeEach(() => {
  localStorage.clear();
  localStorage.setItem('scout-data-explorer-sample-seeded', '1');
  window.matchMedia ??= (() => ({ matches: false })) as unknown as typeof window.matchMedia;
});

const DEBUG = { wrapperId: 4, label: 'debug-session', root: 'session' };

const someSessions = async (api: Api, n = 2): Promise<Session[]> =>
  (await api.projectSessions('PULM_NODULE', { sort: 'label', dir: 'asc', size: n })).rows;

async function processList(api: Api, sessions: Session[], extra = {}) {
  return api.createList({
    name: 'Debug runs',
    kind: 'process',
    command: DEBUG,
    items: sessions.map((s) => ({ session: s.id })),
    ...extra,
  });
}

async function openList(api: Api) {
  render(<App api={api} me={await api.me()} />);
  const card = await screen.findByText('Debug runs', {}, { timeout: 3000 });
  await act(async () => fireEvent.click(card));
}

async function launchDialog(name: RegExp) {
  const button = await screen.findByRole('button', { name }, { timeout: 3000 });
  await act(async () => fireEvent.click(button));
  const dialog = await screen.findByRole('dialog', { name: 'Run debug-session' });
  await within(dialog).findByLabelText(/^command/, {}, { timeout: 3000 });
  return dialog;
}

describe('launching a command', () => {
  it('shows the inputs with their defaults and keeps the changed ones for the next launch', async () => {
    const api = sampleApi();
    const sessions = await someSessions(api);
    const { id } = await processList(api, sessions);
    const launch = vi.spyOn(api, 'launch');
    await openList(api);
    const dialog = await launchDialog(/^Launch on 2 sessions/);
    const command = within(dialog).getByLabelText(/^command/);
    expect(command).toHaveValue('echo hello world');
    expect(within(dialog).getByLabelText(/^output-file/)).toHaveValue('out.txt');
    fireEvent.change(command, { target: { value: 'ls /input' } });
    await act(async () =>
      fireEvent.click(within(dialog).getByRole('button', { name: 'Launch on 2 sessions' })),
    );
    await waitFor(() =>
      expect(launch).toHaveBeenCalledWith(
        4,
        'session',
        sessions.map((s) => s.id),
        { command: 'ls /input' },
      ),
    );
    expect((await api.list(id)).command?.inputs).toEqual({ command: 'ls /input' });
  });

  it('blocks a launch until every required input has a value XNAT takes', async () => {
    const api = sampleApi();
    await processList(api, await someSessions(api));
    await openList(api);
    const dialog = await launchDialog(/^Launch on 2 sessions/);
    const go = within(dialog).getByRole('button', { name: 'Launch on 2 sessions' });
    const command = within(dialog).getByLabelText(/^command/);
    fireEvent.change(command, { target: { value: '' } });
    expect(within(dialog).getByText('command needs a value.')).toBeInTheDocument();
    expect(go).toBeDisabled();
    fireEvent.change(command, { target: { value: 'ls; rm -rf /' } });
    expect(within(dialog).getByText(/^command can't hold/)).toBeInTheDocument();
    expect(go).toBeDisabled();
    fireEvent.change(command, { target: { value: 'ls' } });
    expect(go).toBeEnabled();
  });

  it("uses the owners' inputs for a reader", async () => {
    const api = sampleApi();
    const me = await api.me();
    const { id } = await processList(api, await someSessions(api), {
      command: { ...DEBUG, inputs: { command: 'pwd' } },
    });
    await api.share(id, 'mlin', 'owner');
    await api.share(id, me.username, 'reader');
    const launch = vi.spyOn(api, 'launch');
    await openList(api);
    const dialog = await launchDialog(/^Launch on 2 sessions/);
    expect(within(dialog).getByLabelText(/^command/)).toHaveValue('pwd');
    expect(within(dialog).getByLabelText(/^command/)).toBeDisabled();
    expect(within(dialog).getByText("The worklist's owners set its inputs.")).toBeInTheDocument();
    await act(async () =>
      fireEvent.click(within(dialog).getByRole('button', { name: 'Launch on 2 sessions' })),
    );
    expect(launch.mock.calls[0][3]).toEqual({ command: 'pwd' });
  });
});
