import {
  act,
  fireEvent,
  render,
  renderHook,
  screen,
  waitFor,
  within,
} from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import App from './App';
import type { Ctx } from './ctx';
import { PickCommand, RunSheet, TOO_LARGE, typeCheck } from './process';
import { ApiError } from './http';
import { RUN_NOTICE_MS, remember, useRunNotices } from './runs';
import { STARTING_AGAIN } from './runview';
import { ranAs, sampleApi as sampleSite } from './sample';
import type { Api, LaunchTarget, Scan, Session } from './types';

beforeEach(() => {
  localStorage.clear();
  localStorage.setItem('scout-data-explorer-sample-seeded', '1');
  window.matchMedia ??= (() => ({ matches: false })) as unknown as typeof window.matchMedia;
});
// The sample saves a worklist launch to this browser's storage half a second after it starts, so
// each test waits for its own launches to save before the next test writes its worklists.
const launching: Promise<unknown>[] = [];
const sampleApi = () => {
  const api = sampleSite();
  const launchList = api.launchList;
  api.launchList = (...args: Parameters<Api['launchList']>) => {
    const sent = launchList(...args);
    launching.push(sent.catch(() => undefined));
    return sent;
  };
  return api;
};
afterEach(async () => {
  await Promise.all(launching.splice(0));
  vi.useRealTimers();
});

const DEBUG = { wrapperId: 4, label: 'debug-session', root: 'session' };
/** A target of a launch that XNAT gave up on before a run. */
const gaveUp = (launch: string, session: string): LaunchTarget => ({
  launch,
  workflow: '1',
  session,
  project: 'PULM_NODULE',
  status: 'Failed (Command resolution)',
  phase: 'final',
  outcome: 'failed',
  made: false,
  reason: 'No such input',
});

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

/** Opens the run sheet from a button and shows its inputs. */
async function runSheet(button: RegExp | string, title: RegExp | string, show = true) {
  const open = await screen.findByRole('button', { name: button }, { timeout: 3000 });
  await act(async () => fireEvent.click(open));
  const dialog = await screen.findByRole('dialog', { name: title });
  if (show) {
    const change = await within(dialog).findByRole('button', { name: 'Change' }, { timeout: 3000 });
    await act(async () => fireEvent.click(change));
  }
  return dialog;
}

async function openItem(api: Api, s: Session) {
  await openList(api);
  const row = await screen.findByText(s.label, {}, { timeout: 3000 });
  await act(async () => fireEvent.click(row));
  return screen.findByRole('region', { name: 'Processing' }, { timeout: 3000 });
}

describe('a worklist launch a test made', () => {
  it('is still saving when that test ends', async () => {
    const api = sampleApi();
    const sessions = await someSessions(api, 1);
    const { id } = await processList(api, sessions);
    void api.launchList(id, [{ session: sessions[0].id }], {});
  });

  it("doesn't overwrite the next test's worklists", async () => {
    const api = sampleApi();
    const { id } = await processList(api, await someSessions(api, 1));
    await new Promise((r) => setTimeout(r, 700));
    const kept = JSON.parse(localStorage.getItem('scout-data-explorer-worklists') || '[]');
    expect(kept.map((w: { id: string }) => w.id)).toEqual([id]);
  });
});

describe('the run sheet', () => {
  it("says why XNAT couldn't say which scans take a command, and asks again", async () => {
    const api = sampleApi();
    const sessions = await someSessions(api);
    await processList(api, sessions, { command: DCM });
    const commands = api.commands;
    let down = true;
    api.commands = async (p, t) => {
      if (down) throw new ApiError(502, 'XNAT answered 502.');
      return commands(p, t);
    };
    await openList(api);
    const dialog = await runSheet('Run on 2 to do', 'Run dcm2niix on 2 sessions', false);
    expect(await within(dialog).findByText('XNAT answered 502.')).toBeInTheDocument();
    expect(within(dialog).queryByText(/No scan in the first sessions/)).toBeNull();
    down = false;
    await act(async () =>
      fireEvent.click(within(dialog).getByRole('button', { name: 'Try again' })),
    );
    await waitFor(() => expect(within(dialog).queryByText('XNAT answered 502.')).toBeNull());
  });
});

describe("asking XNAT whether a command takes a scan's type", () => {
  const scan = { id: '3', xsiType: 'xnat:mrScanData' } as Scan;

  it("fails, and asks again later, when XNAT doesn't answer, but not for a type it refuses", async () => {
    const commands = vi
      .fn<Api['commands']>()
      .mockRejectedValueOnce(new ApiError(502, 'XNAT answered 502.'))
      .mockResolvedValue([{ wrapperId: 4 } as never]);
    const fits = typeCheck({ commands } as unknown as Api, 4);
    await expect(fits('P1', scan)).rejects.toMatchObject({ status: 502 });
    await expect(fits('P1', scan)).resolves.toBe(true);
    const refused = vi.fn<Api['commands']>().mockRejectedValue(new ApiError(400, 'No.'));
    await expect(typeCheck({ commands: refused } as unknown as Api, 4)('P1', scan)).resolves.toBe(
      false,
    );
  });
});

describe('launching a command', () => {
  it('shows the inputs with their defaults and keeps the changed ones for the next launch', async () => {
    const api = sampleApi();
    const sessions = await someSessions(api);
    const { id } = await processList(api, sessions);
    const launch = vi.spyOn(api, 'launchList');
    await openList(api);
    const dialog = await runSheet('Run on 2 to do', 'Run debug-session on 2 sessions');
    expect(within(dialog).getByText(/Project defaults · 2 set/)).toBeInTheDocument();
    const command = within(dialog).getByLabelText(/^command/);
    expect(command).toHaveValue('echo hello world');
    expect(within(dialog).getByLabelText(/^output-file/)).toHaveValue('out.txt');
    fireEvent.change(command, { target: { value: 'ls /input' } });
    expect(within(dialog).getByText(/1 changed/)).toBeInTheDocument();
    await act(async () =>
      fireEvent.click(within(dialog).getByRole('button', { name: 'Run on 2 sessions' })),
    );
    await waitFor(() =>
      expect(launch).toHaveBeenCalledWith(
        id,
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
    const dialog = await runSheet('Run on 2 to do', 'Run debug-session on 2 sessions');
    const go = within(dialog).getByRole('button', { name: 'Run on 2 sessions' });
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
    const launch = vi.spyOn(api, 'launchList');
    await openList(api);
    const dialog = await runSheet('Run on 2 to do', 'Run debug-session on 2 sessions');
    expect(within(dialog).getByLabelText(/^command/)).toHaveValue('pwd');
    expect(within(dialog).getByLabelText(/^command/)).toBeDisabled();
    await act(async () =>
      fireEvent.click(within(dialog).getByRole('button', { name: 'Run on 2 sessions' })),
    );
    expect(launch.mock.calls[0][2]).toEqual({ command: 'pwd' });
  });

  it('skips sessions in projects where the reader collaborates, and says so', async () => {
    const api = sampleApi();
    const sessions = await someSessions(api);
    const projects = await api.projects();
    api.projects = async () =>
      projects.map((p) => (p.id === 'PULM_NODULE' ? { ...p, role: 'collaborator' as const } : p));
    await processList(api, sessions);
    await openList(api);
    const dialog = await runSheet('Run on 2 to do', 'Run debug-session on 2 sessions', false);
    expect(within(dialog).getByText("Collaborators can't run commands.")).toBeInTheDocument();
    expect(
      within(dialog).getByText('2 sessions skipped: you collaborate there'),
    ).toBeInTheDocument();
    expect(within(dialog).getByRole('button', { name: 'Run on 0 sessions' })).toBeDisabled();
  });
});

const DCM = { wrapperId: 9, label: 'dcm2niix', root: 'scan', level: 'scan' as const };

async function changeTaskToProcess(api: Api, project = 'PULM_NODULE') {
  const sessions = (await api.projectSessions(project, { size: 2 })).rows;
  const { id } = await api.createList({
    kind: 'qc',
    name: 'Debug runs',
    items: sessions.map((s) => ({ session: s.id })),
  });
  await openList(api);
  const change = await screen.findByRole('button', { name: 'Change task' }, { timeout: 3000 });
  await act(async () => fireEvent.click(change));
  const dialog = await screen.findByRole('dialog', { name: 'Change task' });
  await act(async () => fireEvent.click(within(dialog).getByLabelText(/Process/)));
  await within(dialog).findByRole('radio', { name: /^debug-session/ }, { timeout: 3000 });
  return { dialog, id };
}

describe('commands made for scans', () => {
  it('are offered beside session commands and keep their level', async () => {
    const api = sampleApi();
    const { dialog, id } = await changeTaskToProcess(api);
    const scanCommand = within(dialog).getByRole('radio', { name: /^dcm2niix.*Each scan$/ });
    await act(async () => fireEvent.click(scanCommand));
    await act(async () =>
      fireEvent.click(within(dialog).getByRole('button', { name: 'Change task' })),
    );
    await waitFor(async () => expect((await api.list(id)).command?.level).toBe('scan'));
  });

  it('find a command by what it does', async () => {
    const api = sampleApi();
    const { dialog } = await changeTaskToProcess(api);
    fireEvent.change(within(dialog).getByLabelText('Search commands'), {
      target: { value: 'nifti' },
    });
    const list = dialog.querySelector<HTMLElement>('.cmd-choice')!;
    expect(
      within(list)
        .getAllByRole('radio')
        .map((r) => r.closest('label')!.textContent),
    ).toEqual([expect.stringMatching(/^dcm2niix/)]);
  });

  it('launches from the worklist, which records who launched each session', async () => {
    const api = sampleApi();
    const sessions = await someSessions(api);
    const { id } = await processList(api, sessions);
    const launchList = vi.spyOn(api, 'launchList');
    const launch = vi.spyOn(api, 'launch');
    const update = vi.spyOn(api, 'updateList');
    await openList(api);
    const dialog = await runSheet('Run on 2 to do', 'Run debug-session on 2 sessions', false);
    await within(dialog).findByRole('button', { name: 'Change' }, { timeout: 3000 });
    await act(async () =>
      fireEvent.click(within(dialog).getByRole('button', { name: 'Run on 2 sessions' })),
    );
    await waitFor(() =>
      expect(launchList).toHaveBeenCalledWith(
        id,
        sessions.map((s) => ({ session: s.id })),
        {},
      ),
    );
    expect(launch).not.toHaveBeenCalledWith(4, 'session', expect.anything(), expect.anything());
    expect(update).not.toHaveBeenCalled();
    await waitFor(async () =>
      expect((await api.list(id)).items.map((i) => i.launchedBy)).toEqual(['arivera', 'arivera']),
    );
  });

  it('run on the scans the owner picks, and the choice is kept', async () => {
    const api = sampleApi();
    const sessions = await someSessions(api);
    const { id } = await processList(api, sessions, { command: DCM });
    const launch = vi.spyOn(api, 'launchList');
    await openList(api);
    const dialog = await runSheet('Run on 2 to do', 'Run dcm2niix on 2 sessions');
    fireEvent.change(within(dialog).getByLabelText('Scans'), { target: { value: 'lung, MIP' } });
    const scans = await Promise.all(sessions.map((s) => api.scans(s.id)));
    const picked = scans[0].filter((x) => /lung|mip/i.test(`${x.type} ${x.desc}`));
    expect(
      within(dialog).getByText(
        `${picked.length} of ${scans[0].length} scans in ${sessions[0].label}`,
      ),
    ).toBeInTheDocument();
    await act(async () =>
      fireEvent.click(within(dialog).getByRole('button', { name: 'Run on 2 sessions' })),
    );
    const targets = sessions.flatMap((s, n) =>
      scans[n]
        .filter((x) => /lung|mip/i.test(`${x.type} ${x.desc}`))
        .map((x) => ({ session: s.id, scan: x.id })),
    );
    await waitFor(() => expect(launch).toHaveBeenCalledWith(id, targets, {}));
    expect((await api.list(id)).command?.scans).toBe('lung, MIP');
  });

  it('offer no rerun for a session whose failed scan a later launch redid', async () => {
    let api = sampleApi();
    const me = await api.me();
    const [s, t] = await someSessions(api, 2);
    const [scan] = await api.scans(s.id);
    const [other] = await api.scans(t.id);
    const { id } = await processList(api, [s, t], { command: DCM });
    const lists = JSON.parse(localStorage.getItem('scout-data-explorer-worklists') || '[]');
    for (const w of lists)
      if (w.id === id)
        for (const i of w.items) {
          i.launchedBy = me.username;
          i.launchedAt = new Date().toISOString();
          i.launchId = 'L1';
          i.launchTargets = { launched: [i.id === s.id ? scan.id : other.id], refused: {} };
        }
    localStorage.setItem('scout-data-explorer-worklists', JSON.stringify(lists));
    api = sampleApi();
    const ran = (n: number, session: string, scanId: string, status: string, launch: string) => ({
      id: n,
      session,
      scan: scanId,
      wrapperId: DCM.wrapperId,
      at: n,
      launched: n,
      launch,
      workflow: String(n),
      ...ranAs(status),
    });
    api.runs = async () => [
      ran(1, s.id, scan.id, 'Failed', 'L1'),
      ran(3, s.id, scan.id, 'Complete', 'L9'),
      ran(2, t.id, other.id, 'Failed', 'L1'),
    ];
    api.launchTargets = async () => ({
      targets: [s, t].map((x, n) => ({
        ...gaveUp('L1', x.id),
        workflow: String(n + 1),
        made: true,
      })),
      fromHere: {},
    });
    const launch = vi.spyOn(api, 'launchList');
    await openList(api);
    const rerun = await screen.findByRole('button', { name: 'Rerun 1 failed' }, { timeout: 3000 });
    await act(async () => fireEvent.click(rerun));
    const dialog = await screen.findByRole('dialog', { name: 'Rerun dcm2niix' });
    await within(dialog).findByRole('button', { name: 'Change' }, { timeout: 3000 });
    await act(async () => fireEvent.click(within(dialog).getByRole('button', { name: /^Run on/ })));
    await waitFor(() =>
      expect(launch).toHaveBeenCalledWith(id, [{ session: t.id, scan: other.id }], {}),
    );
  });

  it.each([
    ['the overview', false],
    ["the session's panel", false],
    ['the overview', true],
    ["the session's panel", true],
  ])(
    'start again from %s only the scans XNAT has no workflow of yet, workflows read again: %s',
    async (from, polled) => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      let api = sampleApi();
      const me = await api.me();
      const [s] = await someSessions(api, 1);
      const [queued, missing] = await api.scans(s.id);
      const { id } = await processList(api, [s], { command: DCM });
      const lists = JSON.parse(localStorage.getItem('scout-data-explorer-worklists') || '[]');
      for (const w of lists)
        if (w.id === id)
          for (const i of w.items) {
            i.launchedBy = me.username;
            i.launchedAt = new Date().toISOString();
            i.launchId = 'L1';
            i.launchTargets = { launched: [queued.id, missing.id], refused: {} };
          }
      localStorage.setItem('scout-data-explorer-worklists', JSON.stringify(lists));
      api = sampleApi();
      const ran = (n: number, scan: string) => ({
        id: n,
        session: s.id,
        scan,
        wrapperId: DCM.wrapperId,
        at: n,
        launched: n,
        launch: 'L1',
        workflow: String(n),
        ...ranAs('Queued'),
      });
      const listed = (n: number) => ({
        ...gaveUp('L1', s.id),
        workflow: String(n),
        status: 'Queued',
        phase: 'live' as const,
        outcome: null,
        made: true,
        reason: '',
      });
      let both = false;
      api.runs = async () => [ran(1, queued.id), ...(both ? [ran(2, missing.id)] : [])];
      api.launchTargets = async () => ({
        targets: [listed(1), ...(both ? [listed(2)] : [])],
        fromHere: {},
      });
      const launch = vi.spyOn(api, 'launchList');
      let dialog: HTMLElement;
      if (from === 'the overview') {
        await openList(api);
        dialog = await runSheet('Run again on 1 starting', 'Run dcm2niix on 1 session', false);
      } else {
        const panel = await openItem(api, s);
        const again = await within(panel).findByRole(
          'button',
          { name: 'Run again' },
          { timeout: 3000 },
        );
        await act(async () => fireEvent.click(again));
        dialog = await screen.findByRole('dialog', { name: 'Run dcm2niix' });
      }
      expect(within(dialog).getByText(STARTING_AGAIN)).toBeInTheDocument();
      await within(dialog).findByRole('button', { name: 'Change' }, { timeout: 3000 });
      if (polled) {
        both = true;
        await act(() => vi.advanceTimersByTimeAsync(9000));
      }
      await act(async () =>
        fireEvent.click(within(dialog).getByRole('button', { name: /^Run on/ })),
      );
      await waitFor(() =>
        expect(launch).toHaveBeenCalledWith(id, [{ session: s.id, scan: missing.id }], {}),
      );
    },
  );

  it('offers no run where it is given none of the scans of its sessions', async () => {
    const api = sampleApi();
    const [s] = await someSessions(api, 1);
    const [scan] = await api.scans(s.id);
    const ctx = {
      api,
      me: await api.me(),
      projects: await api.projects(),
      toast: vi.fn(),
      watchRuns: vi.fn(),
    } as unknown as Ctx;
    const sheet = (only: Record<string, string[]>) => (
      <RunSheet
        ctx={ctx}
        sessions={[s]}
        command={DCM}
        only={only}
        onLaunched={vi.fn()}
        onClose={vi.fn()}
      />
    );
    const { rerender } = render(sheet({ [s.id]: [scan.id] }));
    const go = await screen.findByRole('button', { name: 'Run on 1 session' });
    await waitFor(() => expect(go).toBeEnabled(), { timeout: 3000 });
    rerender(sheet({ [s.id]: [] }));
    expect(screen.getByRole('button', { name: 'Run on 1 session' })).toBeDisabled();
  });

  it("show failed, and rerun, a scan whose workflow failed while XNAT's runs still say going", async () => {
    let api = sampleApi();
    const me = await api.me();
    const [s] = await someSessions(api, 1);
    const [scan] = await api.scans(s.id);
    const { id } = await processList(api, [s], { command: DCM });
    const lists = JSON.parse(localStorage.getItem('scout-data-explorer-worklists') || '[]');
    for (const w of lists)
      if (w.id === id)
        for (const i of w.items) {
          i.launchedBy = me.username;
          i.launchedAt = new Date().toISOString();
          i.launchId = 'L1';
          i.launchTargets = { launched: [scan.id], refused: {} };
        }
    localStorage.setItem('scout-data-explorer-worklists', JSON.stringify(lists));
    api = sampleApi();
    api.runs = async () => [
      {
        id: 1,
        session: s.id,
        scan: scan.id,
        wrapperId: DCM.wrapperId,
        at: 1,
        launched: 1,
        launch: 'L1',
        workflow: '1',
        ...ranAs('Running'),
      },
    ];
    api.launchTargets = async () => ({
      targets: [{ ...gaveUp('L1', s.id), status: 'Failed', made: true, reason: '' }],
      fromHere: {},
    });
    const launch = vi.spyOn(api, 'launchList');
    await openList(api);
    await screen.findByRole('button', { name: 'Rerun 1 failed' }, { timeout: 10000 });
    const row = screen.getByText(s.label).closest('tr')!;
    expect(within(row).getByText('Failed')).toBeInTheDocument();
    await act(async () => fireEvent.click(row));
    const panel = await screen.findByRole('region', { name: 'Processing' }, { timeout: 3000 });
    const ran = await within(panel).findByRole('button', {
      name: new RegExp(`^Scan ${scan.id}\\b`),
    });
    expect(within(ran.closest('tr')!).getByText('Failed')).toBeInTheDocument();
    await act(async () =>
      fireEvent.click(within(panel).getByRole('button', { name: 'Rerun unfinished scans' })),
    );
    const dialog = await screen.findByRole('dialog', { name: 'Run dcm2niix' });
    await within(dialog).findByRole('button', { name: 'Change' }, { timeout: 3000 });
    await act(async () => fireEvent.click(within(dialog).getByRole('button', { name: /^Run on/ })));
    await waitFor(() =>
      expect(launch).toHaveBeenCalledWith(id, [{ session: s.id, scan: scan.id }], {}),
    );
  }, 20000);

  it("rerun only the failed scans that the worklist's choice of scans takes", async () => {
    const api = sampleApi();
    const [s] = await someSessions(api, 1);
    const scans = await api.scans(s.id);
    const lung = scans.find((x) => /lung/i.test(`${x.type} ${x.desc}`))!;
    const other = scans.find((x) => !/lung/i.test(`${x.type} ${x.desc}`))!;
    await processList(api, [s], { command: { ...DCM, scans: 'lung' } });
    api.runs = async () =>
      [lung, other].map((x, n) => ({
        id: n + 1,
        session: s.id,
        wrapperId: DCM.wrapperId,
        scan: x.id,
        at: 1,
        launch: 'old',
        ...ranAs('Failed'),
      }));
    const launch = vi.spyOn(api, 'launchList');
    await openList(api);
    const dialog = await runSheet(/^Rerun 1 failed/, /^Rerun dcm2niix/);
    const go = within(dialog).getByRole('button', { name: /^Run on 1 session/ });
    await waitFor(() => expect(go).toBeEnabled());
    await act(async () => fireEvent.click(go));
    await waitFor(() => expect(launch).toHaveBeenCalled());
    expect(launch.mock.calls[0][1]).toEqual([{ session: s.id, scan: lung.id }]);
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
    const panel = await openItem(api, s);
    for (const x of scans.slice(0, 2))
      expect(
        await within(panel).findByRole('button', { name: new RegExp(`^Scan ${x.id}\\b`) }),
      ).toBeInTheDocument();
  });
});

describe('run logs', () => {
  async function openSession(api: Api, s: Session, status: string) {
    await processList(api, [s]);
    api.runs = async () => [
      { id: 7, session: s.id, wrapperId: 4, at: Date.now(), ...ranAs(status) },
    ];
    return openItem(api, s);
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
    const row = await within(panel).findByRole('button', { name: 'Session' }, { timeout: 3000 });
    await act(async () => fireEvent.click(row));
    expect(await within(panel).findByText('one')).toBeInTheDocument();
    await waitFor(() => expect(within(panel).getByText(/^one\s+two\s*$/)).toBeInTheDocument(), {
      timeout: 6000,
    });
    expect(log.mock.calls.map((c) => c.slice(1))).toEqual([
      ['stdout', null],
      ['stdout', 'a'],
    ]);
  }, 10000);

  it("keep following a live run's log after a read XNAT fails", async () => {
    const api = sampleApi();
    const [s] = await someSessions(api, 1);
    const log = vi
      .fn<Api['runLog']>()
      .mockRejectedValueOnce(new ApiError(502, 'XNAT answered 502.'))
      .mockResolvedValue({ text: 'back\n', since: null, done: true, whole: true, tooLarge: false });
    api.runLog = log;
    const panel = await openSession(api, s, 'Running');
    const row = await within(panel).findByRole('button', { name: 'Session' }, { timeout: 3000 });
    await act(async () => fireEvent.click(row));
    expect(await within(panel).findByText('XNAT answered 502.')).toBeInTheDocument();
    expect(await within(panel).findByText('back', {}, { timeout: 6000 })).toBeInTheDocument();
    expect(within(panel).queryByText('XNAT answered 502.')).toBeNull();
  }, 10000);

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

  it("open a failed run's log once the runs are read, though the session opened first", async () => {
    const api = sampleApi();
    const [s] = await someSessions(api, 1);
    await processList(api, [s]);
    let read: () => void = () => {};
    api.runs = () =>
      new Promise((ok) => {
        read = () =>
          ok([{ id: 7, session: s.id, wrapperId: 4, at: Date.now(), ...ranAs('Failed') }]);
      });
    api.runLog = async () => ({
      text: 'boom\n',
      since: null,
      done: true,
      whole: true,
      tooLarge: false,
    });
    const panel = await openItem(api, s);
    await act(async () => read());
    expect(await within(panel).findByText('boom')).toBeInTheDocument();
  });

  it("open each session's failed run as the reader moves to the next", async () => {
    const api = sampleApi();
    const [s, t] = await someSessions(api, 2);
    await processList(api, [s, t]);
    api.runs = async () =>
      [s, t].map((x, n) => ({
        id: 7 + n,
        session: x.id,
        wrapperId: 4,
        at: Date.now(),
        ...ranAs('Failed'),
      }));
    api.runLog = async (id) => ({
      text: id === 7 ? 'boom A\n' : 'boom B\n',
      since: null,
      done: true,
      whole: true,
      tooLarge: false,
    });
    const panel = await openItem(api, s);
    expect(await within(panel).findByText('boom A')).toBeInTheDocument();
    await act(async () => fireEvent.click(screen.getByRole('button', { name: 'Next' })));
    const next = await screen.findByRole('region', { name: 'Processing' });
    expect(await within(next).findByText('boom B', {}, { timeout: 3000 })).toBeInTheDocument();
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
        ...ranAs('Failed'),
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
    const panel = await openItem(api, s);
    expect(await within(panel).findByText('boom')).toBeInTheDocument();
    expect(within(panel).getByText('Log', { selector: '.label' })).toBeInTheDocument();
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

  it('leave out the link to XNAT without the legacy-xnat role', async () => {
    const api = sampleApi();
    const me = await api.me();
    api.me = async () => ({ ...me, legacyXnat: false });
    const [s] = await someSessions(api, 1);
    api.runLog = async () => ({ text: '', since: null, done: true, whole: true, tooLarge: true });
    const panel = await openSession(api, s, 'Failed');
    expect(await within(panel).findByText(/This log is over 1 MiB/)).toBeInTheDocument();
    expect(within(panel).queryByText('Open it in XNAT')).toBeNull();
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
    const panel = await openItem(api, s);
    const row = await within(panel).findByRole('button', { name: 'Session' }, { timeout: 3000 });
    await act(async () => fireEvent.click(row));
    await act(async () => fireEvent.click(within(panel).getByRole('button', { name: 'Cancel' })));
    expect(ask).toHaveBeenCalledWith('Cancel this run?');
    await waitFor(() => expect(kill).toHaveBeenCalledWith(s.project, 1));
    expect(
      (await within(panel).findAllByText('Cancelled', {}, { timeout: 3000 })).length,
    ).toBeGreaterThan(0);
    ask.mockRestore();
  });

  it('show a run stopped on request as cancelled, as XNAT names it', async () => {
    const api = sampleApi();
    const [s] = await someSessions(api, 1);
    await processList(api, [s]);
    api.runs = async () => [
      { id: 7, session: s.id, wrapperId: 4, at: Date.now(), ...ranAs('Failed (Killed)') },
    ];
    const panel = await openItem(api, s);
    expect(await within(panel).findByText('Cancelled', {}, { timeout: 3000 })).toBeInTheDocument();
  });

  it("stops only the worklist's own running runs and says what XNAT refused", async () => {
    const api = sampleApi();
    const sessions = await someSessions(api, 3);
    const { id } = await processList(api, sessions);
    await api.launchList(
      id,
      sessions.map((s) => ({ session: s.id })),
      {},
    );
    const project = sessions[0].project;
    const before = new Set((await api.runs(project)).map((r) => r.id));
    await api.launch(4, 'session', [{ session: sessions[0].id }]);
    const outside = (await api.runs(project)).find((r) => !before.has(r.id))!;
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
    expect(api.kill).not.toHaveBeenCalledWith(project, outside.id);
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
    const panel = await screen.findByRole('region', { name: 'Processing' }, { timeout: 3000 });
    const rows = await within(panel).findAllByRole('button', { name: 'Session' });
    expect(rows).toHaveLength(2);
    await act(async () => fireEvent.click(rows[1]));
    await act(async () => fireEvent.click(within(panel).getByText('Inputs and history')));
    expect(await within(panel).findByText('busybox:latest')).toBeInTheDocument();
    expect(within(panel).getByText('ls /input')).toBeInTheDocument();
    expect(within(panel).queryByText(`/archive/experiments/${s.id}`)).not.toBeInTheDocument();
    expect(within(panel).getByText('Created')).toBeInTheDocument();
  });

  it("say so when another person's run details are hidden", async () => {
    const api = sampleApi();
    const [s] = await someSessions(api, 1);
    await processList(api, [s]);
    api.runs = async () => [
      { id: 7, session: s.id, wrapperId: 4, at: Date.now(), ...ranAs('Complete'), user: 'mlin' },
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
    const panel = await openItem(api, s);
    const row = await within(panel).findByRole('button', { name: 'Session' }, { timeout: 3000 });
    await act(async () => fireEvent.click(row));
    await act(async () => fireEvent.click(within(panel).getByText('Inputs and history')));
    expect(await within(panel).findByText('Details hidden.')).toBeInTheDocument();
    expect(within(row.closest('tr')!).getByText('mlin')).toBeInTheDocument();
  });
});

describe('shared processing worklists', () => {
  // Marks items as launched from the worklist by someone, as the server would keep it: in a bulk
  // launch XNAT has made no run of yet, or, with XNAT's reason, as one XNAT started nothing on.
  function launchedBy(id: string, who: Record<string, [string, number, string?]>) {
    const lists = JSON.parse(localStorage.getItem('scout-data-explorer-worklists') || '[]');
    for (const w of lists)
      if (w.id === id)
        for (const i of w.items)
          if (who[i.id]) {
            const [by, ago, refused] = who[i.id];
            i.launchedBy = by;
            i.launchedAt = new Date(Date.now() - ago).toISOString();
            i.launchId = refused ? null : 'bulk-elsewhere';
            i.launchError = refused ?? null;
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
      await screen.findByRole('button', { name: 'Run on 1 to do' }, { timeout: 3000 }),
    ).toBeInTheDocument();
    const row = screen.getByText(sessions[0].label).closest('tr')!;
    expect(within(row).getByText('Starting')).toBeInTheDocument();
    expect(within(row).getByText('Mei Lin')).toBeInTheDocument();
    expect(screen.getByRole('columnheader', { name: 'Launched by' })).toBeInTheDocument();
  });

  it("wait as long as XNAT takes for your own launch, and offer to rerun one it didn't start", async () => {
    let api = sampleApi();
    const me = await api.me();
    const sessions = await someSessions(api, 2);
    const { id } = await processList(api, sessions);
    launchedBy(id, {
      [sessions[0].id]: [me.username, 30 * 60_000],
      [sessions[1].id]: [me.username, 30_000, 'No such input'],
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
    expect(screen.queryByRole('button', { name: /^Run on \d+ to do/ })).not.toBeInTheDocument();
  });

  it('offer to run again a session still starting, counted with a warning', async () => {
    let api = sampleApi();
    const me = await api.me();
    const sessions = await someSessions(api, 2);
    const { id } = await processList(api, sessions);
    launchedBy(id, { [sessions[0].id]: [me.username, 30 * 60_000] });
    api = sampleApi();
    const launch = vi.spyOn(api, 'launchList');
    await openList(api);
    const again = await screen.findByRole(
      'button',
      { name: 'Run again on 1 starting' },
      { timeout: 3000 },
    );
    await act(async () => fireEvent.click(again));
    const dialog = await screen.findByRole('dialog', { name: 'Run debug-session on 1 session' });
    expect(within(dialog).getByText(STARTING_AGAIN)).toBeInTheDocument();
    await within(dialog).findByRole('button', { name: 'Change' }, { timeout: 3000 });
    await act(async () =>
      fireEvent.click(within(dialog).getByRole('button', { name: 'Run on 1 session' })),
    );
    await waitFor(() => expect(launch).toHaveBeenCalledWith(id, [{ session: sessions[0].id }], {}));
  });

  it('offer no cancel, and count nothing running, where runs listed going ended in their workflows', async () => {
    let api = sampleApi();
    const me = await api.me();
    const sessions = await someSessions(api, 3);
    const { id } = await processList(api, sessions);
    const lists = JSON.parse(localStorage.getItem('scout-data-explorer-worklists') || '[]');
    for (const w of lists)
      if (w.id === id)
        for (const i of w.items) {
          i.launchedBy = me.username;
          i.launchedAt = new Date().toISOString();
          i.launchId = 'L1';
        }
    localStorage.setItem('scout-data-explorer-worklists', JSON.stringify(lists));
    api = sampleApi();
    const listed = vi.fn(async () =>
      sessions.map((s, n) => ({
        id: n + 1,
        session: s.id,
        wrapperId: DEBUG.wrapperId,
        at: 1,
        launched: 1,
        launch: 'L1',
        workflow: String(n + 1),
        ...ranAs('Running'),
      })),
    );
    api.runs = listed;
    api.launchTargets = async () => ({
      targets: sessions.map((s, n) => ({
        ...gaveUp('L1', s.id),
        workflow: String(n + 1),
        status: 'Complete',
        outcome: 'complete' as const,
        made: true,
        reason: '',
      })),
      fromHere: {},
    });
    await openList(api);
    await waitFor(() => expect(listed).toHaveBeenCalled(), { timeout: 10000 });
    await waitFor(
      () =>
        expect(
          sessions.map((s) =>
            within(screen.getByText(s.label).closest('tr')!).queryByText('Complete'),
          ),
        ).not.toContain(null),
      { timeout: 10000 },
    );
    await act(() => new Promise((r) => setTimeout(r, 100)));
    expect(screen.queryByRole('button', { name: /^Cancel \d+ running/ })).not.toBeInTheDocument();
    expect(screen.queryByText('Running')).not.toBeInTheDocument();
  }, 20000);

  it("offer to run again on a session's page while it is still starting", async () => {
    let api = sampleApi();
    const me = await api.me();
    const [s] = await someSessions(api, 1);
    const { id } = await processList(api, [s]);
    launchedBy(id, { [s.id]: [me.username, 30 * 60_000] });
    api = sampleApi();
    const panel = await openItem(api, s);
    const again = await within(panel).findByRole(
      'button',
      { name: 'Run again' },
      { timeout: 3000 },
    );
    await act(async () => fireEvent.click(again));
    const dialog = await screen.findByRole('dialog', { name: 'Run debug-session' });
    expect(within(dialog).getByText(STARTING_AGAIN)).toBeInTheDocument();
  });

  it("say why XNAT didn't start a launch", async () => {
    let api = sampleApi();
    const me = await api.me();
    const [s] = await someSessions(api, 1);
    const { id } = await processList(api, [s]);
    launchedBy(id, { [s.id]: [me.username, 30_000, 'No such input'] });
    api = sampleApi();
    const panel = await openItem(api, s);
    expect(
      await within(panel).findByText(/but it didn't start: No such input/),
    ).toBeInTheDocument();
  });

  it.each([true, false])(
    "link a launch that didn't start to the legacy view only with the legacy-xnat role (%s)",
    async (legacyXnat) => {
      let api = sampleApi();
      const me = await api.me();
      const [s] = await someSessions(api, 1);
      const { id } = await processList(api, [s]);
      launchedBy(id, { [s.id]: [me.username, 30_000, 'No such input'] });
      api = sampleApi();
      api.me = async () => ({ ...me, legacyXnat });
      const panel = await openItem(api, s);
      expect(await within(panel).findByText(/but it didn't start/)).toBeInTheDocument();
      expect(!!within(panel).queryByRole('link', { name: 'See why in the legacy view' })).toBe(
        legacyXnat,
      );
    },
  );
});

describe("a worklist whose project's runs XNAT fails to list", () => {
  it('names the project and offers to run only on the sessions it knows', async () => {
    const api = sampleApi();
    const [a] = await someSessions(api, 1);
    const [b] = (await api.projectSessions('LIRADS', { size: 1 })).rows;
    await processList(api, [a, b]);
    const runs = api.runs;
    api.runs = async (p) => {
      if (p === 'LIRADS') throw new Error('XNAT answered 502.');
      return runs(p);
    };
    await openList(api);
    expect(
      await screen.findByText('XNAT did not list the runs in LIRADS.', {}, { timeout: 3000 }),
    ).toBeInTheDocument();
    expect(
      await screen.findByRole('button', { name: 'Run on 1 to do' }, { timeout: 3000 }),
    ).toBeInTheDocument();
  });
});

describe("a worklist session whose runs aren't known", () => {
  it.each([
    ['while they load', () => new Promise<never>(() => {}), 'Reading the runs…'],
    [
      'after XNAT fails to list them',
      () => Promise.reject(new Error('XNAT answered 502.')),
      'XNAT answered 502.',
    ],
  ])('offers no run %s', async (_, runs, says) => {
    const api = sampleApi();
    const [s] = await someSessions(api, 1);
    await processList(api, [s]);
    api.runs = runs;
    const panel = await openItem(api, s);
    expect(await within(panel).findByText(says)).toBeInTheDocument();
    expect(within(panel).queryByText('Not run yet.')).toBeNull();
    expect(within(panel).queryByRole('button', { name: 'Run on this session' })).toBeNull();
  });
});

describe('a worklist launch XNAT gave up on before a run', () => {
  it("says it didn't start, with XNAT's reason, and offers to rerun it", async () => {
    let api = sampleApi();
    const me = await api.me();
    const [s, t] = await someSessions(api, 2);
    const { id } = await processList(api, [s, t]);
    const lists = JSON.parse(localStorage.getItem('scout-data-explorer-worklists') || '[]');
    const at = new Date().toISOString();
    for (const w of lists)
      if (w.id === id)
        for (const i of w.items) {
          i.launchedBy = me.username;
          i.launchedAt = at;
          i.launchId = 'bulk-1';
        }
    localStorage.setItem('scout-data-explorer-worklists', JSON.stringify(lists));
    api = sampleApi();
    api.launchTargets = vi.fn(async () => ({ targets: [gaveUp('bulk-1', s.id)], fromHere: {} }));
    await openList(api);
    const row = (await screen.findByText(s.label, {}, { timeout: 3000 })).closest('tr')!;
    expect(
      await within(row).findByText('Did not start', {}, { timeout: 3000 }),
    ).toBeInTheDocument();
    expect(
      within(screen.getByText(t.label).closest('tr')!).getByText('Starting'),
    ).toBeInTheDocument();
    expect(api.launchTargets).toHaveBeenCalledWith(['bulk-1'], at);
    expect(
      await screen.findByRole('button', { name: 'Rerun 1 failed' }, { timeout: 3000 }),
    ).toBeInTheDocument();
    await act(async () => fireEvent.click(row));
    const panel = await screen.findByRole('region', { name: 'Processing' }, { timeout: 3000 });
    expect(
      await within(panel).findByText(/but it didn't start: No such input/),
    ).toBeInTheDocument();
  });
});

describe('more ways to launch', () => {
  it('runs a command on one session from its own page', async () => {
    const api = sampleApi();
    const [s] = await someSessions(api, 1);
    const launch = vi.spyOn(api, 'launch');
    await openSessionPage(api, s);
    await pickFromRunMenu(/^debug-session/);
    const dialog = await screen.findByRole('dialog', { name: 'Run on 1 session' });
    await within(dialog).findByRole('button', { name: 'Change' }, { timeout: 3000 });
    await act(async () =>
      fireEvent.click(within(dialog).getByRole('button', { name: 'Run on 1 session' })),
    );
    await waitFor(
      () => expect(launch).toHaveBeenCalledWith(4, 'session', [{ session: s.id }], {}),
      { timeout: 3000 },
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
        ...ranAs('Complete'),
      }));
    await openList(api);
    const dialog = await runSheet('Run again on 2', 'Run debug-session on 2 sessions', false);
    expect(within(dialog).getByText(/already has a complete run/)).toBeInTheDocument();
  });

  it('says plainly when a launch is too large to send', async () => {
    const api = sampleApi();
    const sessions = await someSessions(api);
    await processList(api, sessions);
    api.launchList = async () => {
      throw new ApiError(413, 'Request too large.');
    };
    await openList(api);
    const dialog = await runSheet('Run on 2 to do', 'Run debug-session on 2 sessions', false);
    await within(dialog).findByRole('button', { name: 'Change' }, { timeout: 3000 });
    await act(async () =>
      fireEvent.click(within(dialog).getByRole('button', { name: 'Run on 2 sessions' })),
    );
    expect(await screen.findByText(TOO_LARGE)).toBeInTheDocument();
  });

  it('sends every run to XNAT in one request', async () => {
    const api = sampleApi();
    const ids: string[] = [];
    for (const p of ['PULM_NODULE', 'LIRADS', 'LIVER_METS'])
      ids.push(...(await api.projectSessions(p, { size: 250 })).rows.map((s) => s.id));
    const projects = await api.projects();
    api.projects = async () => projects.map((p) => ({ ...p, role: 'member' as const }));
    const { id } = await api.createList({
      name: 'Debug runs',
      kind: 'process',
      command: DEBUG,
      items: ids.slice(0, 250).map((session) => ({ session })),
    });
    const launch = vi.spyOn(api, 'launchList');
    await openList(api);
    const button = await screen.findByRole(
      'button',
      { name: 'Run on 250 to do' },
      { timeout: 5000 },
    );
    await act(async () => fireEvent.click(button));
    const dialog = await screen.findByRole('dialog', { name: 'Run debug-session on 250 sessions' });
    await within(dialog).findByRole('button', { name: 'Change' }, { timeout: 3000 });
    await act(async () =>
      fireEvent.click(within(dialog).getByRole('button', { name: 'Run on 250 sessions' })),
    );
    await waitFor(() => expect(launch).toHaveBeenCalledTimes(1), { timeout: 5000 });
    expect(launch.mock.calls[0][1]).toHaveLength(250);
    await waitFor(async () =>
      expect((await api.list(id)).items.filter((i) => i.launchedBy).length).toBe(250),
    );
  }, 30000);
});

describe("a project's Processing tab", () => {
  async function openTab(api: Api) {
    render(<App api={api} me={await api.me()} />);
    const project = await screen.findByText('Pulmonary Nodule Cohort', {}, { timeout: 3000 });
    await act(async () => fireEvent.click(project));
    const tab = await screen.findByRole('tab', { name: 'Processing' }, { timeout: 3000 });
    await act(async () => fireEvent.click(tab));
    return screen.findByRole('table', {}, { timeout: 3000 });
  }

  it("lists the project's commands and sets their defaults for owners", async () => {
    const api = sampleApi();
    const save = vi.spyOn(api, 'saveCommandDefaults');
    const table = await openTab(api);
    const row = (await within(table).findByText('debug-session')).closest('tr')!;
    expect(await within(row).findByText('Image sessions')).toBeInTheDocument();
    const dcm = (await within(table).findByText('dcm2niix')).closest('tr')!;
    expect(await within(dcm).findByText('MR, CT and PET scans')).toBeInTheDocument();
    await act(async () => fireEvent.click(within(row).getByRole('button', { name: 'Defaults' })));
    const editor = await screen.findByRole('region', { name: 'debug-session defaults' });
    const command = await within(editor).findByLabelText(/^command/, {}, { timeout: 3000 });
    fireEvent.change(command, { target: { value: 'pwd' } });
    await act(async () => fireEvent.click(within(editor).getByRole('button', { name: 'Save' })));
    await waitFor(() => expect(save).toHaveBeenCalledWith('PULM_NODULE', 4, { command: 'pwd' }));
    await waitFor(() => expect(within(editor).getByLabelText(/^command/)).toHaveValue('pwd'));
  });

  it('asks for the first page of sessions, as the server numbers them', async () => {
    const api = sampleApi();
    const read = vi.spyOn(api, 'projectSessions');
    const table = await openTab(api);
    await within(table).findByText('debug-session');
    for (const [, q] of read.mock.calls) expect(q.page ?? 1).toBeGreaterThanOrEqual(1);
  });

  it("shows why it couldn't read the sessions, not that there are no commands", async () => {
    const api = sampleApi();
    render(<App api={api} me={await api.me()} />);
    const project = await screen.findByText('Pulmonary Nodule Cohort', {}, { timeout: 3000 });
    await act(async () => fireEvent.click(project));
    const tab = await screen.findByRole('tab', { name: 'Processing' }, { timeout: 3000 });
    vi.spyOn(api, 'projectSessions').mockRejectedValue(new ApiError(502, 'XNAT is not answering.'));
    await act(async () => fireEvent.click(tab));
    expect(await screen.findByRole('alert')).toHaveTextContent('XNAT is not answering.');
    expect(screen.queryByText(/No commands/)).not.toBeInTheDocument();
  });

  it('is only for owners', async () => {
    const api = sampleApi();
    render(<App api={api} me={await api.me()} />);
    const project = await screen.findByText('Liver Mets Segmentation', {}, { timeout: 3000 });
    await act(async () => fireEvent.click(project));
    await screen.findByRole('tab', { name: 'People' }, { timeout: 3000 });
    expect(screen.queryByRole('tab', { name: 'Processing' })).not.toBeInTheDocument();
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

it("names who launched a session's runs", async () => {
  const api = sampleApi();
  const [s] = await someSessions(api, 1);
  await processList(api, [s]);
  const at = new Date(2026, 11, 11, 8, 25).getTime();
  api.runs = async () => [
    { id: 2, session: s.id, wrapperId: 4, at, launched: at, ...ranAs('Complete'), user: 'mlin' },
    {
      id: 1,
      session: s.id,
      wrapperId: 4,
      at,
      launched: at - 3600e3,
      ...ranAs('Complete'),
      user: 'arivera',
    },
  ];
  const panel = await openItem(api, s);
  const rows = await within(panel).findAllByRole('button', { name: 'Session' }, { timeout: 3000 });
  expect(rows.map((r) => within(r.closest('tr')!).getAllByRole('cell')[2].textContent)).toEqual([
    'mlin',
    'You',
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

/** Picks a command from the Run menu. */
async function pickFromRunMenu(name: RegExp, scope: HTMLElement = document.body) {
  const run = await within(scope).findByRole('button', { name: 'Run' }, { timeout: 3000 });
  await waitFor(() => expect(run).toBeEnabled());
  await act(async () => fireEvent.click(run));
  const menu = await screen.findByRole('menu');
  const item = await within(menu).findByRole('menuitem', { name }, { timeout: 3000 });
  await act(async () => fireEvent.click(item));
}

describe('a launch from a selection', () => {
  it('clears the selection once the launch is sent', async () => {
    const api = sampleApi();
    const [s] = await someSessions(api, 1);
    const launch = vi.spyOn(api, 'launch');
    render(<App api={api} me={await api.me()} />);
    const project = await screen.findByText('Pulmonary Nodule Cohort', {}, { timeout: 3000 });
    await act(async () => fireEvent.click(project));
    const subjects = await screen.findByRole('listbox', { name: 'Subjects' }, { timeout: 3000 });
    const subject = await within(subjects).findByText(s.subjectLabel, {}, { timeout: 3000 });
    await act(async () => fireEvent.click(subject));
    const sessions = await screen.findByRole('listbox', { name: 'Sessions' }, { timeout: 3000 });
    const pick = await within(sessions).findByRole(
      'checkbox',
      { name: `Select ${s.label}` },
      { timeout: 3000 },
    );
    await act(async () => fireEvent.click(pick));
    const tray = await screen.findByRole('region', { name: 'Selected sessions' });
    await pickFromRunMenu(/^debug-session/, tray);
    const dialog = await screen.findByRole('dialog', { name: 'Run on 1 session' });
    await within(dialog).findByRole('button', { name: 'Change' }, { timeout: 3000 });
    expect(screen.getByRole('region', { name: 'Selected sessions' })).toBeInTheDocument();
    await act(async () =>
      fireEvent.click(within(dialog).getByRole('button', { name: 'Run on 1 session' })),
    );
    await waitFor(() => expect(launch).toHaveBeenCalled());
    await waitFor(() =>
      expect(screen.queryByRole('region', { name: 'Selected sessions' })).not.toBeInTheDocument(),
    );
  });
});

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
    const table = await screen.findByRole('table', {}, { timeout: 3000 });
    await waitFor(() =>
      expect(within(table).getAllByRole('button', { name: /debug-session|dcm2niix/ })).toHaveLength(
        2,
      ),
    );
    const rows = within(table).getAllByRole('row').slice(1);
    expect(rows[0]).toHaveTextContent(new RegExp(`^dcm2niix${scan.id}`));
    expect(rows[1]).toHaveTextContent(/^debug-sessionSession/);
    expect(within(rows[1]).getByText('You')).toBeInTheDocument();
  });

  it('show a launch from the session page at once, then its run', async () => {
    const api = sampleApi();
    const [s] = await someSessions(api, 1);
    await openSessionPage(api, s);
    await pickFromRunMenu(/^debug-session/);
    const dialog = await screen.findByRole('dialog', { name: 'Run on 1 session' });
    await within(dialog).findByRole('button', { name: 'Change' }, { timeout: 3000 });
    await act(async () =>
      fireEvent.click(within(dialog).getByRole('button', { name: 'Run on 1 session' })),
    );
    const table = await screen.findByRole('table', {}, { timeout: 4000 });
    expect(
      await within(table).findByRole('button', { name: 'debug-session' }, { timeout: 4000 }),
    ).toBeInTheDocument();
  });

  async function launchFromSessionPage(api: Api, s: Session) {
    await openSessionPage(api, s);
    await pickFromRunMenu(/^debug-session/);
    const dialog = await screen.findByRole('dialog', { name: 'Run on 1 session' });
    await within(dialog).findByRole('button', { name: 'Change' }, { timeout: 3000 });
    await act(async () =>
      fireEvent.click(within(dialog).getByRole('button', { name: 'Run on 1 session' })),
    );
  }
  const launchedAs =
    (s: Session, ids: Record<string, string>, refused = {}) =>
    async () => ({
      launched: Object.keys(ids).length,
      failed: Object.keys(refused).length,
      messages: Object.values(refused) as string[],
      sessions: Object.keys(ids),
      launchIds: ids,
      refused,
    });

  it("wait for the launch's own run by its launch ID, not an older run of its command", async () => {
    const api = sampleApi();
    const [s] = await someSessions(api, 1);
    const now = Date.now();
    const older = {
      id: 1,
      session: s.id,
      wrapperId: 4,
      commandId: 1,
      root: 'session',
      at: now,
      launched: now,
      ...ranAs('Complete'),
      user: 'arivera',
      launch: 'bulk-old',
    };
    let shown = [older];
    api.runs = async () => shown;
    api.launch = launchedAs(s, { [s.id]: 'bulk-new' });
    await launchFromSessionPage(api, s);
    expect(
      await screen.findByText('debug-session: waiting to start.', {}, { timeout: 4000 }),
    ).toBeInTheDocument();
    shown = [{ ...older, id: 2, ...ranAs('Running'), launch: 'bulk-new' }, older];
    await waitFor(
      () => expect(screen.queryByText('debug-session: waiting to start.')).not.toBeInTheDocument(),
      { timeout: 10000 },
    );
  }, 20000);

  it('stop asking about a launch from the session page once its run ended, its workflow finalizing', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const api = sampleApi();
      const [s] = await someSessions(api, 1);
      const now = Date.now();
      api.runs = async () => [
        {
          id: 2,
          session: s.id,
          wrapperId: 4,
          commandId: 1,
          root: 'session',
          at: now,
          launched: now,
          ...ranAs('Complete'),
          user: 'arivera',
          launch: 'bulk-new',
          workflow: '7',
        },
      ];
      api.launch = launchedAs(s, { [s.id]: 'bulk-new' });
      const launchTargets = vi.fn<Api['launchTargets']>(async () => ({
        targets: [
          {
            ...gaveUp('bulk-new', s.id),
            workflow: '7',
            status: 'Finalizing',
            phase: 'live',
            outcome: null,
            made: true,
            reason: '',
          },
        ],
        fromHere: {},
      }));
      api.launchTargets = launchTargets;
      await launchFromSessionPage(api, s);
      await waitFor(() => expect(launchTargets).toHaveBeenCalled(), { timeout: 4000 });
      await act(() => vi.advanceTimersByTimeAsync(500));
      const asked = launchTargets.mock.calls.length;
      await act(() => vi.advanceTimersByTimeAsync(7000));
      expect(launchTargets.mock.calls.length).toBe(asked);
    } finally {
      vi.useRealTimers();
    }
  });

  it('say why XNAT gave up on a launch from the session page before its run', async () => {
    const api = sampleApi();
    const [s] = await someSessions(api, 1);
    api.runs = async () => [];
    api.launch = launchedAs(s, { [s.id]: 'bulk-new' });
    api.launchTargets = vi.fn(async () => ({ targets: [gaveUp('bulk-new', s.id)], fromHere: {} }));
    await launchFromSessionPage(api, s);
    expect(
      await screen.findByText(
        "debug-session: launched, but it didn't start: No such input",
        {},
        {
          timeout: 4000,
        },
      ),
    ).toBeInTheDocument();
    expect(api.launchTargets).toHaveBeenCalledWith(['bulk-new'], expect.any(String));
    expect(screen.queryByText('debug-session: waiting to start.')).not.toBeInTheDocument();
  });

  it('keep waiting while XNAT has given up on only some scans of the launch', async () => {
    const api = sampleApi();
    const [s] = await someSessions(api, 1);
    api.runs = async () => [];
    api.launch = async () => ({
      launched: 2,
      failed: 0,
      messages: [],
      sessions: [s.id],
      launchIds: { [s.id]: 'bulk-new' },
      refused: {},
      scans: { [s.id]: { launched: ['1', '2'], refused: {} } },
    });
    api.launchTargets = vi.fn(async () => ({ targets: [gaveUp('bulk-new', s.id)], fromHere: {} }));
    await launchFromSessionPage(api, s);
    expect(
      await screen.findByText('debug-session: waiting to start.', {}, { timeout: 4000 }),
    ).toBeInTheDocument();
    expect(
      await screen.findByText("debug-session: 1 run didn't start: No such input"),
    ).toBeInTheDocument();
  }, 15000);

  it('say at once why XNAT refused a launch from the session page', async () => {
    const api = sampleApi();
    const [s] = await someSessions(api, 1);
    api.runs = async () => [];
    api.launch = launchedAs(s, {}, { [s.id]: 'PULM_NODULE: No such input' });
    const unstarted = vi.spyOn(api, 'launchTargets');
    await launchFromSessionPage(api, s);
    expect(
      await screen.findByText(
        "debug-session: launched, but it didn't start: PULM_NODULE: No such input",
        {},
        { timeout: 4000 },
      ),
    ).toBeInTheDocument();
    expect(unstarted).not.toHaveBeenCalled();
  });

  it("read the session's files again once one of its runs ends", async () => {
    const api = sampleApi();
    const [s] = await someSessions(api, 1);
    const run = { id: 1, session: s.id, wrapperId: 4, at: 1, launched: 1, launch: 'b' };
    let status = 'Running';
    api.runs = async () => [{ ...run, ...ranAs(status) }];
    const files = vi.spyOn(api, 'files');
    const refresh = vi.spyOn(api, 'refresh');
    await openSessionPage(api, s);
    const tab = await screen.findByRole('tab', { name: /^Runs/ }, { timeout: 3000 });
    await act(async () => fireEvent.click(tab));
    await screen.findByRole('table', {}, { timeout: 3000 });
    const read = files.mock.calls.length;
    status = 'Complete';
    await waitFor(() => expect(refresh).toHaveBeenCalledWith(s.id), { timeout: 12000 });
    await waitFor(() => expect(files.mock.calls.length).toBeGreaterThan(read));
  }, 20000);

  it("read the session's files again when one of its runs ends on another tab", async () => {
    const api = sampleApi();
    const [s] = await someSessions(api, 1);
    const run = { id: 1, session: s.id, wrapperId: 4, at: 1, launched: 1, launch: 'b' };
    let status = 'Running';
    api.runs = async () => [{ ...run, ...ranAs(status) }];
    const refresh = vi.spyOn(api, 'refresh');
    await openSessionPage(api, s);
    const tab = await screen.findByRole('tab', { name: /^Runs/ }, { timeout: 3000 });
    await act(async () => fireEvent.click(tab));
    await screen.findByRole('table', {}, { timeout: 3000 });
    await act(async () => fireEvent.click(screen.getByRole('tab', { name: /^Files/ })));
    status = 'Complete';
    await waitFor(() => expect(refresh).toHaveBeenCalledWith(s.id), { timeout: 12000 });
  }, 20000);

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
        ...ranAs('Failed'),
        user: 'arivera',
      },
    ];
    await openSessionPage(api, s);
    const tab = await screen.findByRole('tab', { name: /^Runs/ }, { timeout: 3000 });
    await act(async () => fireEvent.click(tab));
    const row = await screen.findByRole('button', { name: 'debug-session' }, { timeout: 3000 });
    await act(async () => fireEvent.click(row));
    const again = await screen.findByRole('button', { name: 'Run again' }, { timeout: 3000 });
    await act(async () => fireEvent.click(again));
    const dialog = await screen.findByRole('dialog', { name: 'Run debug-session again' });
    const change = await within(dialog).findByRole('button', { name: 'Change' }, { timeout: 3000 });
    await act(async () => fireEvent.click(change));
    expect(within(dialog).getByLabelText(/^command/)).toHaveValue('ls /input');
  });
});

describe('the runs page', () => {
  const T = new Date(2026, 11, 11, 8, 0).getTime();
  const MIN = 60_000;
  const run = (
    id: number,
    session: Session,
    launched: number,
    status: string,
    launch: string,
    user = 'arivera',
  ) => ({
    id,
    session: session.id,
    wrapperId: 4,
    commandId: 1,
    root: 'session',
    at: launched,
    launched,
    ...ranAs(status),
    user,
    launch,
  });
  async function withRuns(
    api: Api,
    more: (a: Session, b: Session) => ReturnType<typeof run>[] = () => [],
  ) {
    const [a, b] = await someSessions(api, 2);
    const runs = [
      run(1, a, T, 'Complete', 'j1'),
      run(2, b, T + 20 * MIN, 'Failed', 'j1'),
      run(3, a, T + 30 * MIN, 'Running', 'j2'),
      run(4, a, T + 31 * MIN, 'Complete', 'j3', 'mlin'),
      ...more(a, b),
    ];
    api.runs = async (p) => (p === 'PULM_NODULE' ? runs : []);
    api.allRuns = async () => ({
      runs: runs.map((r) => ({ ...r, project: 'PULM_NODULE' })),
      failed: [],
    });
    return [a, b];
  }
  async function openRuns(api: Api) {
    render(<App api={api} me={await api.me()} />);
    await act(async () => fireEvent.click(await screen.findByRole('button', { name: 'Runs' })));
    const table = await screen.findByRole('table', {}, { timeout: 3000 });
    await within(table).findAllByRole('button', { name: 'debug-session' }, { timeout: 3000 });
    return table;
  }
  async function openRunsTable(api: Api) {
    render(<App api={api} me={await api.me()} />);
    await act(async () => fireEvent.click(await screen.findByRole('button', { name: 'Runs' })));
    const table = await screen.findByRole('table', {}, { timeout: 3000 });
    await waitFor(() => expect(within(table).getAllByRole('row').length).toBeGreaterThan(1));
    return table;
  }
  const openLaunch = async (table: HTMLElement, n: number) => {
    await act(async () =>
      fireEvent.click(within(table).getAllByRole('button', { name: 'debug-session' })[n]),
    );
    return screen.findByRole('complementary', { name: 'debug-session launch' });
  };

  it('groups runs by launch ID, newest first, and filters them', async () => {
    const api = sampleApi();
    const [a, b] = await withRuns(api);
    const table = await openRuns(api);
    const rows = within(table).getAllByRole('row').slice(1);
    expect(rows.map((r) => within(r).getAllByRole('cell')[3].textContent)).toEqual([
      'mlin',
      'You',
      'You',
    ]);
    expect(rows[2]).toHaveTextContent('1 complete · 1 failed');
    const first = await openLaunch(table, 2);
    expect(within(first).getByRole('button', { name: 'Rerun 1 failed' })).toBeInTheDocument();
    expect(within(first).getByText(a.label)).toBeInTheDocument();
    expect(within(first).getByText(b.label)).toBeInTheDocument();
    const second = await openLaunch(table, 1);
    expect(within(second).getByRole('button', { name: 'Cancel 1 running' })).toBeInTheDocument();
    await act(async () => fireEvent.click(screen.getByRole('tab', { name: 'Failed' })));
    expect(within(table).getAllByRole('row')).toHaveLength(2);
  });

  it('reruns the failed runs of a launch', async () => {
    const api = sampleApi();
    const [, b] = await withRuns(api);
    const launch = vi.spyOn(api, 'launch');
    const table = await openRuns(api);
    const panel = await openLaunch(table, 2);
    const rerun = within(panel).getByRole('button', { name: 'Rerun 1 failed' });
    await waitFor(() => expect(rerun).toBeEnabled());
    await act(async () => fireEvent.click(rerun));
    const dialog = await screen.findByRole('dialog', { name: 'Run debug-session again' });
    await within(dialog).findByRole('button', { name: 'Change' }, { timeout: 3000 });
    await act(async () =>
      fireEvent.click(within(dialog).getByRole('button', { name: 'Run on 1 session' })),
    );
    await waitFor(() => expect(launch).toHaveBeenCalledWith(4, 'session', [{ session: b.id }], {}));
  });

  it('opens the new launch after Run again', async () => {
    const api = sampleApi();
    const [, b] = await withRuns(api);
    const runs = (await api.allRuns(true)).runs;
    const launch = api.launch;
    api.launch = async (...args) => {
      const r = await launch(...args);
      runs.push({ ...run(9, b, Date.now(), 'Queued', 'j9'), project: 'PULM_NODULE' });
      return { ...r, launchIds: { [b.id]: 'j9' } };
    };
    api.allRuns = async () => ({ runs, failed: [] });
    const table = await openRuns(api);
    const panel = await openLaunch(table, 2);
    const rerun = within(panel).getByRole('button', { name: 'Rerun 1 failed' });
    await waitFor(() => expect(rerun).toBeEnabled());
    await act(async () => fireEvent.click(rerun));
    const dialog = await screen.findByRole('dialog', { name: 'Run debug-session again' });
    await within(dialog).findByRole('button', { name: 'Change' }, { timeout: 3000 });
    await act(async () =>
      fireEvent.click(within(dialog).getByRole('button', { name: 'Run on 1 session' })),
    );
    await waitFor(() =>
      expect(
        within(screen.getByRole('complementary', { name: 'debug-session launch' })).getByRole(
          'button',
          { name: 'Cancel 1 running' },
        ),
      ).toBeInTheDocument(),
    );
  });

  it('asks often about a launch it waits for, and reads the runs less often', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const api = { ...sampleApi(), routed: true };
      const allRuns = vi.fn<Api['allRuns']>().mockResolvedValue({ runs: [], failed: [] });
      api.allRuns = allRuns;
      remember({
        launched: 1,
        failed: 0,
        messages: [],
        sessions: ['XNAT_E1'],
        launchIds: { XNAT_E1: 'bulk-waited' },
        refused: {},
      });
      const launchTargets = vi.fn(async () => ({ targets: [], fromHere: {} }));
      api.launchTargets = launchTargets;
      window.history.pushState({}, '', '/runs?launch=bulk-waited');
      render(<App api={api} me={await api.me()} />);
      expect(
        await screen.findByText('Waiting for XNAT to start the runs…', {}, { timeout: 3000 }),
      ).toBeInTheDocument();
      const [runs, targets] = [allRuns.mock.calls.length, launchTargets.mock.calls.length];
      await act(() => vi.advanceTimersByTimeAsync(3100));
      await act(() => vi.advanceTimersByTimeAsync(3100));
      expect(launchTargets.mock.calls.length).toBe(targets + 2);
      expect(allRuns.mock.calls.length).toBe(runs);
      await act(() => vi.advanceTimersByTimeAsync(2000));
      expect(allRuns.mock.calls.length).toBe(runs + 1);
    } finally {
      window.history.pushState({}, '', '/');
      vi.useRealTimers();
    }
  });

  it('stops waiting for a launch XNAT gave up on before its runs, and says why', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const api = { ...sampleApi(), routed: true };
      const allRuns = vi.fn<Api['allRuns']>().mockResolvedValue({ runs: [], failed: [] });
      api.allRuns = allRuns;
      api.launchTargets = vi.fn(async () => ({
        targets: [gaveUp('bulk-new', 'XNAT_E1')],
        fromHere: {},
      }));
      window.history.pushState({}, '', '/runs?launch=bulk-new');
      render(<App api={api} me={await api.me()} />);
      expect(
        await screen.findByText('1 run did not start: No such input', {}, { timeout: 3000 }),
      ).toBeInTheDocument();
      expect(api.launchTargets).toHaveBeenCalledWith(['bulk-new'], undefined);
      expect(screen.queryByText('Waiting for XNAT to start the runs…')).not.toBeInTheDocument();
      const asked = allRuns.mock.calls.length;
      await act(() => vi.advanceTimersByTimeAsync(3500));
      expect(allRuns.mock.calls.length).toBe(asked);
    } finally {
      window.history.pushState({}, '', '/');
      vi.useRealTimers();
    }
  });

  it('asks about only the launches not settled', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const api = { ...sampleApi(), routed: true };
      api.allRuns = vi.fn<Api['allRuns']>().mockResolvedValue({ runs: [], failed: [] });
      const going = { ...gaveUp('bulk-b', 'XNAT_E2'), status: 'Queued', phase: 'live' as const };
      const launchTargets = vi.fn(async (launches: string[]) => ({
        targets: [gaveUp('bulk-a', 'XNAT_E1'), going].filter((t) => launches.includes(t.launch)),
        fromHere: {},
      }));
      api.launchTargets = launchTargets;
      remember({
        launched: 2,
        failed: 0,
        messages: [],
        sessions: ['XNAT_E1', 'XNAT_E2'],
        launchIds: { XNAT_E1: 'bulk-a', XNAT_E2: 'bulk-b' },
        refused: {},
      });
      window.history.pushState({}, '', '/runs?launch=bulk-a&launch=bulk-b');
      render(<App api={api} me={await api.me()} />);
      expect(
        await screen.findByText('1 run did not start: No such input', {}, { timeout: 3000 }),
      ).toBeInTheDocument();
      expect(launchTargets).toHaveBeenNthCalledWith(1, ['bulk-a', 'bulk-b'], expect.any(String));
      await act(() => vi.advanceTimersByTimeAsync(3500));
      await waitFor(() => expect(launchTargets.mock.calls.length).toBeGreaterThan(1));
      expect(launchTargets.mock.calls.slice(1)).toEqual(
        launchTargets.mock.calls.slice(1).map(() => [['bulk-b'], expect.any(String)]),
      );
      expect(screen.getByText('1 run did not start: No such input')).toBeInTheDocument();
    } finally {
      window.history.pushState({}, '', '/');
      vi.useRealTimers();
    }
  });

  it('says it found no runs for a launch it was opened on that has none, and stops waiting', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const api = { ...sampleApi(), routed: true };
      api.allRuns = vi.fn<Api['allRuns']>().mockResolvedValue({ runs: [], failed: [] });
      const launchTargets = vi.fn<Api['launchTargets']>(async () => ({
        targets: [],
        fromHere: {},
      }));
      api.launchTargets = launchTargets;
      window.history.pushState({}, '', '/runs?launch=bulk-gone');
      render(<App api={api} me={await api.me()} />);
      expect(
        await screen.findByText('No runs found for this launch.', {}, { timeout: 3000 }),
      ).toBeInTheDocument();
      expect(screen.queryByText('Waiting for XNAT to start the runs…')).not.toBeInTheDocument();
      const asked = launchTargets.mock.calls.length;
      await act(() => vi.advanceTimersByTimeAsync(30_000));
      expect(launchTargets.mock.calls.length).toBe(asked);
      const late = { ...gaveUp('bulk-gone', 'XNAT_E1'), status: 'Queued', phase: 'live' as const };
      api.allRuns = vi.fn<Api['allRuns']>().mockResolvedValue({
        runs: [],
        targets: [late],
        failed: [],
      });
      launchTargets.mockResolvedValue({ targets: [late], fromHere: {} });
      await act(() => vi.advanceTimersByTimeAsync(31_000));
      await waitFor(() =>
        expect(screen.queryByText('No runs found for this launch.')).not.toBeInTheDocument(),
      );
    } finally {
      window.history.pushState({}, '', '/');
      vi.useRealTimers();
    }
  });

  it('shows only the launches it was opened on, whoever launched them', async () => {
    const api = { ...sampleApi(), routed: true };
    await withRuns(api);
    window.history.pushState({}, '', '/runs?launch=j1&launch=j3');
    render(<App api={api} me={await api.me()} />);
    const table = await screen.findByRole('table', {}, { timeout: 3000 });
    await waitFor(() => expect(within(table).getAllByRole('row').slice(1)).toHaveLength(2));
    const rows = within(table).getAllByRole('row').slice(1);
    expect(rows.map((r) => within(r).getAllByRole('cell')[3].textContent)).toEqual(['mlin', 'You']);
    await act(async () => fireEvent.click(screen.getByRole('button', { name: 'These launches' })));
    await waitFor(() =>
      expect(within(screen.getByRole('table')).getAllByRole('row').slice(1)).toHaveLength(3),
    );
    window.history.pushState({}, '', '/');
  });

  it('shows a launch from here as one row over its projects, and others by bulk launch', async () => {
    const api = { ...sampleApi(), routed: true };
    const [a, b] = await someSessions(api, 2);
    const placed = [
      { ...run(1, a, T, 'Complete', 'j1'), project: 'PULM_NODULE', madeIn: 'here-1' },
      { ...run(2, b, T + MIN, 'Failed', 'j2'), project: 'LIRADS', madeIn: 'here-1' },
      { ...run(3, a, T + 2 * MIN, 'Complete', 'j3'), project: 'PULM_NODULE' },
      { ...run(4, b, T + 3 * MIN, 'Complete', 'j4'), project: 'LIRADS' },
    ];
    api.allRuns = async () => ({ runs: placed, failed: [] });
    window.history.pushState({}, '', '/runs?launch=j1&launch=j2');
    try {
      render(<App api={api} me={await api.me()} />);
      const table = await screen.findByRole('table', {}, { timeout: 3000 });
      await waitFor(() => expect(within(table).getAllByRole('row').slice(1)).toHaveLength(1));
      const [row] = within(table).getAllByRole('row').slice(1);
      expect(within(row).getAllByRole('cell')[1]).toHaveTextContent(
        'LI-RADS Progression, Pulmonary Nodule Cohort',
      );
      expect(row).toHaveTextContent('1 complete · 1 failed');
      await act(async () =>
        fireEvent.click(screen.getByRole('button', { name: 'These launches' })),
      );
      await waitFor(() =>
        expect(within(screen.getByRole('table')).getAllByRole('row').slice(1)).toHaveLength(3),
      );
    } finally {
      window.history.pushState({}, '', '/');
    }
  });

  it('shows a launch whose every target ended before a run, and counts it failed', async () => {
    const api = sampleApi();
    const [a, b] = await someSessions(api, 2);
    api.allRuns = async () => ({
      runs: [],
      targets: [a, b].map((s, n) => ({ ...gaveUp('j5', s.id), workflow: String(n + 1) })),
      failed: [],
    });
    const table = await openRunsTable(api);
    const [row] = within(table).getAllByRole('row').slice(1);
    expect(row).toHaveTextContent('2 did not start');
    await act(async () => fireEvent.click(screen.getByRole('tab', { name: 'Failed' })));
    expect(within(table).getAllByRole('row')).toHaveLength(2);
    await act(async () => fireEvent.click(screen.getByRole('tab', { name: 'Running' })));
    expect(screen.queryByText('2 did not start')).not.toBeInTheDocument();
  });

  it('counts a launch from here as going until XNAT lists every target it took', async () => {
    const api = sampleApi();
    const [a] = await someSessions(api, 1);
    const L = 'bulk-arivera17658000000001';
    api.allRuns = async () => ({
      runs: [
        { ...run(1, a, T, 'Complete', L), workflow: '11', project: 'PULM_NODULE', madeIn: 'm1' },
      ],
      targets: [
        {
          ...gaveUp(L, a.id),
          workflow: '11',
          status: 'Complete',
          made: true,
          outcome: 'complete' as const,
          reason: '',
          madeIn: 'm1',
        },
      ],
      fromHere: { m1: { projects: { PULM_NODULE: { launch: L, taken: 2 } } } },
      failed: [],
    });
    const table = await openRunsTable(api);
    const [row] = within(table).getAllByRole('row').slice(1);
    expect(row).toHaveTextContent('1 of 2');
    await act(async () => fireEvent.click(screen.getByRole('tab', { name: 'Running' })));
    expect(within(table).getAllByRole('row')).toHaveLength(2);
  });

  const ended = (launch: string, session: string, phase: 'live' | 'final', madeIn?: string) => ({
    ...gaveUp(launch, session),
    workflow: '11',
    status: phase === 'live' ? 'Running' : 'Complete',
    phase,
    outcome: phase === 'live' ? null : ('complete' as const),
    made: true,
    reason: '',
    ...(madeIn ? { madeIn } : {}),
  });

  it('waits on a launch it was opened on that XNAT took targets in, before any shows', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const api = { ...sampleApi(), routed: true };
      api.allRuns = vi.fn<Api['allRuns']>().mockResolvedValue({ runs: [], failed: [] });
      const L = 'bulk-arivera17658000000001';
      const launchTargets = vi.fn<Api['launchTargets']>(async () => ({
        targets: [],
        fromHere: { m1: { projects: { PULM_NODULE: { launch: L, taken: 2 } } } },
      }));
      api.launchTargets = launchTargets;
      window.history.pushState({}, '', `/runs?launch=${L}`);
      render(<App api={api} me={await api.me()} />);
      await waitFor(() => expect(launchTargets).toHaveBeenCalled());
      await act(() => vi.advanceTimersByTimeAsync(3500));
      await waitFor(() => expect(launchTargets.mock.calls.length).toBeGreaterThan(1));
      expect(screen.queryByText('No runs found for this launch.')).not.toBeInTheDocument();
      expect(screen.getByText('Waiting for XNAT to start the runs…')).toBeInTheDocument();
    } finally {
      window.history.pushState({}, '', '/');
      vi.useRealTimers();
    }
  });

  it("settles a launch by its full read, where the runs' listing still shows it going", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const api = { ...sampleApi(), routed: true };
      const [a] = await someSessions(api, 1);
      const L = 'bulk-arivera17658000000002';
      api.allRuns = vi.fn<Api['allRuns']>().mockResolvedValue({
        runs: [],
        targets: [ended(L, a.id, 'live')],
        failed: [],
        truncated: true,
      });
      const launchTargets = vi.fn<Api['launchTargets']>(async () => ({
        targets: [ended(L, a.id, 'final')],
        fromHere: {},
      }));
      api.launchTargets = launchTargets;
      window.history.pushState({}, '', `/runs?launch=${L}`);
      render(<App api={api} me={await api.me()} />);
      const table = await screen.findByRole('table', {}, { timeout: 3000 });
      await waitFor(() =>
        expect(within(table).getAllByRole('row')[1]).toHaveTextContent('1 complete'),
      );
      const asked = launchTargets.mock.calls.length;
      await act(() => vi.advanceTimersByTimeAsync(10_000));
      expect(launchTargets.mock.calls.length).toBe(asked);
      await act(async () => fireEvent.click(screen.getByRole('tab', { name: 'Running' })));
      expect(screen.queryByRole('table')).not.toBeInTheDocument();
    } finally {
      window.history.pushState({}, '', '/');
      vi.useRealTimers();
    }
  });

  it('keeps a launch from here going while a project is to answer, though its targets ended', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const api = { ...sampleApi(), routed: true };
      const [a] = await someSessions(api, 1);
      const L = 'bulk-arivera17658000000003';
      const fromHere = {
        m1: { projects: { PULM_NODULE: { launch: L, taken: 1 }, LIRADS: null } },
      };
      api.allRuns = vi.fn<Api['allRuns']>().mockResolvedValue({
        runs: [],
        targets: [ended(L, a.id, 'final', 'm1')],
        fromHere,
        failed: [],
      });
      const launchTargets = vi.fn<Api['launchTargets']>(async () => ({
        targets: [ended(L, a.id, 'final', 'm1')],
        fromHere,
      }));
      api.launchTargets = launchTargets;
      window.history.pushState({}, '', `/runs?launch=${L}`);
      render(<App api={api} me={await api.me()} />);
      const table = await screen.findByRole('table', {}, { timeout: 3000 });
      await waitFor(() => expect(within(table).getAllByRole('row')[1]).toHaveTextContent('1 of 2'));
      await act(async () => fireEvent.click(screen.getByRole('tab', { name: 'Running' })));
      expect(within(screen.getByRole('table')).getAllByRole('row')).toHaveLength(2);
      const asked = launchTargets.mock.calls.length;
      await act(() => vi.advanceTimersByTimeAsync(3500));
      await waitFor(() => expect(launchTargets.mock.calls.length).toBeGreaterThan(asked));
    } finally {
      window.history.pushState({}, '', '/');
      vi.useRealTimers();
    }
  });

  it.each([
    ['no runs listed yet', false],
    ['its runs listed going', true],
  ])(
    'shows a launch it waits on as its whole read has it, with %s, and lists runs again once it settles',
    async (_, withRuns) => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      try {
        const api = { ...sampleApi(), routed: true };
        const [a, b] = await someSessions(api, 2);
        const L = 'bulk-arivera17658000000004';
        const queued = (s: Session, n: number): LaunchTarget => ({
          ...gaveUp(L, s.id),
          workflow: String(n),
          status: 'Queued',
          phase: 'live',
          outcome: null,
          made: false,
          reason: '',
        });
        const done = (s: Session, n: number): LaunchTarget => ({
          ...queued(s, n),
          status: 'Complete',
          phase: 'final',
          outcome: 'complete',
          made: true,
        });
        const going = [a, b].map((s, n) => ({
          ...run(n + 1, s, T, 'Running', L),
          workflow: String(n + 1),
          project: 'PULM_NODULE',
        }));
        const allRuns = vi.fn<Api['allRuns']>().mockResolvedValue({
          runs: withRuns ? going : [],
          targets: [queued(a, 1), queued(b, 2)],
          failed: [],
        });
        api.allRuns = allRuns;
        let ended = false;
        api.launchTargets = vi.fn<Api['launchTargets']>(async () => ({
          targets: ended ? [done(a, 1), done(b, 2)] : [queued(a, 1), queued(b, 2)],
          fromHere: {},
        }));
        window.history.pushState({}, '', `/runs?launch=${L}`);
        render(<App api={api} me={await api.me()} />);
        const table = await screen.findByRole('table', {}, { timeout: 3000 });
        await waitFor(() =>
          expect(within(table).getAllByRole('row')[1]).toHaveTextContent('0 of 2'),
        );
        const listed = allRuns.mock.calls.length;
        ended = true;
        await act(() => vi.advanceTimersByTimeAsync(3100));
        await waitFor(() =>
          expect(within(table).getAllByRole('row')[1]).toHaveTextContent('2 complete'),
        );
        await waitFor(() => expect(allRuns.mock.calls.length).toBe(listed + 1));
      } finally {
        window.history.pushState({}, '', '/');
        vi.useRealTimers();
      }
    },
  );

  it.each([
    ['a finished run whose workflow is still finalizing', 'Complete', 'live'],
    ['a run listed going whose workflow has ended', 'Running', 'final'],
  ] as const)('counts %s as ended, in its progress and its filters', async (_, ran, wf) => {
    const api = sampleApi();
    const [a] = await someSessions(api, 1);
    const L = 'bulk-arivera17658000000005';
    api.allRuns = async () => ({
      runs: [{ ...run(1, a, T, ran, L), workflow: '11', project: 'PULM_NODULE', madeIn: 'm1' }],
      targets: [
        {
          ...gaveUp(L, a.id),
          workflow: '11',
          status: wf === 'live' ? 'Finalizing' : 'Complete',
          phase: wf,
          outcome: wf === 'live' ? null : 'complete',
          made: true,
          reason: '',
          madeIn: 'm1',
        },
      ],
      fromHere: { m1: { projects: { PULM_NODULE: { launch: L, taken: 1 } } } },
      failed: [],
    });
    const table = await openRunsTable(api);
    expect(within(table).getAllByRole('row')[1]).toHaveTextContent('1 complete');
    await act(async () => fireEvent.click(screen.getByRole('tab', { name: 'Running' })));
    expect(screen.queryByRole('table')).not.toBeInTheDocument();
  });

  it('reads in full the sibling launches a launch it was opened on waits for', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const api = { ...sampleApi(), routed: true };
      const [a, b] = await someSessions(api, 2);
      const A = 'bulk-arivera17658000000006';
      const B = 'bulk-arivera17658000000007';
      const fromHere = {
        m1: {
          projects: { PULM_NODULE: { launch: A, taken: 1 }, LIRADS: { launch: B, taken: 1 } },
        },
      };
      const done = (L: string, s: Session, n: number): LaunchTarget => ({
        ...gaveUp(L, s.id),
        workflow: String(n),
        status: 'Complete',
        phase: 'final',
        outcome: 'complete',
        made: true,
        reason: '',
        madeIn: 'm1',
      });
      api.allRuns = vi.fn<Api['allRuns']>().mockResolvedValue({
        runs: [],
        targets: [done(A, a, 1)],
        fromHere,
        failed: [],
        truncated: true,
      });
      const launchTargets = vi.fn<Api['launchTargets']>(async (ls) => ({
        targets: [done(A, a, 1), done(B, b, 2)].filter((t) => ls.includes(t.launch)),
        fromHere,
      }));
      api.launchTargets = launchTargets;
      window.history.pushState({}, '', `/runs?launch=${A}`);
      render(<App api={api} me={await api.me()} />);
      const table = await screen.findByRole('table', {}, { timeout: 3000 });
      await waitFor(() =>
        expect(within(table).getAllByRole('row')[1]).toHaveTextContent('2 complete'),
      );
      expect(launchTargets.mock.calls.flatMap((c) => c[0])).toContain(B);
      const asked = launchTargets.mock.calls.length;
      await act(() => vi.advanceTimersByTimeAsync(10_000));
      expect(launchTargets.mock.calls.length).toBe(asked);
    } finally {
      window.history.pushState({}, '', '/');
      vi.useRealTimers();
    }
  });

  it('reads the runs now and then once a launch it waits on ended, though a stale run says going', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const api = { ...sampleApi(), routed: true };
      const [a] = await someSessions(api, 1);
      const L = 'bulk-arivera17658000000008';
      const done: LaunchTarget = {
        ...gaveUp(L, a.id),
        workflow: '11',
        status: 'Complete',
        outcome: 'complete',
        made: true,
        reason: '',
      };
      const allRuns = vi.fn<Api['allRuns']>().mockResolvedValue({
        runs: [{ ...run(1, a, T, 'Running', L), workflow: '11', project: 'PULM_NODULE' }],
        targets: [done],
        failed: [],
      });
      api.allRuns = allRuns;
      api.launchTargets = vi.fn<Api['launchTargets']>(async () => ({
        targets: [done],
        fromHere: {},
      }));
      window.history.pushState({}, '', `/runs?launch=${L}`);
      render(<App api={api} me={await api.me()} />);
      const table = await screen.findByRole('table', {}, { timeout: 3000 });
      await waitFor(() =>
        expect(within(table).getAllByRole('row')[1]).toHaveTextContent('1 complete'),
      );
      await waitFor(() => expect(allRuns.mock.calls.length).toBeGreaterThan(1));
      const read = allRuns.mock.calls.length;
      await act(() => vi.advanceTimersByTimeAsync(9000));
      expect(allRuns.mock.calls.length).toBe(read);
      expect(screen.queryByRole('status')).not.toBeInTheDocument();
    } finally {
      window.history.pushState({}, '', '/');
      vi.useRealTimers();
    }
  });

  it('reads the runs often while a listed target is going, though no run is', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const api = sampleApi();
      const [a] = await someSessions(api, 1);
      const allRuns = vi.fn<Api['allRuns']>().mockResolvedValue({
        runs: [],
        targets: [{ ...gaveUp('j9', a.id), status: 'Queued', phase: 'live', outcome: null }],
        failed: [],
      });
      api.allRuns = allRuns;
      await openRunsTable(api);
      const asked = allRuns.mock.calls.length;
      await act(() => vi.advanceTimersByTimeAsync(8500));
      expect(allRuns.mock.calls.length).toBeGreaterThan(asked);
    } finally {
      vi.useRealTimers();
    }
  });

  it('shows the targets without a run beside the runs of a launch', async () => {
    const api = sampleApi();
    const [a, b] = await someSessions(api, 2);
    const done = { ...run(1, a, T, 'Complete', 'j1'), workflow: '11', project: 'PULM_NODULE' };
    api.allRuns = async () => ({
      runs: [done],
      targets: [
        {
          ...gaveUp('j1', a.id),
          workflow: '11',
          status: 'Complete',
          made: true,
          outcome: 'complete' as const,
          reason: '',
        },
        { ...gaveUp('j1', b.id), workflow: '12' },
      ],
      failed: [],
    });
    const table = await openRunsTable(api);
    const [row] = within(table).getAllByRole('row').slice(1);
    expect(row).toHaveTextContent('1 complete · 1 did not start');
    await act(async () => fireEvent.click(screen.getByRole('tab', { name: 'Failed' })));
    expect(within(table).getAllByRole('row')).toHaveLength(2);
    await within(table).findAllByRole('button', { name: 'debug-session' }, { timeout: 3000 });
    const panel = await openLaunch(table, 0);
    expect(within(panel).getByText(/No such input/)).toBeInTheDocument();
  });

  it("names a launch only once XNAT names its command, not by the command's image", async () => {
    const api = sampleApi();
    await withRuns(api);
    api.allRuns = async () => ({
      runs: [
        {
          ...run(1, (await someSessions(api, 1))[0], T, 'Complete', 'j1'),
          project: 'PULM_NODULE',
          image: 'busybox:latest',
        },
      ],
      failed: [],
    });
    api.commandWrappers = () => new Promise(() => {});
    render(<App api={api} me={await api.me()} />);
    await act(async () => fireEvent.click(await screen.findByRole('button', { name: 'Runs' })));
    await screen.findByRole('table', {}, { timeout: 3000 });
    expect(screen.queryByText('busybox:latest')).not.toBeInTheDocument();
  });

  it('skips sessions a later launch finished', async () => {
    const api = sampleApi();
    await withRuns(api, (_a, b) => [run(5, b, T + 40 * MIN, 'Complete', 'j4')]);
    const table = await openRuns(api);
    const panel = await openLaunch(table, 3);
    expect(within(panel).queryByRole('button', { name: /^Rerun/ })).not.toBeInTheDocument();
  });

  it("names a launch's rerun for what ended its runs", async () => {
    const api = sampleApi();
    const [a, b] = await someSessions(api, 2);
    const at = Date.now() - 60_000;
    const r = { wrapperId: 4, at, launched: at, user: 'alex', commandId: 1, launch: 'j' };
    const cancelled = [
      { ...r, id: 1, session: a.id, ...ranAs('Failed (Killed)') },
      { ...r, id: 2, session: b.id, ...ranAs('Failed (Killed)') },
    ];
    api.runs = async (p) => (p === a.project ? cancelled : []);
    api.allRuns = async () => ({
      runs: cancelled.map((x) => ({ ...x, project: a.project })),
      failed: [],
    });
    render(<App api={api} me={await api.me()} />);
    await act(async () => fireEvent.click(await screen.findByRole('button', { name: 'Runs' })));
    expect(
      await screen.findByRole('button', { name: 'Rerun 2 cancelled' }, { timeout: 3000 }),
    ).toBeInTheDocument();
  });

  it("asks once for the user's runs in every project, or for all of them", async () => {
    const api = sampleApi();
    const allRuns = vi.fn<Api['allRuns']>().mockResolvedValue({ runs: [], failed: [] });
    api.allRuns = allRuns;
    const runs = vi.spyOn(api, 'runs');
    render(<App api={api} me={await api.me()} />);
    await act(async () => fireEvent.click(await screen.findByRole('button', { name: 'Runs' })));
    await waitFor(() => expect(allRuns).toHaveBeenCalledWith(true));
    expect(screen.getByRole('tab', { name: 'Mine' })).toHaveAttribute('aria-selected', 'true');
    await act(async () => fireEvent.click(screen.getByRole('tab', { name: 'Everyone' })));
    await waitFor(() => expect(allRuns).toHaveBeenLastCalledWith(false));
    expect(runs).not.toHaveBeenCalled();
  });

  it("says why XNAT didn't list the runs", async () => {
    const api = sampleApi();
    api.allRuns = async () => {
      throw new ApiError(502, 'XNAT could not search your launches.');
    };
    render(<App api={api} me={await api.me()} />);
    await act(async () => fireEvent.click(await screen.findByRole('button', { name: 'Runs' })));
    expect(await screen.findByText('XNAT could not search your launches.')).toBeInTheDocument();
  });

  it("says when XNAT's listing left older runs out", async () => {
    const api = sampleApi();
    api.allRuns = async () => ({ runs: [], failed: [], truncated: true });
    render(<App api={api} me={await api.me()} />);
    await act(async () => fireEvent.click(await screen.findByRole('button', { name: 'Runs' })));
    expect(await screen.findByText("Older runs aren't shown.")).toBeInTheDocument();
  });

  it('says when XNAT lacks the batch launch plugin', async () => {
    const api = sampleApi();
    api.allRuns = async () => {
      throw new ApiError(501, "The Runs page needs XNAT's batch launch plugin.");
    };
    render(<App api={api} me={await api.me()} />);
    await act(async () => fireEvent.click(await screen.findByRole('button', { name: 'Runs' })));
    expect(
      await screen.findByText("The Runs page needs XNAT's batch launch plugin."),
    ).toBeInTheDocument();
  });

  it('opens the launch a notice links to', async () => {
    const api = { ...sampleApi(), routed: true };
    await withRuns(api);
    window.history.pushState({}, '', '/runs?launch=j2');
    render(<App api={api} me={await api.me()} />);
    const panel = await screen.findByRole(
      'complementary',
      { name: 'debug-session launch' },
      { timeout: 3000 },
    );
    expect(within(panel).getByRole('button', { name: /Cancel 1 running/ })).toBeInTheDocument();
    window.history.pushState({}, '', '/');
  });

  it('shows even where launching is off', async () => {
    const api = sampleApi();
    const me = { ...(await api.me()), canLaunch: false };
    render(<App api={api} me={me} />);
    expect(await screen.findByRole('button', { name: 'Runs' })).toBeInTheDocument();
  });
});

it('runs a command on selected sessions and opens their runs', async () => {
  const api = sampleApi();
  const launch = vi.spyOn(api, 'launch');
  render(<App api={api} me={await api.me()} />);
  const project = await screen.findByText('Pulmonary Nodule Cohort', {}, { timeout: 3000 });
  await act(async () => fireEvent.click(project));
  const subjects = await screen.findByRole('listbox', { name: 'Subjects' }, { timeout: 3000 });
  const subject = await within(subjects).findByText('PN-0022', {}, { timeout: 3000 });
  await act(async () => fireEvent.click(subject));
  const list = await screen.findByRole('listbox', { name: 'Sessions' }, { timeout: 3000 });
  const boxes = await within(list).findAllByRole('checkbox', {}, { timeout: 3000 });
  fireEvent.click(boxes[0]);
  fireEvent.click(boxes[1]);
  const tray = screen.getByRole('region', { name: 'Selected sessions' });
  await pickFromRunMenu(/^debug-session/, tray);
  const dialog = await screen.findByRole('dialog', { name: 'Run on 2 sessions' });
  await within(dialog).findByRole('button', { name: 'Change' }, { timeout: 3000 });
  await act(async () =>
    fireEvent.click(within(dialog).getByRole('button', { name: 'Run on 2 sessions' })),
  );
  expect(
    await screen.findByRole('button', { name: 'This launch' }, { timeout: 3000 }),
  ).toBeInTheDocument();
  expect(launch.mock.calls[0][2]).toHaveLength(2);
  const panel = await screen.findByRole(
    'complementary',
    { name: 'debug-session launch' },
    { timeout: 3000 },
  );
  expect(within(panel).getByText(/2 sessions · by you/)).toBeInTheDocument();
});

describe('scan types', () => {
  it('offer commands written for the scan types the sessions hold', async () => {
    const api = sampleApi();
    const asked = vi.spyOn(api, 'commands');
    const { dialog } = await changeTaskToProcess(api);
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
    render(<PickCommand ctx={ctx} sessions={[custom]} command={null} setCommand={() => {}} />);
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
    const launch = vi.spyOn(api, 'launchList');
    await openList(api);
    const dialog = await runSheet('Run on 1 to do', 'Run dcm2niix on 1 session');
    expect(
      within(dialog).getByText(
        `${scans.length - dose.length} of ${scans.length} scans in ${s.label}`,
      ),
    ).toBeInTheDocument();
    await act(async () =>
      fireEvent.click(within(dialog).getByRole('button', { name: 'Run on 1 session' })),
    );
    await waitFor(() => expect(launch).toHaveBeenCalled(), { timeout: 3000 });
    const sent = launch.mock.calls[0][1].map((t) => t.scan);
    expect(sent).toEqual(scans.filter((x) => x.xsiType !== 'xnat:srScanData').map((x) => x.id));
    expect(
      await screen.findByText(
        new RegExp(`${dose.length} scans? left out: this command doesn.t take`),
        {},
        { timeout: 3000 },
      ),
    ).toBeInTheDocument();
  });
});

describe('the launchpad notice when a launch ends', () => {
  afterEach(() => vi.useRealTimers());
  const none = { going: 0, unsent: 0, sent: 0 };

  it('asks once when the app opens, then again while a launch is going', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const api = { ...sampleApi(), routed: true };
    const answers = [
      { going: 1, unsent: 0, sent: 0 },
      { going: 0, unsent: 0, sent: 1 },
    ];
    const notifyRuns = vi
      .fn<Api['notifyRuns']>()
      .mockImplementation(async () => answers.shift() || none);
    api.notifyRuns = notifyRuns;
    render(<App api={api} me={{ ...(await api.me()), notices: true }} />);
    await waitFor(() => expect(notifyRuns).toHaveBeenCalledTimes(1));
    await act(() => vi.advanceTimersByTimeAsync(RUN_NOTICE_MS));
    expect(notifyRuns).toHaveBeenCalledTimes(2);
    await act(() => vi.advanceTimersByTimeAsync(RUN_NOTICE_MS * 3));
    expect(notifyRuns).toHaveBeenCalledTimes(2);
  });

  it('keeps asking every 45 seconds while a long launch goes, and tells at the next', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const notifyRuns = vi
      .fn<Api['notifyRuns']>()
      .mockResolvedValue({ going: 1, unsent: 0, sent: 0 });
    const api = { ...sampleApi(), notifyRuns };
    renderHook(() => useRunNotices(api, true));
    await waitFor(() => expect(notifyRuns).toHaveBeenCalledTimes(1));
    for (let n = 2; n <= 40; n++) {
      await act(() => vi.advanceTimersByTimeAsync(RUN_NOTICE_MS));
      expect(notifyRuns).toHaveBeenCalledTimes(n);
    }
    notifyRuns.mockResolvedValue({ going: 0, unsent: 0, sent: 1 });
    await act(() => vi.advanceTimersByTimeAsync(RUN_NOTICE_MS));
    expect(notifyRuns).toHaveBeenCalledTimes(41);
    await expect(notifyRuns.mock.results[40].value).resolves.toEqual({
      going: 0,
      unsent: 0,
      sent: 1,
    });
    await act(() => vi.advanceTimersByTimeAsync(RUN_NOTICE_MS * 5));
    expect(notifyRuns).toHaveBeenCalledTimes(41);
  });

  it('keeps looking a while after a launch, before its runs show as going', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const notifyRuns = vi.fn<Api['notifyRuns']>().mockResolvedValue(none);
    const api = { ...sampleApi(), notifyRuns };
    const { result } = renderHook(() => useRunNotices(api, true));
    await waitFor(() => expect(notifyRuns).toHaveBeenCalledTimes(1));
    await act(async () => result.current());
    await waitFor(() => expect(notifyRuns).toHaveBeenCalledTimes(2));
    await act(() => vi.advanceTimersByTimeAsync(RUN_NOTICE_MS * 5));
    expect(notifyRuns).toHaveBeenCalledTimes(5);
  });

  it('asks again, less and less often, after the server fails or is unreachable', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const notifyRuns = vi
      .fn<Api['notifyRuns']>()
      .mockRejectedValueOnce(new ApiError(502, 'Bad gateway'))
      .mockRejectedValueOnce(new TypeError('Failed to fetch'))
      .mockResolvedValueOnce({ going: 1, unsent: 0, sent: 0 })
      .mockResolvedValue({ going: 0, unsent: 0, sent: 1 });
    const api = { ...sampleApi(), notifyRuns };
    renderHook(() => useRunNotices(api, true));
    await waitFor(() => expect(notifyRuns).toHaveBeenCalledTimes(1));
    await act(() => vi.advanceTimersByTimeAsync(RUN_NOTICE_MS));
    expect(notifyRuns).toHaveBeenCalledTimes(2);
    await act(() => vi.advanceTimersByTimeAsync(RUN_NOTICE_MS));
    expect(notifyRuns).toHaveBeenCalledTimes(2);
    await act(() => vi.advanceTimersByTimeAsync(RUN_NOTICE_MS));
    expect(notifyRuns).toHaveBeenCalledTimes(3);
    await act(() => vi.advanceTimersByTimeAsync(RUN_NOTICE_MS));
    expect(notifyRuns).toHaveBeenCalledTimes(4);
    await act(() => vi.advanceTimersByTimeAsync(RUN_NOTICE_MS * 4));
    expect(notifyRuns).toHaveBeenCalledTimes(4);
  });

  it('asks less and less often while the same notices stay unsent, nothing going', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const notifyRuns = vi
      .fn<Api['notifyRuns']>()
      .mockResolvedValue({ going: 0, unsent: 2, sent: 0 });
    const api = { ...sampleApi(), notifyRuns };
    renderHook(() => useRunNotices(api, true));
    await waitFor(() => expect(notifyRuns).toHaveBeenCalledTimes(1));
    await act(() => vi.advanceTimersByTimeAsync(RUN_NOTICE_MS));
    expect(notifyRuns).toHaveBeenCalledTimes(2);
    await act(() => vi.advanceTimersByTimeAsync(RUN_NOTICE_MS));
    expect(notifyRuns).toHaveBeenCalledTimes(2);
    await act(() => vi.advanceTimersByTimeAsync(RUN_NOTICE_MS));
    expect(notifyRuns).toHaveBeenCalledTimes(3);
    notifyRuns.mockResolvedValue({ going: 0, unsent: 1, sent: 1 });
    await act(() => vi.advanceTimersByTimeAsync(RUN_NOTICE_MS * 4));
    expect(notifyRuns).toHaveBeenCalledTimes(4);
    await act(() => vi.advanceTimersByTimeAsync(RUN_NOTICE_MS));
    expect(notifyRuns).toHaveBeenCalledTimes(5);
  });

  it('does not back off for an unsent notice while a launch goes', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const notifyRuns = vi
      .fn<Api['notifyRuns']>()
      .mockResolvedValue({ going: 1, unsent: 1, sent: 0 });
    const api = { ...sampleApi(), notifyRuns };
    renderHook(() => useRunNotices(api, true));
    await waitFor(() => expect(notifyRuns).toHaveBeenCalledTimes(1));
    for (let n = 2; n <= 6; n++) {
      await act(() => vi.advanceTimersByTimeAsync(RUN_NOTICE_MS));
      expect(notifyRuns).toHaveBeenCalledTimes(n);
    }
  });

  it('stops asking when the server refuses', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const notifyRuns = vi
      .fn<Api['notifyRuns']>()
      .mockRejectedValue(new ApiError(403, 'Notices are off.'));
    const api = { ...sampleApi(), notifyRuns };
    renderHook(() => useRunNotices(api, true));
    await waitFor(() => expect(notifyRuns).toHaveBeenCalledTimes(1));
    await act(() => vi.advanceTimersByTimeAsync(RUN_NOTICE_MS * 20));
    expect(notifyRuns).toHaveBeenCalledTimes(1);
  });

  it('never asks where the launchpad takes no notices', async () => {
    const api = { ...sampleApi(), routed: true };
    const notifyRuns = vi.fn<Api['notifyRuns']>();
    api.notifyRuns = notifyRuns;
    render(<App api={api} me={{ ...(await api.me()), notices: false }} />);
    await screen.findByText('Pulmonary Nodule Cohort', {}, { timeout: 3000 });
    expect(notifyRuns).not.toHaveBeenCalled();
  });
});
