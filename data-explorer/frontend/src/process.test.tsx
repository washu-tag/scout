import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import App from './App';
import type { Ctx } from './ctx';
import { CommandPicker } from './process';
import { ApiError } from './http';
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

describe('run logs', () => {
  async function openSession(api: Api, s: Session, status: string) {
    await processList(api, [s]);
    api.runs = async () => [{ id: 7, session: s.id, wrapperId: 4, at: Date.now(), status }];
    await openList(api);
    const row = await screen.findByText(s.label, {}, { timeout: 3000 });
    await act(async () => fireEvent.click(row));
    return screen.findByRole('region', { name: 'Processing' }, { timeout: 3000 });
  }

  it("follow a live run's log and keep what came before", async () => {
    const api = sampleApi();
    const [s] = await someSessions(api, 1);
    const log = vi
      .fn<Api['runLog']>()
      .mockResolvedValueOnce({
        text: 'one\n',
        since: 'a',
        done: false,
        whole: true,
        tooLarge: false,
      })
      .mockResolvedValue({ text: 'two\n', since: null, done: true, whole: false, tooLarge: false });
    api.runLog = log;
    const panel = await openSession(api, s, 'Running');
    await act(async () =>
      fireEvent.click(within(panel).getByRole('button', { name: /^Launched/ })),
    );
    expect(await within(panel).findByText('one')).toBeInTheDocument();
    await waitFor(() => expect(within(panel).getByText(/^one\s+two\s*$/)).toBeInTheDocument(), {
      timeout: 3000,
    });
    expect(log.mock.calls.map((c) => c.slice(1))).toEqual([
      ['stdout', null],
      ['stdout', 'a'],
    ]);
  });

  it("open a failed run's log at once, and say plainly when XNAT refuses one", async () => {
    const api = sampleApi();
    const [s] = await someSessions(api, 1);
    api.runLog = async (_id, file) => {
      if (file === 'stderr') throw new ApiError(403, "XNAT does not let you read this run's log.");
      return { text: 'boom\n', since: null, done: true, whole: true, tooLarge: false };
    };
    const panel = await openSession(api, s, 'Failed');
    expect(await within(panel).findByText('boom')).toBeInTheDocument();
    await act(async () => fireEvent.click(within(panel).getByRole('tab', { name: 'stderr' })));
    expect(
      await within(panel).findByText("XNAT does not let you read this run's log."),
    ).toBeInTheDocument();
  });

  it('show one log for a run on Kubernetes, which keeps stdout and stderr together', async () => {
    const api = sampleApi();
    const [s] = await someSessions(api, 1);
    await processList(api, [s]);
    api.runs = async () => [
      {
        id: 7,
        session: s.id,
        wrapperId: 4,
        at: Date.now(),
        status: 'Failed',
        backend: 'kubernetes',
      },
    ];
    const log = vi.fn<Api['runLog']>().mockResolvedValue({
      text: 'boom\n',
      since: null,
      done: true,
      whole: true,
      tooLarge: false,
    });
    api.runLog = log;
    await openList(api);
    const row = await screen.findByText(s.label, {}, { timeout: 3000 });
    await act(async () => fireEvent.click(row));
    const panel = await screen.findByRole('region', { name: 'Processing' }, { timeout: 3000 });
    expect(await within(panel).findByText('boom')).toBeInTheDocument();
    expect(within(panel).getByText('Log, stdout and stderr together')).toBeInTheDocument();
    expect(within(panel).queryByRole('tab', { name: 'stderr' })).toBeNull();
    expect(log.mock.calls.map((c) => c[1])).toEqual(['stdout']);
  });

  it('offer a log too large to show in XNAT instead', async () => {
    const api = sampleApi();
    const [s] = await someSessions(api, 1);
    api.runLog = async () => ({ text: '', since: null, done: true, whole: true, tooLarge: true });
    const panel = await openSession(api, s, 'Failed');
    expect(await within(panel).findByText(/This log is over 1 MiB/)).toBeInTheDocument();
    expect(within(panel).getByText('Open it in XNAT')).toBeInTheDocument();
  });
});

describe('cancelling', () => {
  it('stops one run from its session, after asking', async () => {
    const api = sampleApi();
    const [s] = await someSessions(api, 1);
    await processList(api, [s]);
    await api.launch(4, 'session', [{ session: s.id }]);
    const kill = vi.spyOn(api, 'kill');
    const ask = vi.spyOn(window, 'confirm').mockReturnValue(true);
    await openList(api);
    const row = await screen.findByText(s.label, {}, { timeout: 3000 });
    await act(async () => fireEvent.click(row));
    const cancel = await screen.findByRole(
      'button',
      { name: 'Cancel the run on this session' },
      { timeout: 3000 },
    );
    await act(async () => fireEvent.click(cancel));
    expect(ask).toHaveBeenCalledWith(expect.stringMatching(/^Cancel the run on /));
    await waitFor(() => expect(kill).toHaveBeenCalledWith(s.project, 1));
    const panel = screen.getByRole('region', { name: 'Processing' });
    expect(await within(panel).findByText('Cancelled', {}, { timeout: 3000 })).toBeInTheDocument();
    ask.mockRestore();
  });

  it('show a run stopped on request as cancelled, as XNAT names it', async () => {
    const api = sampleApi();
    const [s] = await someSessions(api, 1);
    await processList(api, [s]);
    api.runs = async () => [
      { id: 7, session: s.id, wrapperId: 4, at: Date.now(), status: 'Failed (Killed)' },
    ];
    await openList(api);
    const row = await screen.findByText(s.label, {}, { timeout: 3000 });
    await act(async () => fireEvent.click(row));
    const panel = await screen.findByRole('region', { name: 'Processing' }, { timeout: 3000 });
    expect(await within(panel).findByText('Cancelled', {}, { timeout: 3000 })).toBeInTheDocument();
  });

  it('stops every running run in a worklist and says what XNAT refused', async () => {
    const api = sampleApi();
    const sessions = await someSessions(api, 3);
    await processList(api, sessions);
    await api.launch(
      4,
      'session',
      sessions.map((s) => ({ session: s.id })),
    );
    api.kill = vi
      .fn<Api['kill']>()
      .mockResolvedValueOnce({ ok: true })
      .mockResolvedValueOnce({ ok: true })
      .mockRejectedValueOnce(new ApiError(403, 'XNAT did not let you cancel this run.'));
    const ask = vi.spyOn(window, 'confirm').mockReturnValue(true);
    await openList(api);
    const cancel = await screen.findByRole(
      'button',
      { name: 'Cancel 3 running' },
      { timeout: 3000 },
    );
    await act(async () => fireEvent.click(cancel));
    expect(
      await screen.findByText(
        'Cancelled 2 runs. XNAT did not let you cancel 1: XNAT did not let you cancel this run.',
      ),
    ).toBeInTheDocument();
    expect(api.kill).toHaveBeenCalledTimes(3);
    ask.mockRestore();
  });
});

describe('run details', () => {
  it('list every run on a session and show what each ran with', async () => {
    const api = sampleApi();
    const [s] = await someSessions(api, 1);
    await processList(api, [s]);
    await api.launch(4, 'session', [{ session: s.id }], { command: 'ls /input' });
    await api.launch(4, 'session', [{ session: s.id }]);
    await openList(api);
    expect(await screen.findByText('2 runs', {}, { timeout: 3000 })).toBeInTheDocument();
    await act(async () => fireEvent.click(screen.getByText(s.label)));
    const runs = await screen.findByRole('generic', { name: 'Runs' }, { timeout: 3000 });
    const rows = within(runs).getAllByRole('button', { name: /^Launched/ });
    expect(rows).toHaveLength(2);
    await act(async () => fireEvent.click(rows[1]));
    expect(await within(runs).findByText('busybox:latest')).toBeInTheDocument();
    expect(within(runs).getByText('ls /input')).toBeInTheDocument();
    expect(within(runs).getByText(`/archive/experiments/${s.id}`)).toBeInTheDocument();
    expect(within(runs).getByText('Created')).toBeInTheDocument();
  });

  it("say so when XNAT keeps another person's run to themselves", async () => {
    const api = sampleApi();
    const [s] = await someSessions(api, 1);
    await processList(api, [s]);
    api.runs = async () => [
      { id: 7, session: s.id, wrapperId: 4, at: Date.now(), status: 'Complete' },
    ];
    api.runDetail = async () => ({
      id: 7,
      status: 'Complete',
      at: Date.now(),
      user: 'mlin',
      image: 'busybox:latest',
      exitCode: null,
      redacted: true,
      inputs: [],
      outputs: [],
      history: [],
    });
    api.runLog = async () => ({ text: '', since: null, done: true, whole: true, tooLarge: false });
    await openList(api);
    const item = await screen.findByText(s.label, {}, { timeout: 3000 });
    await act(async () => fireEvent.click(item));
    const row = await screen.findByRole('button', { name: /^Launched/ }, { timeout: 3000 });
    await act(async () => fireEvent.click(row));
    expect(
      await screen.findByText(/XNAT shows what a run ran with and made only/),
    ).toBeInTheDocument();
    expect(screen.getByText('mlin')).toBeInTheDocument();
  });
});

describe('shared processing worklists', () => {
  // Marks items as launched from the worklist by someone, as the server would keep it.
  function launchedBy(id: string, who: Record<string, [string, number]>) {
    const lists = JSON.parse(localStorage.getItem('scout-data-explorer-worklists') || '[]');
    for (const w of lists)
      if (w.id === id)
        for (const i of w.items)
          if (who[i.id]) {
            i.launchedBy = who[i.id][0];
            i.launchedAt = new Date(Date.now() - who[i.id][1]).toISOString();
          }
    localStorage.setItem('scout-data-explorer-worklists', JSON.stringify(lists));
  }

  it('show who launched a session and do not offer to launch it again', async () => {
    let api = sampleApi();
    const me = await api.me();
    const sessions = await someSessions(api, 2);
    const { id } = await processList(api, sessions);
    await api.share(id, 'mlin', 'owner');
    await api.share(id, me.username, 'reader');
    launchedBy(id, { [sessions[0].id]: ['mlin', 60_000] });
    api = sampleApi();
    await openList(api);
    expect(
      await screen.findByRole('button', { name: 'Launch on 1 session' }, { timeout: 3000 }),
    ).toBeInTheDocument();
    const row = screen.getByText(sessions[0].label).closest('tr')!;
    expect(within(row).getByText('Launched')).toBeInTheDocument();
    expect(within(row).getByText('Mei Lin')).toBeInTheDocument();
    expect(screen.getByRole('columnheader', { name: 'Launched by' })).toBeInTheDocument();
    expect(screen.getByText(/XNAT shows you the runs you launched/)).toBeInTheDocument();
  });

  it('wait for your own launch to start, then offer to run it again', async () => {
    let api = sampleApi();
    const me = await api.me();
    const sessions = await someSessions(api, 2);
    const { id } = await processList(api, sessions);
    launchedBy(id, {
      [sessions[0].id]: [me.username, 30_000],
      [sessions[1].id]: [me.username, 30 * 60_000],
    });
    api = sampleApi();
    await openList(api);
    const first = (await screen.findByText(sessions[0].label, {}, { timeout: 3000 })).closest(
      'tr',
    )!;
    expect(within(first).getByText('Starting')).toBeInTheDocument();
    const second = screen.getByText(sessions[1].label).closest('tr')!;
    expect(within(second).getByText('Did not start')).toBeInTheDocument();
    expect(
      await screen.findByRole('button', { name: 'Rerun 1 failed' }, { timeout: 3000 }),
    ).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /^Launch on/ })).not.toBeInTheDocument();
  });
});

describe('more ways to launch', () => {
  it('runs a command on one session from its own page', async () => {
    const api = sampleApi();
    const [s] = await someSessions(api, 1);
    const launch = vi.spyOn(api, 'launch');
    render(<App api={api} me={await api.me()} />);
    const project = await screen.findByText('Pulmonary Nodule Cohort', {}, { timeout: 3000 });
    await act(async () => fireEvent.click(project));
    const sessions = await screen.findByRole('listbox', { name: 'Subjects' }, { timeout: 3000 });
    const subject = await within(sessions).findByText(s.subjectLabel, {}, { timeout: 3000 });
    await act(async () => fireEvent.click(subject));
    const row = await screen.findByText(s.label, {}, { timeout: 3000 });
    await act(async () => fireEvent.click(row));
    const run = await screen.findByRole('button', { name: 'Run a command' }, { timeout: 3000 });
    await act(async () => fireEvent.click(run));
    const picker = await screen.findByRole('dialog', { name: `Run a command on ${s.label}` });
    const debug = await within(picker).findByRole(
      'radio',
      { name: /^debug-session/ },
      { timeout: 3000 },
    );
    await act(async () => fireEvent.click(debug));
    await act(async () => fireEvent.click(within(picker).getByRole('button', { name: 'Next' })));
    const dialog = await screen.findByRole('dialog', { name: 'Run debug-session' });
    await within(dialog).findByLabelText(/^command/, {}, { timeout: 3000 });
    await act(async () =>
      fireEvent.click(within(dialog).getByRole('button', { name: 'Launch on 1 session' })),
    );
    await waitFor(
      () => expect(launch).toHaveBeenCalledWith(4, 'session', [{ session: s.id }], {}),
      {
        timeout: 3000,
      },
    );
    expect(await screen.findByText(/^Launched 1 run\./, {}, { timeout: 3000 })).toBeInTheDocument();
  });

  it('reruns complete sessions only after saying it adds more output', async () => {
    const api = sampleApi();
    const sessions = await someSessions(api, 2);
    await processList(api, sessions);
    api.runs = async () =>
      sessions.map((s, n) => ({
        id: n + 1,
        session: s.id,
        wrapperId: 4,
        at: 1,
        status: 'Complete',
      }));
    await openList(api);
    const button = await screen.findByRole(
      'button',
      { name: 'Rerun 2 complete' },
      { timeout: 3000 },
    );
    await act(async () => fireEvent.click(button));
    const dialog = await screen.findByRole('dialog', { name: 'Run debug-session' });
    expect(within(dialog).getByText(/already has a complete run/)).toBeInTheDocument();
  });

  it('sends more than 200 runs to XNAT 200 at a time', async () => {
    const api = sampleApi();
    const ids: string[] = [];
    for (const p of ['PULM_NODULE', 'LIRADS', 'LIVER_METS'])
      ids.push(...(await api.projectSessions(p, { size: 250 })).rows.map((s) => s.id));
    const { id } = await api.createList({
      name: 'Debug runs',
      kind: 'process',
      command: DEBUG,
      items: ids.slice(0, 250).map((session) => ({ session })),
    });
    const launch = vi.spyOn(api, 'launch');
    await openList(api);
    const button = await screen.findByRole(
      'button',
      { name: 'Launch on 250 sessions' },
      { timeout: 5000 },
    );
    await act(async () => fireEvent.click(button));
    const dialog = await screen.findByRole('dialog', { name: 'Run debug-session' });
    await within(dialog).findByLabelText(/^command/, {}, { timeout: 3000 });
    await act(async () =>
      fireEvent.click(within(dialog).getByRole('button', { name: 'Launch on 250 sessions' })),
    );
    await waitFor(() => expect(launch).toHaveBeenCalledTimes(2), { timeout: 5000 });
    expect(launch.mock.calls.map((c) => c[2].length)).toEqual([200, 50]);
    await waitFor(async () =>
      expect((await api.list(id)).items.filter((i) => i.launchedBy).length).toBe(250),
    );
  }, 30000);
});

describe("a project owner's command settings", () => {
  async function changeTask(api: Api, project = 'PULM_NODULE') {
    const sessions = (await api.projectSessions(project, { size: 2 })).rows;
    await api.createList({ name: 'Debug runs', items: sessions.map((s) => ({ session: s.id })) });
    await openList(api);
    const change = await screen.findByRole('button', { name: 'Change task' }, { timeout: 3000 });
    await act(async () => fireEvent.click(change));
    const dialog = await screen.findByRole('dialog', { name: 'Change task' });
    await act(async () => fireEvent.click(within(dialog).getByLabelText(/Process/)));
    await within(dialog).findByRole('radio', { name: /^debug-session/ }, { timeout: 3000 });
    return dialog;
  }

  it('turn a command off for their project and set its defaults', async () => {
    const api = sampleApi();
    const enable = vi.spyOn(api, 'setCommandEnabled');
    const save = vi.spyOn(api, 'saveCommandDefaults');
    const ask = vi.spyOn(window, 'confirm').mockReturnValue(true);
    const picker = await changeTask(api);
    const card = within(picker)
      .getByRole('radio', { name: /^debug-session/ })
      .closest('label')!;
    await act(async () =>
      fireEvent.click(
        within(card).getByRole('button', { name: 'Settings for Pulmonary Nodule Cohort' }),
      ),
    );
    const settings = await screen.findByRole('dialog', {
      name: 'debug-session in Pulmonary Nodule Cohort',
    });
    const command = await within(settings).findByLabelText(/^command/, {}, { timeout: 3000 });
    fireEvent.change(command, { target: { value: 'pwd' } });
    await act(async () =>
      fireEvent.click(within(settings).getByRole('button', { name: 'Save defaults' })),
    );
    await waitFor(() => expect(save).toHaveBeenCalledWith('PULM_NODULE', 4, { command: 'pwd' }));
    await waitFor(() => expect(within(settings).getByLabelText(/^command/)).toHaveValue('pwd'));
    await act(async () => fireEvent.click(within(settings).getByLabelText('On for this project')));
    expect(ask).toHaveBeenCalledWith(expect.stringMatching(/^Turn off debug-session/));
    await waitFor(() => expect(enable).toHaveBeenCalledWith('PULM_NODULE', 4, false));
    await act(async () => fireEvent.click(within(settings).getByRole('button', { name: 'Done' })));
    await waitFor(() =>
      expect(within(picker).getByRole('radio', { name: /^debug-session/ })).toBeDisabled(),
    );
    expect(within(picker).getByText(/Not enabled in PULM_NODULE/)).toBeInTheDocument();
    ask.mockRestore();
  });

  it('are not offered where the user is not an owner', async () => {
    const api = sampleApi();
    const picker = await changeTask(api, 'LIRADS');
    expect(within(picker).queryByRole('button', { name: /^Settings for/ })).not.toBeInTheDocument();
  });
});

it("keeps a worklist's command when its task is changed", async () => {
  const api = sampleApi();
  await processList(api, await someSessions(api));
  await openList(api);
  const change = await screen.findByRole('button', { name: 'Change task' }, { timeout: 3000 });
  await act(async () => fireEvent.click(change));
  const dialog = await screen.findByRole('dialog', { name: 'Change task' });
  const debug = await within(dialog).findByRole(
    'radio',
    { name: /^debug-session/ },
    { timeout: 3000 },
  );
  await waitFor(() => expect(debug).toBeChecked());
  expect(within(dialog).getByRole('radio', { name: /^dcm2niix/ })).not.toBeChecked();
});

it("labels a session's runs by when and by whom they were launched", async () => {
  const api = sampleApi();
  const [s] = await someSessions(api, 1);
  await processList(api, [s]);
  const at = new Date(2026, 11, 11, 8, 25).getTime();
  api.runs = async () => [
    { id: 2, session: s.id, wrapperId: 4, at, launched: at, status: 'Complete', user: 'mlin' },
    {
      id: 1,
      session: s.id,
      wrapperId: 4,
      at,
      launched: at - 3600e3,
      status: 'Failed',
      user: 'arivera',
    },
  ];
  await openList(api);
  const row = await screen.findByText(s.label, {}, { timeout: 3000 });
  await act(async () => fireEvent.click(row));
  const runs = await screen.findByRole('generic', { name: 'Runs' }, { timeout: 3000 });
  const labels = within(runs)
    .getAllByRole('button', { name: /^Launched/ })
    .map((b) => b.querySelector('.run-what')!.textContent);
  expect(labels).toEqual([
    expect.stringMatching(/^Launched Dec 11, 8:25.*by mlin$/),
    expect.stringMatching(/^Launched Dec 11, 7:25.*by you$/),
  ]);
});

async function openSessionPage(api: Api, s: Session) {
  render(<App api={api} me={await api.me()} />);
  const project = await screen.findByText('Pulmonary Nodule Cohort', {}, { timeout: 3000 });
  await act(async () => fireEvent.click(project));
  const subjects = await screen.findByRole('listbox', { name: 'Subjects' }, { timeout: 3000 });
  const subject = await within(subjects).findByText(s.subjectLabel, {}, { timeout: 3000 });
  await act(async () => fireEvent.click(subject));
  const row = await screen.findByText(s.label, {}, { timeout: 3000 });
  await act(async () => fireEvent.click(row));
}

describe("a session's runs", () => {
  it('list every command run on the session, newest first, outside any worklist', async () => {
    const api = sampleApi();
    const [s] = await someSessions(api, 1);
    const scan = (await api.scans(s.id))[1];
    await api.launch(4, 'session', [{ session: s.id }], { command: 'ls' });
    await new Promise((r) => setTimeout(r, 20));
    await api.launch(9, 'scan', [{ session: s.id, scan: scan.id }]);
    await openSessionPage(api, s);
    const tab = await screen.findByRole('tab', { name: /^Runs/ }, { timeout: 3000 });
    await act(async () => fireEvent.click(tab));
    const runs = await screen.findByRole('generic', { name: 'Runs' }, { timeout: 3000 });
    await waitFor(() =>
      expect(within(runs).getAllByText(/debug-session|dcm2niix/)).toHaveLength(2),
    );
    const rows = within(runs).getAllByRole('button', { name: /^(debug-session|dcm2niix)/ });
    expect(rows[0]).toHaveAccessibleName(new RegExp(`^dcm2niix\\s*· Scan ${scan.id}`));
    expect(rows[1]).toHaveAccessibleName(/^debug-session\s*· Launched .* by you/);
  });

  it('show a launch from the session page at once, then its run', async () => {
    const api = sampleApi();
    const [s] = await someSessions(api, 1);
    await openSessionPage(api, s);
    const run = await screen.findByRole('button', { name: 'Run a command' }, { timeout: 3000 });
    await act(async () => fireEvent.click(run));
    const picker = await screen.findByRole('dialog', { name: `Run a command on ${s.label}` });
    const debug = await within(picker).findByRole('radio', { name: /^debug-session/ });
    await act(async () => fireEvent.click(debug));
    await act(async () => fireEvent.click(within(picker).getByRole('button', { name: 'Next' })));
    const dialog = await screen.findByRole('dialog', { name: 'Run debug-session' });
    await within(dialog).findByLabelText(/^command/, {}, { timeout: 3000 });
    await act(async () =>
      fireEvent.click(within(dialog).getByRole('button', { name: 'Launch on 1 session' })),
    );
    const panel = await screen.findByRole(
      'generic',
      { name: 'Runs on this session' },
      { timeout: 3000 },
    );
    expect(
      await within(panel).findByRole(
        'button',
        { name: /^debug-session\s*· Launched/ },
        { timeout: 4000 },
      ),
    ).toBeInTheDocument();
  });

  it('run again with the inputs a run ran with', async () => {
    const api = sampleApi();
    const [s] = await someSessions(api, 1);
    await api.launch(4, 'session', [{ session: s.id }], { command: 'ls /input' });
    api.runs = async () => [
      {
        id: 1,
        session: s.id,
        wrapperId: 4,
        commandId: 1,
        root: 'session',
        at: 1,
        launched: 1,
        status: 'Failed',
        user: 'arivera',
      },
    ];
    await openSessionPage(api, s);
    const tab = await screen.findByRole('tab', { name: /^Runs/ }, { timeout: 3000 });
    await act(async () => fireEvent.click(tab));
    const row = await screen.findByRole('button', { name: /^debug-session/ }, { timeout: 3000 });
    await act(async () => fireEvent.click(row));
    const again = await screen.findByRole('button', { name: 'Run again' }, { timeout: 3000 });
    await act(async () => fireEvent.click(again));
    const dialog = await screen.findByRole('dialog', { name: 'Run debug-session' });
    expect(await within(dialog).findByLabelText(/^command/, {}, { timeout: 3000 })).toHaveValue(
      'ls /input',
    );
  });
});

describe('the runs page', () => {
  const T = new Date(2026, 11, 11, 8, 0).getTime();
  const MIN = 60_000;
  async function withRuns(api: Api) {
    const [a, b] = await someSessions(api, 2);
    const run = (
      id: number,
      session: Session,
      launched: number,
      status: string,
      user = 'arivera',
      wrapperId = 4,
    ) => ({
      id,
      session: session.id,
      wrapperId,
      commandId: 1,
      root: 'session',
      at: launched,
      launched,
      status,
      user,
    });
    const runs = [
      run(1, a, T, 'Complete'),
      run(2, b, T + MIN, 'Failed'),
      run(3, a, T + 30 * MIN, 'Running'),
      run(4, b, T + 31 * MIN, 'Complete', 'mlin'),
    ];
    api.runs = async (p) => (p === 'PULM_NODULE' ? runs : []);
    return [a, b];
  }

  it('groups runs by launch, newest first, and filters them', async () => {
    const api = sampleApi();
    const [a, b] = await withRuns(api);
    render(<App api={api} me={await api.me()} />);
    await act(async () => fireEvent.click(await screen.findByRole('button', { name: 'Runs' })));
    const launches = await screen.findAllByRole(
      'region',
      { name: 'debug-session launch' },
      { timeout: 3000 },
    );
    expect(launches.map((l) => l.querySelector('.run-launch')!.textContent)).toEqual([
      expect.stringMatching(/1 run on 1 session · launched Dec 11, 8:31 AM by mlin$/),
      expect.stringMatching(/1 run on 1 session · launched Dec 11, 8:30 AM by you$/),
      expect.stringMatching(/2 runs on 2 sessions · launched Dec 11, 8:00 AM by you$/),
    ]);
    expect(within(launches[2]).getByRole('button', { name: 'Rerun 1 failed' })).toBeInTheDocument();
    expect(
      within(launches[1]).getByRole('button', { name: 'Cancel 1 running' }),
    ).toBeInTheDocument();
    await act(async () => fireEvent.click(screen.getByRole('tab', { name: 'Failed' })));
    const failed = screen.getAllByRole('region', { name: 'debug-session launch' });
    expect(failed).toHaveLength(1);
    await act(async () =>
      fireEvent.click(within(failed[0]).getByRole('button', { name: /2 runs/ })),
    );
    expect(within(failed[0]).getByText(b.label)).toBeInTheDocument();
    expect(within(failed[0]).queryByText(a.label)).not.toBeInTheDocument();
  });

  it('reruns the failed runs of a launch', async () => {
    const api = sampleApi();
    const [, b] = await withRuns(api);
    const launch = vi.spyOn(api, 'launch');
    render(<App api={api} me={await api.me()} />);
    await act(async () => fireEvent.click(await screen.findByRole('button', { name: 'Runs' })));
    const rerun = await screen.findByRole('button', { name: 'Rerun 1 failed' }, { timeout: 3000 });
    await waitFor(() => expect(rerun).toBeEnabled());
    await act(async () => fireEvent.click(rerun));
    const dialog = await screen.findByRole('dialog', { name: 'Run debug-session' });
    await within(dialog).findByLabelText(/^command/, {}, { timeout: 3000 });
    await act(async () =>
      fireEvent.click(within(dialog).getByRole('button', { name: 'Launch on 1 session' })),
    );
    await waitFor(() => expect(launch).toHaveBeenCalledWith(4, 'session', [{ session: b.id }], {}));
  });

  it("names a launch's rerun for what ended its runs", async () => {
    const api = sampleApi();
    const [a, b] = await someSessions(api, 2);
    const at = Date.now() - 60_000;
    const run = { wrapperId: 4, at, launched: at, user: 'alex', commandId: 1 };
    api.runs = async (p) =>
      p === a.project
        ? [
            { ...run, id: 1, session: a.id, status: 'Failed (Killed)' },
            { ...run, id: 2, session: b.id, status: 'Failed (Killed)' },
          ]
        : [];
    render(<App api={api} me={await api.me()} />);
    await act(async () => fireEvent.click(await screen.findByRole('button', { name: 'Runs' })));
    expect(
      await screen.findByRole('button', { name: 'Rerun 2 cancelled' }, { timeout: 3000 }),
    ).toBeInTheDocument();
  });

  it('reads at most 25 projects and says how many it left out', async () => {
    const api = sampleApi();
    const base = (await api.projects())[0];
    api.projects = async () =>
      Array.from({ length: 30 }, (_, n) => ({
        ...base,
        id: `P${n}`,
        name: `Project ${n}`,
        role: 'member' as const,
      }));
    const runs = vi.fn<Api['runs']>().mockResolvedValue([]);
    api.runs = runs;
    render(<App api={api} me={await api.me()} />);
    await act(async () => fireEvent.click(await screen.findByRole('button', { name: 'Runs' })));
    expect(
      await screen.findByText(
        /Runs from 25 projects you own or work in are listed; 5 more projects are left out/,
      ),
    ).toBeInTheDocument();
    await waitFor(() => expect(runs).toHaveBeenCalledTimes(25));
  });
});

it('runs a command on selected sessions and links to their runs', async () => {
  const api = sampleApi();
  const launch = vi.spyOn(api, 'launch');
  render(<App api={api} me={await api.me()} />);
  const project = await screen.findByText('Pulmonary Nodule Cohort', {}, { timeout: 3000 });
  await act(async () => fireEvent.click(project));
  const subjects = await screen.findByRole('listbox', { name: 'Subjects' }, { timeout: 3000 });
  const subject = await within(subjects).findByText('PN-0026', {}, { timeout: 3000 });
  await act(async () => fireEvent.click(subject));
  const list = await screen.findByRole('listbox', { name: 'Sessions' }, { timeout: 3000 });
  const boxes = await within(list).findAllByRole('checkbox', {}, { timeout: 3000 });
  fireEvent.click(boxes[0]);
  fireEvent.click(boxes[1]);
  const tray = screen.getByRole('region', { name: 'Selected sessions' });
  const run = within(tray).getByRole('button', { name: 'Run a command' });
  await waitFor(() => expect(run).toBeEnabled());
  await act(async () => fireEvent.click(run));
  const picker = await screen.findByRole('dialog', { name: 'Run a command on 2 sessions' });
  const debug = await within(picker).findByRole('radio', { name: /^debug-session/ });
  await act(async () => fireEvent.click(debug));
  await act(async () => fireEvent.click(within(picker).getByRole('button', { name: 'Next' })));
  const dialog = await screen.findByRole('dialog', { name: 'Run debug-session' });
  await within(dialog).findByLabelText(/^command/, {}, { timeout: 3000 });
  await act(async () =>
    fireEvent.click(within(dialog).getByRole('button', { name: 'Launch on 2 sessions' })),
  );
  const done = await screen.findByRole(
    'dialog',
    { name: 'Launched debug-session' },
    { timeout: 3000 },
  );
  expect(launch.mock.calls[0][2]).toHaveLength(2);
  expect(within(done).getByText(/^Launched 2 runs\./)).toBeInTheDocument();
  await act(async () =>
    fireEvent.click(within(done).getByRole('button', { name: 'See the runs' })),
  );
  expect(await screen.findByText(/^Runs of debug-session you launched since/)).toBeInTheDocument();
  const launches = await screen.findAllByRole(
    'region',
    { name: 'debug-session launch' },
    { timeout: 3000 },
  );
  expect(launches).toHaveLength(1);
  expect(within(launches[0]).getByText(/2 runs on 2 sessions/)).toBeInTheDocument();
});

describe('scan types', () => {
  it('offer commands written for the scan types the sessions hold', async () => {
    const api = sampleApi();
    const asked = vi.spyOn(api, 'commands');
    await api.createList({
      name: 'Debug runs',
      items: (await someSessions(api)).map((s) => ({ session: s.id })),
    });
    await openList(api);
    const change = await screen.findByRole('button', { name: 'Change task' }, { timeout: 3000 });
    await act(async () => fireEvent.click(change));
    const dialog = await screen.findByRole('dialog', { name: 'Change task' });
    await act(async () => fireEvent.click(within(dialog).getByLabelText(/Process/)));
    expect(
      await within(dialog).findByRole('radio', { name: /^dose-report/ }, { timeout: 3000 }),
    ).toBeInTheDocument();
    expect(asked).toHaveBeenCalledWith('PULM_NODULE', 'xnat:srScanData');
    expect(asked).toHaveBeenCalledWith('PULM_NODULE', 'xnat:ctScanData');
  });

  it("treat a scan type XNAT doesn't know as having no commands", async () => {
    const api = sampleApi();
    const [s] = await someSessions(api, 1);
    const custom = { ...s, xsiType: 'xnat:fooSessionData' };
    api.scans = async () => [];
    const asked = vi.spyOn(api, 'commands');
    const ctx = { api, me: await api.me(), projects: await api.projects() } as unknown as Ctx;
    render(<CommandPicker ctx={ctx} sessions={[custom]} command={null} setCommand={() => {}} />);
    expect(
      await screen.findByRole('radio', { name: /^debug-session/ }, { timeout: 3000 }),
    ).toBeInTheDocument();
    expect(asked).toHaveBeenCalledWith(s.project, 'xnat:fooScanData');
    expect(screen.queryByText('XNAT answered 500.')).not.toBeInTheDocument();
  });

  it("leave out scans whose type the command doesn't take, and say how many", async () => {
    const api = sampleApi();
    const [s] = await someSessions(api, 1);
    await processList(api, [s], { command: DCM });
    const scans = await api.scans(s.id);
    const dose = scans.filter((x) => x.xsiType === 'xnat:srScanData');
    expect(dose.length).toBeGreaterThan(0);
    const launch = vi.spyOn(api, 'launch');
    await openList(api);
    const button = await screen.findByRole(
      'button',
      { name: 'Launch on 1 session' },
      { timeout: 3000 },
    );
    await act(async () => fireEvent.click(button));
    const dialog = await screen.findByRole('dialog', { name: 'Run dcm2niix' });
    expect(
      await within(dialog).findByText(
        /more scans? matche?s?, but XNAT doesn't take (its|their) type for dcm2niix/,
        {},
        { timeout: 3000 },
      ),
    ).toBeInTheDocument();
    await within(dialog).findByLabelText(/^Write a BIDS sidecar/, {}, { timeout: 3000 });
    await act(async () =>
      fireEvent.click(within(dialog).getByRole('button', { name: 'Launch on 1 session' })),
    );
    await waitFor(() => expect(launch).toHaveBeenCalled(), { timeout: 3000 });
    const sent = launch.mock.calls[0][2].map((t) => t.scan);
    expect(sent).toEqual(scans.filter((x) => x.xsiType !== 'xnat:srScanData').map((x) => x.id));
    expect(
      await screen.findByText(
        new RegExp(`${dose.length} scans? left out: XNAT doesn't take`),
        {},
        { timeout: 3000 },
      ),
    ).toBeInTheDocument();
  });
});
