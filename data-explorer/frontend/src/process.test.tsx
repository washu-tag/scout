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
        sessions.map((s) => ({ session: s.id })),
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
    expect(
      within(dialog).getByText("The worklist's owners set what it runs with."),
    ).toBeInTheDocument();
    await act(async () =>
      fireEvent.click(within(dialog).getByRole('button', { name: 'Launch on 2 sessions' })),
    );
    expect(launch.mock.calls[0][3]).toEqual({ command: 'pwd' });
  });
});

const DCM = { wrapperId: 9, label: 'dcm2niix', root: 'scan', level: 'scan' as const };

describe('commands made for scans', () => {
  it('are offered beside session commands and keep their level', async () => {
    const api = sampleApi();
    const sessions = await someSessions(api);
    const { id } = await api.createList({
      name: 'Debug runs',
      items: sessions.map((s) => ({ session: s.id })),
    });
    await openList(api);
    const change = await screen.findByRole('button', { name: 'Change task' }, { timeout: 3000 });
    await act(async () => fireEvent.click(change));
    const dialog = await screen.findByRole('dialog', { name: 'Change task' });
    await act(async () => fireEvent.click(within(dialog).getByLabelText(/Process/)));
    const scanCommand = await within(dialog).findByRole(
      'radio',
      { name: /^dcm2niix .*Runs on the scans you choose/ },
      { timeout: 3000 },
    );
    expect(within(dialog).getByRole('radio', { name: /^debug-session/ })).toBeInTheDocument();
    await act(async () => fireEvent.click(scanCommand));
    await act(async () =>
      fireEvent.click(within(dialog).getByRole('button', { name: 'Change task' })),
    );
    await waitFor(async () => expect((await api.list(id)).command?.level).toBe('scan'));
  });

  it('run on the scans the owner picks, and the choice is kept', async () => {
    const api = sampleApi();
    const sessions = await someSessions(api);
    const { id } = await processList(api, sessions, { command: DCM });
    const launch = vi.spyOn(api, 'launch');
    await openList(api);
    const button = await screen.findByRole(
      'button',
      { name: /^Launch on 2 sessions/ },
      { timeout: 3000 },
    );
    await act(async () => fireEvent.click(button));
    const dialog = await screen.findByRole('dialog', { name: 'Run dcm2niix' });
    await within(dialog).findByLabelText(/^Write a BIDS sidecar/, {}, { timeout: 3000 });
    fireEvent.change(within(dialog).getByLabelText('Scans'), { target: { value: 'lung, MIP' } });
    const scans = await Promise.all(sessions.map((s) => api.scans(s.id)));
    const picked = scans[0].filter((x) => /lung|mip/i.test(`${x.type} ${x.desc}`));
    expect(
      within(dialog).getByText(
        new RegExp(`^In ${sessions[0].label}: ${picked.length} of ${scans[0].length} scans`),
      ),
    ).toBeInTheDocument();
    await act(async () =>
      fireEvent.click(within(dialog).getByRole('button', { name: 'Launch on 2 sessions' })),
    );
    const targets = sessions.flatMap((s, n) =>
      scans[n]
        .filter((x) => /lung|mip/i.test(`${x.type} ${x.desc}`))
        .map((x) => ({ session: s.id, scan: x.id })),
    );
    await waitFor(() => expect(launch).toHaveBeenCalledWith(9, 'scan', targets, {}));
    expect((await api.list(id)).command?.scans).toBe('lung, MIP');
  });

  it("list every scan's run on the session", async () => {
    const api = sampleApi();
    const [s] = await someSessions(api, 1);
    await processList(api, [s], { command: DCM });
    const scans = await api.scans(s.id);
    await api.launch(
      9,
      'scan',
      scans.slice(0, 2).map((x) => ({ session: s.id, scan: x.id })),
    );
    await openList(api);
    const row = await screen.findByText(s.label, {}, { timeout: 3000 });
    await act(async () => fireEvent.click(row));
    const runs = await screen.findByRole('generic', { name: 'Runs' }, { timeout: 3000 });
    for (const x of scans.slice(0, 2))
      expect(within(runs).getByText(`Scan ${x.id}`)).toBeInTheDocument();
  });
});
