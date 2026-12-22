import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import App from './App';
import { fmt } from './format';
import { ApiError } from './http';
import { FRESH_MS, liveApi } from './live';
import { sampleApi } from './sample';
import type { Api, Me, Session } from './types';

beforeEach(() => {
  localStorage.clear();
  window.matchMedia ??= (() => ({ matches: false })) as unknown as typeof window.matchMedia;
});

/** The first sessions of a sample project, by label. */
const someSessions = async (api: Api, n = 2, project = 'PULM_NODULE'): Promise<Session[]> =>
  (await api.projectSessions(project, { sort: 'label', dir: 'asc', size: n })).rows;

/** The checkbox that selects a page of results, once the page has rows. */
async function pageBox() {
  const box = await screen.findByRole(
    'checkbox',
    { name: 'Select the sessions on this page' },
    { timeout: 3000 },
  );
  await waitFor(() => expect(box).toBeEnabled(), { timeout: 3000 });
  return box;
}

async function open() {
  const api = sampleApi();
  const me = await api.me();
  render(<App api={api} me={me} />);
  return api;
}

// A field password managers should leave alone, each told by its own attribute.
function expectNoFill(input: HTMLElement) {
  expect(input).toHaveAttribute('autocomplete', 'off');
  expect(input).toHaveAttribute('data-1p-ignore');
  expect(input).toHaveAttribute('data-lpignore', 'true');
  expect(input).toHaveAttribute('data-bwignore');
  expect(input).toHaveAttribute('data-form-type', 'other');
}

async function openInWorklist(api: Api, me: Me, worklist: string, session: string) {
  render(<App api={api} me={me} />);
  const card = await screen.findByText(worklist, {}, { timeout: 3000 });
  await act(async () => fireEvent.click(card));
  const row = await screen.findByText(session, {}, { timeout: 3000 });
  await act(async () => fireEvent.click(row));
}

describe('the sample site', () => {
  it('lists projects and opens one', async () => {
    await open();
    const row = await screen.findByText('Pulmonary Nodule Cohort', {}, { timeout: 3000 });
    expect(screen.getByText('Sample data')).toBeInTheDocument();
    expect(screen.getByText('Early access')).toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: 'Data Explorer' })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Find sessions' })).toBeInTheDocument();
    await act(async () => fireEvent.click(row));
    const crumbs = screen.getByRole('navigation', { name: 'Breadcrumb' });
    expect(within(crumbs).getByText('Pulmonary Nodule Cohort')).toBeInTheDocument();
  });

  it('keeps the project header and description at every level of a project', async () => {
    await open();
    const project = await screen.findByText('Pulmonary Nodule Cohort', {}, { timeout: 3000 });
    await act(async () => fireEvent.click(project));
    const about = /^Chest CTs with a pulmonary nodule/;
    expect(await screen.findByText(about, { selector: '.p-about' })).toBeInTheDocument();
    expect(
      await screen.findByRole('region', { name: 'Latest exams' }, { timeout: 3000 }),
    ).toBeInTheDocument();
    expect(screen.queryByRole('listbox', { name: 'Sessions' })).not.toBeInTheDocument();

    const subjects = screen.getByRole('listbox', { name: 'Subjects' });
    await within(subjects).findByText('PN-0022', {}, { timeout: 3000 });

    await act(async () => fireEvent.click(within(subjects).getByText('PN-0022')));
    expect(await screen.findByText('Sessions over time')).toBeInTheDocument();
    expect(screen.getAllByRole('button', { name: /, CT, / }).length).toBeGreaterThan(0);
    expect(screen.getByText(about, { selector: '.p-about' })).toBeInTheDocument();

    const sessions = screen.getByRole('listbox', { name: 'Sessions' });
    await act(async () => fireEvent.click(within(sessions).getAllByRole('option')[0]));
    expect(
      await screen.findByRole('list', { name: 'Scans' }, { timeout: 3000 }),
    ).toBeInTheDocument();
    expect(screen.getByText(about, { selector: '.p-about' })).toBeInTheDocument();
    await act(async () => fireEvent.click(screen.getByRole('tab', { name: /^Files/ })));
    expect(
      await screen.findByRole('region', { name: 'Files' }, { timeout: 3000 }),
    ).toBeInTheDocument();
  });

  it("lists a session's scans with their quality but no way to change it, which the scan page keeps", async () => {
    history.pushState(null, '', '/');
    await open();
    const project = await screen.findByText('Pulmonary Nodule Cohort', {}, { timeout: 3000 });
    await act(async () => fireEvent.click(project));
    await screen.findByRole('region', { name: 'Latest exams' }, { timeout: 3000 });
    const subjects = screen.getByRole('listbox', { name: 'Subjects' });
    await act(async () =>
      fireEvent.click(await within(subjects).findByText('PN-0022', {}, { timeout: 3000 })),
    );
    const sessions = await screen.findByRole('listbox', { name: 'Sessions' }, { timeout: 3000 });
    const [session] = await within(sessions).findAllByRole('option', {}, { timeout: 3000 });
    await act(async () => fireEvent.click(session));
    const scans = await screen.findByRole('list', { name: 'Scans' }, { timeout: 3000 });
    const rows = await within(scans).findAllByRole('listitem', {}, { timeout: 3000 });
    expect(screen.queryByRole('combobox', { name: /^Quality of scan / })).toBeNull();
    for (const row of rows) {
      expect(within(row).getByText(/^(Usable|Questionable|Unusable)$/)).toBeInTheDocument();
      expect(row.querySelector('.scan-name')).not.toHaveClass('trunc');
    }

    const first = within(rows[0]).getByRole('button', { name: /^Show scan / });
    const id = first.getAttribute('aria-label')!.replace(/^Show scan (\S+), .*$/, '$1');
    await act(async () => fireEvent.doubleClick(first));
    expect(
      await screen.findByRole('combobox', { name: `Quality of scan ${id}` }, { timeout: 3000 }),
    ).toBeEnabled();
  });

  it("finds sessions from any page, in the open project's sessions on a project page", async () => {
    await open();
    const project = await screen.findByText('Pulmonary Nodule Cohort', {}, { timeout: 3000 });
    await act(async () => fireEvent.click(project));
    const find = await screen.findByRole('button', {
      name: 'Find sessions in Pulmonary Nodule Cohort',
    });
    await act(async () => fireEvent.click(find));
    const inUse = await screen.findByLabelText('Filters in use', {}, { timeout: 3000 });
    expect(
      within(inUse).getByRole('button', { name: 'Remove Project: Pulmonary Nodule Cohort' }),
    ).toBeInTheDocument();
    expect(document.querySelector('.topbar .btn.primary')).toBeNull();

    fireEvent.change(screen.getByLabelText('Describe the sessions you need'), {
      target: { value: 'CT exams from 2025' },
    });
    await act(async () => fireEvent.click(screen.getByRole('button', { name: 'Find' })));
    const read = await screen.findByLabelText('Filters in use', {}, { timeout: 3000 });
    await within(read).findByRole('button', { name: 'Remove CT' }, { timeout: 3000 });
    expect(
      within(read).getByRole('button', { name: 'Remove Project: Pulmonary Nodule Cohort' }),
    ).toBeInTheDocument();
  });

  it('searches from the palette', async () => {
    await open();
    await screen.findByText('Pulmonary Nodule Cohort', {}, { timeout: 3000 });
    fireEvent.keyDown(window, { key: 'k', metaKey: true });
    const input = await screen.findByRole('combobox');
    fireEvent.change(input, { target: { value: 'liver' } });
    expect(
      await screen.findByRole('option', { name: /Liver Mets Segmentation/ }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('option', { name: /Find sessions matching “liver”/ }),
    ).toBeInTheDocument();
  });

  it('lists every worklist from the header', async () => {
    await open();
    await screen.findByText('Pulmonary Nodule Cohort', {}, { timeout: 3000 });
    fireEvent.click(screen.getByRole('button', { name: 'Worklists' }));
    const item = await screen.findByRole('menuitem', { name: /Brain MR protocol QA, November/ });
    await act(async () => fireEvent.click(item));
    const crumbs = screen.getByRole('navigation', { name: 'Breadcrumb' });
    expect(within(crumbs).getByText('Brain MR protocol QA, November')).toBeInTheDocument();
  });

  it('says how to make a worklist when there are none', async () => {
    localStorage.setItem('scout-data-explorer-sample-seeded', '1');
    await open();
    await screen.findByText('Pulmonary Nodule Cohort', {}, { timeout: 3000 });
    expect(screen.getByRole('heading', { name: 'Worklists' })).toBeInTheDocument();
    expect(screen.getByText(/^Select sessions in a project/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Worklists' }));
    expect(await screen.findByText(/^No worklists yet\. Select sessions/)).toBeInTheDocument();
    expect(screen.queryByRole('menuitem')).not.toBeInTheDocument();
  });

  it('names a new worklist after its owner and the date', async () => {
    const api = await open();
    const me = await api.me();
    const project = await screen.findByText('Pulmonary Nodule Cohort', {}, { timeout: 3000 });
    await act(async () => fireEvent.click(project));
    const subjects = await screen.findByRole('listbox', { name: 'Subjects' }, { timeout: 3000 });
    const subject = await within(subjects).findByText('PN-0022', {}, { timeout: 3000 });
    await act(async () => fireEvent.click(subject));
    const sessions = await screen.findByRole('listbox', { name: 'Sessions' }, { timeout: 3000 });
    fireEvent.click((await within(sessions).findAllByRole('checkbox', {}, { timeout: 3000 }))[0]);
    fireEvent.click(
      within(screen.getByRole('region', { name: 'Selected sessions' })).getByText(
        'Add to worklist',
      ),
    );

    const d = new Date();
    const day = [d.getFullYear() % 100, d.getMonth() + 1, d.getDate()]
      .map((n) => String(n).padStart(2, '0'))
      .join('');
    expect(await screen.findByLabelText('Name')).toHaveValue(`${me.username}_${day}`);
  });

  it('starts a new worklist on Scan QC and offers no Review task', async () => {
    await open();
    const project = await screen.findByText('Pulmonary Nodule Cohort', {}, { timeout: 3000 });
    await act(async () => fireEvent.click(project));
    const subjects = await screen.findByRole('listbox', { name: 'Subjects' }, { timeout: 3000 });
    const subject = await within(subjects).findByText('PN-0022', {}, { timeout: 3000 });
    await act(async () => fireEvent.click(subject));
    const sessions = await screen.findByRole('listbox', { name: 'Sessions' }, { timeout: 3000 });
    fireEvent.click((await within(sessions).findAllByRole('checkbox', {}, { timeout: 3000 }))[0]);
    fireEvent.click(
      within(screen.getByRole('region', { name: 'Selected sessions' })).getByText(
        'Add to worklist',
      ),
    );
    const tasks = await screen.findByRole('radiogroup', { name: 'Task for each session' });
    expect(within(tasks).getByRole('radio', { name: /^Scan QC/ })).toBeChecked();
    expect(within(tasks).queryByRole('radio', { name: /^Review/ })).not.toBeInTheDocument();
  });

  it.each([
    ['before any work', [], false],
    ['once a session is done', ['done'], true],
    ['once a session is skipped', ['skipped'], true],
  ] as const)("lets the owner change a worklist's task only %s", async (_, states, locked) => {
    localStorage.setItem('scout-data-explorer-sample-seeded', '1');
    const api = sampleApi();
    const me = await api.me();
    const sessions = await someSessions(api);
    await api.createList({
      name: 'Chest QC',
      kind: 'qc',
      items: sessions.map((s, i) => ({ session: s.id, state: states[i] || 'todo' })),
    });
    render(<App api={api} me={me} />);
    const card = await screen.findByText('Chest QC', {}, { timeout: 3000 });
    await act(async () => fireEvent.click(card));
    const change = await screen.findByRole('button', { name: 'Change task' }, { timeout: 3000 });
    if (locked) {
      expect(change).toBeDisabled();
      expect(change.parentElement).toHaveAttribute(
        'title',
        "Work has started, so the task can't change.",
      );
    } else expect(change).toBeEnabled();
  });

  it('marks finished worklists complete and puts them after the others', async () => {
    localStorage.setItem('scout-data-explorer-sample-seeded', '1');
    const api = sampleApi();
    const me = await api.me();
    const sessions = await someSessions(api);
    const items = sessions.map((s) => ({ session: s.id }));
    await api.createList({ kind: 'qc', name: 'Open review', items });
    await api.createList({
      kind: 'qc',
      name: 'Finished review',
      items: [
        { ...items[0], state: 'done' },
        { ...items[1], state: 'skipped' },
      ],
    });
    render(<App api={api} me={me} />);
    const section = (await screen.findByText('Finished review', {}, { timeout: 3000 })).closest(
      'section',
    )!;
    const cards = within(section).getAllByRole('button');
    expect(cards.map((c) => c.querySelector('.card-title')!.textContent)).toEqual([
      'Open review',
      'Finished review',
    ]);
    expect(within(cards[1]).getByText('Complete')).toBeInTheDocument();
    expect(within(cards[0]).queryByText('Complete')).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Worklists' }));
    const done = await screen.findByRole('menuitem', { name: /^Finished review/ });
    expect(within(done).getByText('Complete')).toBeInTheDocument();
    const open = screen.getByRole('menuitem', { name: /^Open review/ });
    expect(within(open).queryByText('Complete')).not.toBeInTheDocument();
  });

  it('marks worklists as experimental on the home page and on each worklist', async () => {
    const api = sampleApi();
    const me = await api.me();
    const sessions = await someSessions(api);
    await api.createList({ kind: 'qc', name: 'Solo QC', items: [{ session: sessions[0].id }] });
    render(<App api={api} me={me} />);
    const notice = (await screen.findByText('Experimental feature', {}, { timeout: 3000 })).closest(
      '[role="note"]',
    );
    expect(notice).toHaveTextContent(
      'Worklists may be removed completely or fundamentally changed in a subsequent version.',
    );
    await act(async () => fireEvent.click(await screen.findByText('Solo QC')));
    await screen.findByRole('heading', { name: 'Solo QC' });
    expect(screen.getByText('Experimental feature')).toBeVisible();
  });

  it.each([
    ['from Find', { ask: 'CT exams', filter: { modalities: ['CT'] } }, true],
    ['from a selection', {}, false],
  ])('offers to find matching sessions only on a worklist made %s', async (_, from, shown) => {
    const api = sampleApi();
    const me = await api.me();
    const sessions = await someSessions(api);
    await api.createList({
      kind: 'qc',
      name: 'Solo review',
      items: sessions.map((s) => ({ session: s.id })),
      ...from,
    });
    render(<App api={api} me={me} />);
    const card = await screen.findByText('Solo review', {}, { timeout: 3000 });
    await act(async () => fireEvent.click(card));
    await screen.findByRole('heading', { name: 'Solo review' });
    expect(screen.queryByRole('button', { name: 'Find matching sessions' }) !== null).toBe(shown);
  });

  it('shows scan QC one scan at a time, and opens its page with O', async () => {
    const api = sampleApi();
    const me = await api.me();
    const [s] = await someSessions(api, 1);
    await api.createList({ name: 'Solo QC', kind: 'qc', items: [{ session: s.id }] });
    await openInWorklist(api, me, 'Solo QC', s.label);
    const panel = await screen.findByRole('region', { name: 'Scan QC' }, { timeout: 3000 });
    expect(panel).toHaveFocus();
    const [first, second] = await within(panel).findAllByRole(
      'button',
      { name: /^Scan \S+, / },
      { timeout: 3000 },
    );
    expect(first).toHaveAttribute('aria-current', 'true');
    await act(async () => fireEvent.click(second));
    expect(second).toHaveAttribute('aria-current', 'true');
    const id = second.getAttribute('aria-label')!.replace(/^Scan (\S+), .*$/, '$1');
    expect(within(panel).getByRole('radiogroup')).toHaveAccessibleName(`Quality of scan ${id}`);

    await act(async () => fireEvent.keyDown(window, { key: 'o' }));
    const crumbs = screen.getByRole('navigation', { name: 'Breadcrumb' });
    const name = second.getAttribute('aria-label')!.replace(/^Scan (\S+), /, '$1 · ');
    expect(await within(crumbs).findByText(name)).toBeInTheDocument();
    await act(async () => fireEvent.keyDown(window, { key: 'k' }));
    expect(first).toHaveAttribute('aria-current', 'true');
    await act(async () => fireEvent.keyDown(window, { key: '1' }));
    expect(second).toHaveAttribute('aria-current', 'true');
  });

  it("links to XNAT's own pages only for holders of the legacy-xnat role", async () => {
    for (const legacyXnat of [true, false]) {
      const api = { ...sampleApi(), routed: true };
      const me = { ...(await api.me()), legacyXnat };
      const [s] = await someSessions(api, 1);
      history.pushState(null, '', `/p/${s.project}/s/${s.subjectId}/e/${s.id}`);
      const { unmount } = render(<App api={api} me={me} />);
      await screen.findByRole('tab', { name: /Scans/ }, { timeout: 3000 });
      expect(!!screen.queryByRole('link', { name: 'Legacy view' })).toBe(legacyXnat);
      await act(async () =>
        fireEvent.click(screen.getByRole('button', { name: 'More for this project' })),
      );
      expect(!!screen.queryByRole('menuitem', { name: 'Open in legacy view' })).toBe(legacyXnat);
      expect(screen.getByRole('menuitem', { name: 'Copy API path' })).toBeInTheDocument();
      unmount();
      history.replaceState(null, '', '/');
    }
  });

  it.each([
    ['owner', true],
    ['member', true],
    ['collaborator', false],
  ] as const)(
    'rates scans in scan QC, to XNAT and the worklist, only where a %s may set quality',
    async (role, may) => {
      const api = sampleApi();
      const me = await api.me();
      const [s] = await someSessions(api, 1);
      const projects = await api.projects();
      api.projects = async () => projects.map((p) => (p.id === s.project ? { ...p, role } : p));
      const quality = vi.spyOn(api, 'setScanQuality');
      const kept = vi.spyOn(api, 'setItem');
      await api.createList({ name: 'Solo QC', kind: 'qc', items: [{ session: s.id }] });
      await openInWorklist(api, me, 'Solo QC', s.label);
      const panel = await screen.findByRole('region', { name: 'Scan QC' }, { timeout: 3000 });
      const [first] = await within(panel).findAllByRole(
        'button',
        { name: /^Scan \S+, / },
        { timeout: 3000 },
      );
      const scan = first.getAttribute('aria-label')!.replace(/^Scan (\S+), .*$/, '$1');
      expect(within(panel).queryByRole('radiogroup') !== null).toBe(may);
      expect(screen.getByRole('button', { name: 'Pass, next' })).toBeInTheDocument();
      expect(screen.getByRole('button', { name: 'Fail' })).toBeInTheDocument();
      expect(within(panel).getByLabelText('Note')).toBeEnabled();
      await act(async () => fireEvent.keyDown(window, { key: '3' }));
      if (may) await act(async () => void (await quality.mock.results[0].value));
      await act(async () => fireEvent.keyDown(window, { key: 'p' }));
      await waitFor(() => expect(kept).toHaveBeenCalled());
      const result = kept.mock.calls[0][2].result as { verdict: string; scans: object };
      expect(result.verdict).toBe('pass');
      if (may) {
        expect(quality).toHaveBeenCalledWith(s.id, scan, 'unusable');
        expect(result.scans).toMatchObject({ [scan]: 'unusable' });
      } else {
        expect(quality).not.toHaveBeenCalled();
        expect(result.scans).not.toMatchObject({ [scan]: 'unusable' });
      }
    },
  );

  it('drops a rating XNAT refused, and saves no verdict while a rating is being written', async () => {
    const api = sampleApi();
    const me = await api.me();
    const [s] = await someSessions(api, 1);
    let answer: (ok: boolean) => void = () => {};
    vi.spyOn(api, 'setScanQuality').mockImplementation(
      () =>
        new Promise((ok, no) => {
          answer = (good) => (good ? ok(null) : no(new Error('XNAT said no.')));
        }),
    );
    const kept = vi.spyOn(api, 'setItem');
    await api.createList({ name: 'Solo QC', kind: 'qc', items: [{ session: s.id }] });
    await openInWorklist(api, me, 'Solo QC', s.label);
    const panel = await screen.findByRole('region', { name: 'Scan QC' }, { timeout: 3000 });
    const [first] = await within(panel).findAllByRole(
      'button',
      { name: /^Scan \S+, / },
      { timeout: 3000 },
    );
    const scan = first.getAttribute('aria-label')!.replace(/^Scan (\S+), .*$/, '$1');
    await act(async () => fireEvent.keyDown(window, { key: '3' }));
    await act(async () => fireEvent.keyDown(window, { key: 'p' }));
    expect(kept).not.toHaveBeenCalled();
    await act(async () => answer(false));
    expect(within(first).queryByText('Unusable')).not.toBeInTheDocument();
    await act(async () => fireEvent.keyDown(window, { key: 'p' }));
    await waitFor(() => expect(kept).toHaveBeenCalled());
    const result = kept.mock.calls[0][2].result as { scans: Record<string, string> };
    expect(result.scans[scan]).not.toBe('unusable');
  });

  it('writes one rating per scan at a time, and a refusal restores what XNAT last took', async () => {
    const api = sampleApi();
    const me = await api.me();
    const [s] = await someSessions(api, 1);
    const answers: ((ok: boolean) => void)[] = [];
    const quality = vi.spyOn(api, 'setScanQuality').mockImplementation(
      () =>
        new Promise((ok, no) => {
          answers.push((good) => (good ? ok(null) : no(new Error('XNAT said no.'))));
        }),
    );
    const kept = vi.spyOn(api, 'setItem');
    await api.createList({ name: 'Solo QC', kind: 'qc', items: [{ session: s.id }] });
    await openInWorklist(api, me, 'Solo QC', s.label);
    const panel = await screen.findByRole('region', { name: 'Scan QC' }, { timeout: 3000 });
    const [first, second] = await within(panel).findAllByRole(
      'button',
      { name: /^Scan \S+, / },
      { timeout: 3000 },
    );
    const id = (b: HTMLElement) => b.getAttribute('aria-label')!.replace(/^Scan (\S+), .*$/, '$1');
    const pick = (label: string) =>
      act(async () => fireEvent.click(within(panel).getByRole('radio', { name: label })));
    await pick('Usable');
    await act(async () => answers[0](true));
    await pick('Questionable');
    expect(within(panel).getByRole('radio', { name: 'Unusable' })).toBeDisabled();
    await pick('Unusable');
    expect(quality).toHaveBeenCalledTimes(2);
    await act(async () => fireEvent.click(second));
    await pick('Unusable');
    await act(async () => answers[2](true));
    await act(async () => answers[1](false));
    await act(async () => fireEvent.keyDown(window, { key: 'p' }));
    await waitFor(() => expect(kept).toHaveBeenCalled());
    const result = kept.mock.calls[0][2].result as { scans: Record<string, string> };
    expect(result.scans).toMatchObject({ [id(first)]: 'usable', [id(second)]: 'unusable' });
  });

  describe('one rating write per scan across every control', () => {
    async function rating() {
      const api = sampleApi();
      const me = await api.me();
      const [s] = await someSessions(api, 1);
      const answers: ((ok: boolean) => void)[] = [];
      const quality = vi.spyOn(api, 'setScanQuality').mockImplementation(
        () =>
          new Promise((ok, no) => {
            answers.push((good) => (good ? ok(null) : no(new Error('XNAT said no.'))));
          }),
      );
      const kept = vi.spyOn(api, 'setItem');
      const xnat = new Map((await api.scans(s.id)).map((x) => [x.id, x.quality || '']));
      await api.createList({ name: 'Solo QC', kind: 'qc', items: [{ session: s.id }] });
      await openInWorklist(api, me, 'Solo QC', s.label);
      const panel = await screen.findByRole('region', { name: 'Scan QC' }, { timeout: 3000 });
      const scans = await within(panel).findAllByRole(
        'button',
        { name: /^Scan \S+, / },
        { timeout: 3000 },
      );
      const id = (b: HTMLElement) =>
        b.getAttribute('aria-label')!.replace(/^Scan (\S+), .*$/, '$1');
      const radio = (label: string) =>
        within(screen.getByRole('region', { name: 'Scan QC' })).getByRole('radio', {
          name: label,
        });
      const pick = (label: string) => act(async () => fireEvent.click(radio(label)));
      const answer = (n: number, ok: boolean) => act(async () => answers[n](ok));
      return { api, s, xnat, quality, kept, panel, scans, id, radio, pick, answer };
    }

    it("locks the scan page's select while scan QC writes, and the other way round", async () => {
      const { quality, scans, id, radio, pick, answer } = await rating();
      await pick('Usable');
      await answer(0, true);
      await act(async () => fireEvent.keyDown(window, { key: 'o' }));
      const select = await screen.findByRole(
        'combobox',
        { name: `Quality of scan ${id(scans[0])}` },
        { timeout: 3000 },
      );
      await pick('Questionable');
      expect(select).toBeDisabled();
      await act(async () => fireEvent.change(select, { target: { value: 'unusable' } }));
      expect(quality).toHaveBeenCalledTimes(2);
      await answer(1, false);
      expect(select).toHaveValue('usable');
      expect(radio('Usable')).toHaveAttribute('aria-checked', 'true');
      await act(async () => fireEvent.change(select, { target: { value: 'unusable' } }));
      expect(radio('Questionable')).toBeDisabled();
      await answer(2, true);
      expect(radio('Unusable')).toHaveAttribute('aria-checked', 'true');
    });

    it('restores each scan to what XNAT last took when writes to two scans fail', async () => {
      const { xnat, kept, scans, id, pick, answer } = await rating();
      await pick('Usable');
      await answer(0, true);
      await pick('Questionable');
      await act(async () => fireEvent.click(scans[1]));
      await pick('Unusable');
      await answer(2, false);
      await answer(1, false);
      await act(async () => fireEvent.keyDown(window, { key: 'p' }));
      await waitFor(() => expect(kept).toHaveBeenCalled());
      const result = kept.mock.calls[0][2].result as { scans: Record<string, string> };
      expect(result.scans[id(scans[0])]).toBe('usable');
      expect(result.scans[id(scans[1])] || '').toBe(xnat.get(id(scans[1])));
    });

    it('saves no verdict on coming back while a rating write and the scan read are both out', async () => {
      const { api, s, kept, pick, answer } = await rating();
      await pick('Unusable');
      const scans = api.scans;
      const reads: (() => void)[] = [];
      api.scans = (id) => new Promise((ok) => reads.push(() => ok(scans(id))));
      const crumbs = screen.getByRole('navigation', { name: 'Breadcrumb' });
      await act(async () =>
        fireEvent.click(within(crumbs).getByRole('button', { name: 'Data Explorer' })),
      );
      const card = await screen.findByText('Solo QC', {}, { timeout: 3000 });
      await act(async () => fireEvent.click(card));
      const row = await screen.findByText(s.label, {}, { timeout: 3000 });
      await act(async () => fireEvent.click(row));
      const panel = await screen.findByRole('region', { name: 'Scan QC' }, { timeout: 3000 });
      await act(async () => fireEvent.keyDown(window, { key: 'p' }));
      await answer(0, true);
      await act(async () => fireEvent.keyDown(window, { key: 'p' }));
      expect(kept).not.toHaveBeenCalled();
      api.scans = scans;
      await act(async () => reads.forEach((read) => read()));
      await within(panel).findAllByRole('button', { name: /^Scan \S+, / }, { timeout: 3000 });
      await act(async () => fireEvent.keyDown(window, { key: 'p' }));
      await waitFor(() => expect(kept).toHaveBeenCalled());
    });

    it('keeps a rating being written when the reader leaves scan QC and comes back', async () => {
      const { s, kept, radio, pick, answer } = await rating();
      await pick('Unusable');
      const crumbs = screen.getByRole('navigation', { name: 'Breadcrumb' });
      await act(async () =>
        fireEvent.click(within(crumbs).getByRole('button', { name: 'Data Explorer' })),
      );
      const card = await screen.findByText('Solo QC', {}, { timeout: 3000 });
      await act(async () => fireEvent.click(card));
      const row = await screen.findByText(s.label, {}, { timeout: 3000 });
      await act(async () => fireEvent.click(row));
      const panel = await screen.findByRole('region', { name: 'Scan QC' }, { timeout: 3000 });
      await within(panel).findAllByRole('button', { name: /^Scan \S+, / }, { timeout: 3000 });
      expect(radio('Questionable')).toBeDisabled();
      await act(async () => fireEvent.keyDown(window, { key: 'p' }));
      expect(kept).not.toHaveBeenCalled();
      await answer(0, false);
      expect(radio('Unusable')).not.toHaveAttribute('aria-checked', 'true');
      expect(radio('Questionable')).toBeEnabled();
    });
  });

  it("shows scan QC without the session's page below it", async () => {
    const api = sampleApi();
    const me = await api.me();
    const [s] = await someSessions(api, 1);
    await api.createList({ name: 'Solo QC', kind: 'qc', items: [{ session: s.id }] });
    await openInWorklist(api, me, 'Solo QC', s.label);
    const panel = await screen.findByRole('region', { name: 'Scan QC' }, { timeout: 3000 });
    await within(panel).findAllByRole('button', { name: /^Scan \S+, / }, { timeout: 3000 });
    expect(screen.getAllByRole('list', { name: 'Scans' })).toHaveLength(1);
    expect(screen.queryByRole('tablist', { name: 'Session sections' })).not.toBeInTheDocument();
  });

  it("tells password managers to leave a worklist's Share field alone", async () => {
    const api = sampleApi();
    const me = await api.me();
    const [s] = await someSessions(api, 1);
    await api.createList({ name: 'Shared QC', kind: 'qc', items: [{ session: s.id }] });
    render(<App api={api} me={me} />);
    const card = await screen.findByText('Shared QC', {}, { timeout: 3000 });
    await act(async () => fireEvent.click(card));
    const share = await screen.findByRole('button', { name: /Share$/ }, { timeout: 3000 });
    await act(async () => fireEvent.click(share));
    expectNoFill(await screen.findByPlaceholderText('Add people by name or username'));
  });

  it("lists a session worked in scan QC among Home's recent sessions", async () => {
    const api = sampleApi();
    const me = await api.me();
    const s = (await someSessions(api, 10)).find((x) => !api.recent().some((r) => r.id === x.id))!;
    await api.createList({ name: 'Solo QC', kind: 'qc', items: [{ session: s.id }] });
    await openInWorklist(api, me, 'Solo QC', s.label);
    await screen.findByRole('region', { name: 'Scan QC' }, { timeout: 3000 });
    const crumbs = screen.getByRole('navigation', { name: 'Breadcrumb' });
    await act(async () =>
      fireEvent.click(within(crumbs).getByRole('button', { name: 'Data Explorer' })),
    );
    const heading = await screen.findByRole('heading', { name: 'Recent sessions' });
    expect(
      await within(heading.closest('section')!).findByText(s.label, {}, { timeout: 3000 }),
    ).toBeInTheDocument();
  });

  it('links a session in a worklist to its project', async () => {
    const api = sampleApi();
    const me = await api.me();
    const [s] = await someSessions(api, 1);
    const name = (await api.projects()).find((p) => p.id === s.project)!.name;
    await api.createList({ kind: 'annotate', name: 'Solo review', items: [{ session: s.id }] });
    await openInWorklist(api, me, 'Solo review', s.label);
    const link = await screen.findByRole('button', { name }, { timeout: 3000 });
    await act(async () => fireEvent.click(link));
    const crumbs = screen.getByRole('navigation', { name: 'Breadcrumb' });
    expect(within(crumbs).getByText(name)).toBeInTheDocument();
    expect(within(crumbs).queryByText('Solo review')).not.toBeInTheDocument();
  });

  it('keeps a way back to every session after unassigning your last one', async () => {
    const api = sampleApi();
    const me = await api.me();
    const sessions = await someSessions(api);
    await api.createList({
      kind: 'qc',
      name: 'Solo review',
      items: sessions.map((s) => ({ session: s.id })),
    });
    render(<App api={api} me={me} />);
    const card = await screen.findByText('Solo review', {}, { timeout: 3000 });
    await act(async () => fireEvent.click(card));

    const pick = await screen.findByRole('checkbox', { name: `Select ${sessions[0].label}` });
    fireEvent.click(pick);
    await act(async () =>
      fireEvent.change(screen.getByRole('combobox', { name: 'Assign to' }), {
        target: { value: me.username },
      }),
    );
    const yours = await screen.findByRole('tab', { name: /^Yours/ });
    await act(async () => fireEvent.click(yours));
    fireEvent.click(screen.getByRole('checkbox', { name: `Select ${sessions[0].label}` }));
    await act(async () => fireEvent.click(screen.getByRole('button', { name: 'Unassign' })));

    expect(await screen.findByText('Nothing is assigned to you here.')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('tab', { name: /^All/ }));
    expect(
      screen.getByRole('checkbox', { name: `Select ${sessions[1].label}` }),
    ).toBeInTheDocument();
  });
});

describe('session types XNAT failed to search', () => {
  it("are named in a subject's sessions", async () => {
    const api = sampleApi();
    const subjectSessions = api.subjectSessions;
    api.subjectSessions = async (p, s) => ({
      ...(await subjectSessions(p, s)),
      partial: ['xnat:ctSessionData'],
    });
    render(<App api={api} me={await api.me()} />);
    const project = await screen.findByText('Pulmonary Nodule Cohort', {}, { timeout: 3000 });
    await act(async () => fireEvent.click(project));
    const subjects = await screen.findByRole('listbox', { name: 'Subjects' }, { timeout: 3000 });
    const subject = await within(subjects).findByText('PN-0022', {}, { timeout: 3000 });
    await act(async () => fireEvent.click(subject));
    expect(await screen.findByText(/^Not searched: CT/)).toBeInTheDocument();
  });

  it('are named in quick search', async () => {
    const api = sampleApi();
    const quick = api.quick;
    api.quick = async (q) => ({ ...(await quick(q)), partial: ['xnat:mrSessionData'] });
    render(<App api={api} me={await api.me()} />);
    await screen.findByText('Pulmonary Nodule Cohort', {}, { timeout: 3000 });
    fireEvent.keyDown(window, { key: 'k', metaKey: true });
    fireEvent.change(await screen.findByRole('combobox'), { target: { value: 'PN' } });
    expect(await screen.findByText(/^Not searched: MR/, {}, { timeout: 3000 })).toBeInTheDocument();
  });
});

describe('download options', () => {
  const downloads = () => [
    ...screen.queryAllByRole('button', { name: /download/i }),
    ...screen.queryAllByRole('link', { name: /download/i }),
  ];

  it.each([true, false])('show on every page only when the site shows them (%s)', async (show) => {
    const api = sampleApi();
    const me = { ...(await api.me()), showDownloads: show };
    render(<App api={api} me={me} />);
    const project = await screen.findByText('Pulmonary Nodule Cohort', {}, { timeout: 3000 });
    expect(downloads().length > 0).toBe(show);

    await act(async () => fireEvent.click(project));
    const subjects = await screen.findByRole('listbox', { name: 'Subjects' }, { timeout: 3000 });
    const subject = await within(subjects).findByText('PN-0022', {}, { timeout: 3000 });
    await act(async () => fireEvent.click(subject));
    const sessions = await screen.findByRole('listbox', { name: 'Sessions' }, { timeout: 3000 });
    fireEvent.click((await within(sessions).findAllByRole('checkbox', {}, { timeout: 3000 }))[0]);
    expect(
      within(screen.getByRole('region', { name: 'Selected sessions' })).queryAllByRole('button'),
    ).toHaveLength(show ? 3 : 2);
    await act(async () => fireEvent.click(within(sessions).getAllByRole('option')[0]));
    await screen.findByRole('list', { name: 'Scans' }, { timeout: 3000 });
    expect(downloads().length > 0).toBe(show);

    await act(async () => fireEvent.click(screen.getByRole('tab', { name: /^Files/ })));
    await screen.findByRole('region', { name: 'Files' }, { timeout: 3000 });
    const group = (
      await screen.findAllByRole('button', { name: /^Show the files in/ }, { timeout: 3000 })
    )[0];
    fireEvent.click(group);
    expect(downloads().length > 0).toBe(show);
  });

  it.each([
    ['CT', 'CT exams', false],
    ['MR', 'MRI exams', true],
  ])('offer "Without localizers" only for MR sessions (%s)', async (modality, ask, shown) => {
    const api = sampleApi();
    const me = { ...(await api.me()), showDownloads: true };
    render(<App api={api} me={me} />);
    const find = await screen.findByRole('button', { name: 'Find sessions' }, { timeout: 3000 });
    await act(async () => fireEvent.click(find));
    const box = await screen.findByLabelText(
      'Describe the sessions you need',
      {},
      { timeout: 3000 },
    );
    fireEvent.change(box, { target: { value: ask } });
    await act(async () => fireEvent.click(screen.getByRole('button', { name: 'Find' })));
    const inUse = await screen.findByLabelText('Filters in use', {}, { timeout: 3000 });
    await within(inUse).findByRole('button', { name: `Remove ${modality}` }, { timeout: 3000 });
    fireEvent.click(await pageBox());
    const tray = screen.getByRole('region', { name: 'Selected sessions' });
    await act(async () => fireEvent.click(within(tray).getByRole('button', { name: 'Download' })));

    const types = await screen.findByRole('group', { name: 'Scan types' }, { timeout: 3000 });
    expect(
      within(types).queryAllByText(/Topogram|3-Plane Loc|AAHead_Scout/).length,
    ).toBeGreaterThan(0);
    expect(screen.getByRole('button', { name: 'All' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Without localizers' }) !== null).toBe(shown);
  });

  it.each([true, false])('show on a worklist only when the site shows them (%s)', async (show) => {
    const api = sampleApi();
    const me = { ...(await api.me()), showDownloads: show };
    const sessions = await someSessions(api);
    await api.createList({
      kind: 'qc',
      name: 'Solo review',
      items: sessions.map((s) => ({ session: s.id })),
    });
    render(<App api={api} me={me} />);
    const card = await screen.findByText('Solo review', {}, { timeout: 3000 });
    await act(async () => fireEvent.click(card));
    await screen.findByRole('heading', { name: 'Solo review' });
    expect(downloads().length > 0).toBe(show);
  });

  it('keep a folder download going while the user moves around the app', async () => {
    const api = sampleApi();
    const me = { ...(await api.me()), showDownloads: true };
    const ids = (await someSessions(api)).map((s) => s.id);
    const scans = await api.scans(ids[0]);
    await api.createDownload({
      sessions: ids,
      scanTypes: [...new Set(scans.map((s) => s.type || s.desc))],
      formats: ['DICOM'],
      layout: 'session',
      simplified: true,
      mode: 'folder',
    });
    render(<App api={api} me={me} />);
    const toList = () => fireEvent.click(screen.getByRole('button', { name: /^Downloads/ }));

    await act(async () => toList());
    const start = await screen.findByRole('button', { name: 'Start' }, { timeout: 3000 });
    await act(async () => fireEvent.click(start));
    const go = await screen.findByRole('button', { name: 'Start download' }, { timeout: 5000 });
    await act(async () => fireEvent.click(go));
    await act(async () => toList());
    const show = await screen.findByRole('button', { name: 'Show' }, { timeout: 3000 });
    await act(async () => fireEvent.click(show));

    expect(
      await screen.findByRole('heading', { name: /^All .* files? saved$/ }, { timeout: 5000 }),
    ).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Start download' })).not.toBeInTheDocument();
  });

  describe('a finished folder download', () => {
    const LOCK = 'data-explorer-download:';
    let held: Set<string>;
    beforeEach(() => {
      held = new Set();
      Object.defineProperty(navigator, 'locks', {
        configurable: true,
        value: {
          query: async () => ({ held: [...held].map((name) => ({ name })), pending: [] }),
          request: async (name: string, opts: unknown, cb?: (l: unknown) => unknown) => {
            const fn = (cb || opts) as (l: unknown) => unknown;
            if (held.has(name)) return fn(null);
            held.add(name);
            try {
              return await fn({ name });
            } finally {
              held.delete(name);
            }
          },
        },
      });
    });
    afterEach(() => {
      delete (navigator as { locks?: unknown }).locks;
      delete (window as { showDirectoryPicker?: unknown }).showDirectoryPicker;
      history.replaceState(null, '', '/');
    });
    const finished = async (api: Api) => {
      const ids = (await someSessions(api)).map((s) => s.id);
      const scans = await api.scans(ids[0]);
      const { id } = await api.createDownload({
        sessions: ids,
        scanTypes: [...new Set(scans.map((s) => s.type || s.desc))],
        formats: ['DICOM'],
        layout: 'session',
        simplified: true,
        mode: 'folder',
      });
      await api.updateDownload(id, {
        status: 'done',
        filesTotal: 12,
        filesDone: 12,
        bytesTotal: 6_000_000,
        bytesDone: 6_000_000,
      });
      return id;
    };

    it('reads as finished, not as open in another tab, while its tab stays open', async () => {
      const api = sampleApi();
      const id = await finished(api);
      held.add(LOCK + id);
      render(<App api={api} me={{ ...(await api.me()), showDownloads: true }} />);
      await act(async () => fireEvent.click(screen.getByRole('button', { name: /^Downloads/ })));
      expect(await screen.findByRole('button', { name: 'Open' }, { timeout: 3000 })).toBeVisible();
      expect(screen.getByText('Finished')).toBeInTheDocument();
      expect(screen.queryByText(/in another tab/)).not.toBeInTheDocument();
    });

    it('opens as a summary of what was saved, without asking for a folder', async () => {
      const api = { ...sampleApi(), routed: true };
      const id = await finished(api);
      (window as { showDirectoryPicker?: unknown }).showDirectoryPicker = () => {
        throw new Error('The page asked for a folder.');
      };
      history.pushState(null, '', `/downloads/${id}`);
      render(<App api={api} me={{ ...(await api.me()), showDownloads: true }} />);

      expect(
        await screen.findByRole('heading', { name: 'All 12 files saved' }, { timeout: 3000 }),
      ).toBeInTheDocument();
      expect(screen.getByRole('button', { name: 'Download again' })).toBeInTheDocument();
      await new Promise((r) => setTimeout(r, 300));
      expect(screen.queryByRole('button', { name: /folder|Start|Resume/ })).toBeNull();
      expect(await api.getDownload(id)).toMatchObject({ status: 'done', filesDone: 12 });
    });

    it("lets go of the tab's lock once it finishes", async () => {
      const api = sampleApi();
      const ids = (await someSessions(api)).map((s) => s.id);
      const scans = await api.scans(ids[0]);
      const { id } = await api.createDownload({
        sessions: ids,
        scanTypes: [...new Set(scans.map((s) => s.type || s.desc))],
        formats: ['DICOM'],
        layout: 'session',
        simplified: true,
        mode: 'folder',
      });
      render(<App api={api} me={{ ...(await api.me()), showDownloads: true }} />);
      await act(async () => fireEvent.click(screen.getByRole('button', { name: /^Downloads/ })));
      const start = await screen.findByRole('button', { name: 'Start' }, { timeout: 3000 });
      await act(async () => fireEvent.click(start));
      const go = await screen.findByRole('button', { name: 'Start download' }, { timeout: 5000 });
      expect(held.has(LOCK + id)).toBe(true);
      await act(async () => fireEvent.click(go));
      await screen.findByRole('heading', { name: /^All .* files? saved$/ }, { timeout: 5000 });
      await waitFor(() => expect(held.has(LOCK + id)).toBe(false));
    });
  });

  it.each([true, false])(
    'open from the address only when the site shows them (%s)',
    async (show) => {
      history.pushState(null, '', '/downloads/650ceba8-4545-4713-a8a8-ae607ded38a0');
      try {
        const api = { ...sampleApi(), routed: true };
        const me = { ...(await api.me()), showDownloads: show };
        render(<App api={api} me={me} />);
        expect(
          await screen.findByText(
            show ? /This download does not exist/ : 'Pulmonary Nodule Cohort',
            {},
            { timeout: 3000 },
          ),
        ).toBeInTheDocument();
      } finally {
        history.replaceState(null, '', '/');
      }
    },
  );

  describe('the download tab', () => {
    const id = '650ceba8-4545-4713-a8a8-ae607ded38a0';
    afterEach(() => {
      Object.defineProperty(window, 'parent', { configurable: true, value: window });
      history.replaceState(null, '', '/');
    });
    const open = async (launchpadUrl: string) => {
      const api = { ...sampleApi(), routed: true };
      const [first] = await someSessions(api, 1);
      await api.createDownload({
        sessions: [first.id],
        scanTypes: ['T1'],
        formats: ['DICOM'],
        layout: 'session',
        simplified: true,
        mode: 'folder',
        id,
      });
      history.pushState(null, '', `/downloads/${id}`);
      render(<App api={api} me={{ ...(await api.me()), showDownloads: true, launchpadUrl }} />);
    };

    it('shows only its download, with the way back through the launchpad', async () => {
      await open('https://scout.example.org');
      expect(
        await screen.findByRole('heading', { name: /^Download / }, { timeout: 3000 }),
      ).toBeInTheDocument();
      expect(screen.queryByRole('navigation', { name: 'Breadcrumb' })).toBeNull();
      for (const name of [/Search/, /Find sessions/, /^Downloads/, /Worklists/])
        expect(screen.queryByRole('button', { name })).toBeNull();
      expect(screen.getByRole('link', { name: 'All downloads' })).toHaveAttribute(
        'href',
        `https://scout.example.org/open/${location.host}/downloads`,
      );
    });

    it('offers no way out without a launchpad', async () => {
      await open('');
      await screen.findByRole('heading', { name: /^Download / }, { timeout: 3000 });
      expect(screen.queryAllByRole('link')).toHaveLength(0);
    });

    it('keeps the app around it inside the launchpad', async () => {
      Object.defineProperty(window, 'parent', {
        configurable: true,
        value: { postMessage: () => {} },
      });
      await open('');
      expect(screen.getByRole('navigation', { name: 'Breadcrumb' })).toBeInTheDocument();
      expect(
        await screen.findByRole('heading', { name: 'Downloads run in their own tab' }),
      ).toBeInTheDocument();
      await act(async () => fireEvent.click(screen.getByRole('button', { name: /^Downloads/ })));
      expect(
        await screen.findByRole('button', { name: 'Start' }, { timeout: 3000 }),
      ).toBeInTheDocument();
    });
  });

  describe('a download made again', () => {
    afterEach(() => {
      delete (window as { showDirectoryPicker?: unknown }).showDirectoryPicker;
      history.replaceState(null, '', '/');
    });

    it('saves to a folder of its own, and keeps that folder when resumed', async () => {
      (window as { showDirectoryPicker?: unknown }).showDirectoryPicker = () => {};
      const api = { ...sampleApi(), routed: true };
      const me = { ...(await api.me()), showDownloads: true };
      const ids = (await someSessions(api)).map((s) => s.id);
      const scans = await api.scans(ids[0]);
      const plan = {
        sessions: ids,
        scanTypes: [...new Set(scans.map((s) => s.type || s.desc))],
        formats: ['DICOM'],
        layout: 'session',
        simplified: true,
        mode: 'folder' as const,
      };
      const make = async () => {
        await new Promise((r) => setTimeout(r, 5));
        return (await api.createDownload(plan)).id;
      };
      const folder = async (id: string) => {
        history.pushState(null, '', `/downloads/${id}`);
        const view = render(<App api={api} me={me} />);
        const name = await screen.findByText(/^data-explorer-2-sessions-/, {}, { timeout: 5000 });
        const text = name.textContent;
        view.unmount();
        return text;
      };
      const first = await make();
      const again = await make();
      const base = `data-explorer-2-sessions-${new Date().toISOString().slice(0, 10)}`;
      const one = await folder(first);
      const two = await folder(again);
      expect(one?.startsWith(`${base}-`)).toBe(true);
      expect(two?.startsWith(`${base}-`)).toBe(true);
      expect(two).not.toBe(one);
      await make();
      expect(await folder(again)).toBe(two);
    });
  });
});

describe('the live site', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    history.replaceState(null, '', '/');
  });
  const me: Me = {
    username: 'u',
    name: 'U',
    xnatUrl: '',
    launchpadUrl: '',
    showDownloads: false,
  };
  const row = (id: string, subjectId: string, subjectLabel: string, date: string): Session => ({
    id,
    label: `${subjectLabel}_${id}`,
    project: 'P1',
    subjectId,
    subjectLabel,
    date,
    modality: 'MR',
    accession: '',
    type: 'MRI BRAIN',
    inserted: date,
    xsiType: 'xnat:mrSessionData',
  });
  const E1 = row('E1', 'S1', 'Alpha', '2024-05-01');
  const E2 = row('E2', 'S1', 'Alpha', '2025-06-01');
  const E3 = row('E3', 'S2', 'Beta', '2026-01-02');
  type Route = unknown | ((body: unknown, url: string) => unknown);
  /** XNAT through the app's backend: answers by method and path, and records every URL. */
  function server(extra: Record<string, Route> = {}) {
    const calls: { method: string; url: string; body: unknown }[] = [];
    const routes: Record<string, Route> = {
      'GET /api/projects': { projects: [{ id: 'P1', name: 'Project One', role: 'owner' }] },
      'GET /api/projects/counts': {
        counts: { P1: { MR: 3, CT: 0, PET: 0, other: 0, total: 3 } },
        built: 0,
      },
      'GET /api/incoming': { sessions: [] },
      'GET /api/projects/P1/sessions': {
        total: 3,
        page: 1,
        size: 50,
        rows: [E3, E2, E1],
        facets: {
          modality: [{ value: 'MR', count: 3 }],
          year: [
            { value: '2024', count: 1 },
            { value: '2025', count: 1 },
            { value: '2026', count: 1 },
          ],
        },
      },
      'GET /api/projects/P1/subjects': {
        total: 2,
        page: 1,
        size: 100,
        rows: [
          { id: 'S2', label: 'Beta', sessions: 1 },
          { id: 'S1', label: 'Alpha', sessions: 2 },
        ],
      },
      'GET /api/projects/P1/subjects/S1/sessions': { rows: [E2, E1] },
      'POST /api/sessions/lookup': (body: unknown) => ({
        sessions: [E1, E2, E3].filter((s) => (body as { ids: string[] }).ids.includes(s.id)),
      }),
      ...extra,
    };
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string, init?: RequestInit) => {
        const method = init?.method || 'GET';
        const body = init?.body ? JSON.parse(String(init.body)) : undefined;
        calls.push({ method, url, body });
        const r = routes[`${method} ${url.split('?')[0]}`];
        if (r === undefined)
          return new Response(JSON.stringify({ detail: 'Not found' }), { status: 404 });
        const out = await (typeof r === 'function' ? r(body, url) : r);
        return out instanceof Response ? out : new Response(JSON.stringify(out));
      }),
    );
    return calls;
  }
  const found = (token: string, rows: Session[], total = rows.length, page = 1) => ({
    token,
    total,
    page,
    size: 50,
    rows,
    facets: {
      modality: [{ value: 'MR', count: total }],
      project: [{ value: 'P1', count: total }],
      year: [{ value: '2025', count: total }],
    },
  });
  const noFullListing = (calls: { url: string }[]) =>
    expect(calls.filter((c) => /^\/api\/sessions(\?|$)/.test(c.url))).toEqual([]);

  it('shows a project the user was added to on the next page once the list is stale', async () => {
    const projects = [{ id: 'P1', name: 'Project One', role: 'owner' }];
    server({ 'GET /api/projects': () => ({ projects }) });
    render(<App api={liveApi()} me={me} />);
    await screen.findByText('Project One');
    projects.push({ id: 'P2', name: 'Project Two', role: 'member' });
    vi.spyOn(Date, 'now').mockReturnValue(Date.now() + FRESH_MS + 1);
    try {
      await act(async () => fireEvent.click(screen.getByText('Project One')));
      await act(async () => fireEvent.click(screen.getByRole('button', { name: 'Data Explorer' })));
      expect(await screen.findByText('Project Two')).toBeInTheDocument();
    } finally {
      vi.restoreAllMocks();
    }
  });

  it("opens a link to a session without its subject at the session's subject", async () => {
    server({ 'GET /api/sessions/E1': E1 });
    history.pushState(null, '', '/p/P1/e/E1');
    render(<App api={liveApi()} me={me} />);
    await waitFor(() => expect(location.pathname).toBe('/p/P1/s/S1/e/E1'));
    expect(await screen.findByRole('listbox', { name: 'Sessions' })).toBeInTheDocument();
    await waitFor(() =>
      expect(screen.getByRole('heading', { name: 'Alpha_E1' })).toBeInTheDocument(),
    );
  });

  it('opens a link to a project made after the list was read, asking for a fresh list once', async () => {
    const calls = server({
      'GET /api/projects': (_: unknown, url: string) => ({
        projects: [
          { id: 'P1', name: 'Project One', role: 'owner' },
          ...(url.includes('fresh=true') ? [{ id: 'P2', name: 'Project Two', role: 'owner' }] : []),
        ],
      }),
    });
    history.pushState(null, '', '/p/P2');
    render(<App api={liveApi()} me={me} />);
    expect(await screen.findByRole('heading', { name: 'Project Two' })).toBeInTheDocument();
    expect(calls.filter((c) => c.url === '/api/projects?fresh=true')).toHaveLength(1);
  });

  it("reads each view's own page from XNAT, and never a listing of every session", async () => {
    const calls = server({ 'POST /api/find': found('t1', [E3]) });
    render(<App api={liveApi()} me={me} />);
    expect(
      await screen.findByRole('img', { name: '3 sessions: MR 3, CT 0, PET 0, Other 0' }),
    ).toBeInTheDocument();
    await act(async () => fireEvent.click(screen.getByText('Project One')));
    const latest = await screen.findByRole('region', { name: 'Latest exams' });
    expect(within(latest).getByText('Beta')).toBeInTheDocument();
    const subjects = screen.getByRole('listbox', { name: 'Subjects' });
    const target1 = await within(subjects).findByText('Alpha');
    await act(async () => fireEvent.click(target1));
    const sessions = await screen.findByRole('listbox', { name: 'Sessions' });
    await within(sessions).findByText('Alpha_E2');
    await act(async () => fireEvent.click(within(sessions).getByText('Alpha_E1')));
    expect(await screen.findByRole('heading', { name: 'Alpha_E1' })).toBeInTheDocument();

    await act(async () =>
      fireEvent.click(screen.getByRole('button', { name: 'Find sessions in Project One' })),
    );
    expect(await screen.findByText('Beta_E3')).toBeInTheDocument();
    expect(calls.find((c) => c.method === 'POST' && c.url === '/api/find')?.body).toEqual({
      projects: ['P1'],
      sort: 'date',
      dir: 'desc',
      size: 50,
    });
    noFullListing(calls);
  });

  it('pages and sorts a project’s sessions on the server', async () => {
    const calls = server({
      'GET /api/projects/P1/sessions': (_: unknown, url: string) => ({
        total: 120,
        page: +(new URL(url, 'http://x').searchParams.get('page') || 1),
        size: 50,
        rows: [url.includes('page=2') ? E1 : E3],
        facets: { modality: [{ value: 'MR', count: 120 }], year: [] },
      }),
    });
    history.pushState(null, '', '/p/P1/sessions');
    render(<App api={liveApi()} me={me} />);
    expect(await screen.findByText('1–50 of 120 sessions')).toBeInTheDocument();
    await act(async () => fireEvent.click(screen.getByRole('button', { name: 'Page 2' })));
    expect(await screen.findByText('51–100 of 120 sessions')).toBeInTheDocument();
    expect(screen.getByText('Alpha_E1')).toBeInTheDocument();
    await act(async () =>
      fireEvent.click(
        within(screen.getByRole('columnheader', { name: /^Session/ })).getByRole('button'),
      ),
    );
    await screen.findByText('1–50 of 120 sessions');
    const pages = calls.filter((c) => c.url.startsWith('/api/projects/P1/sessions?'));
    expect(pages.map((c) => c.url)).toEqual(
      expect.arrayContaining([
        '/api/projects/P1/sessions?sort=date&dir=desc&page=2&size=50',
        '/api/projects/P1/sessions?sort=label&dir=asc&page=1&size=50',
      ]),
    );
    noFullListing(calls);
  });

  it("shows one count of a project's sessions across its page, the newest the server read", async () => {
    // What the server's search holds as the project fills, and when it was built.
    const reads = [
      [5, 1000],
      [7, 2000],
      [6, 1500],
    ];
    let phase = 0;
    const read = ([total, asOf]: number[]) => ({
      total,
      page: 1,
      size: 50,
      rows: [E3],
      asOf,
      facets: {
        modality: [{ value: 'MR', count: total }],
        year: [{ value: '2026', count: total }],
      },
    });
    server({
      'GET /api/projects/P1/sessions': (_: unknown, url: string) =>
        new URL(url, 'http://x').searchParams.get('modality')
          ? read([2, 9000])
          : read(reads[phase]),
    });
    const api = liveApi();
    const sessions = api.projectSessions;
    api.projectSessions = (pid, q) =>
      phase === 2
        ? new Promise((r) => setTimeout(r, 1500)).then(() => sessions(pid, q))
        : sessions(pid, q);
    history.pushState(null, '', '/p/P1');
    render(<App api={api} me={me} />);
    const header = () => screen.getByText(/ sessions?$/, { selector: '.p-meta span' });
    const box = () =>
      screen.getByText('Sessions', { selector: '.stat > span' }).parentElement?.querySelector('b');
    expect(await screen.findByText('5', { selector: '.stat b' })).toBeInTheDocument();
    expect(header()).toHaveTextContent('5 sessions');

    const now = Date.now();
    try {
      phase = 1;
      vi.spyOn(Date, 'now').mockReturnValue(now + FRESH_MS + 1);
      await act(async () => fireEvent.click(screen.getByRole('tab', { name: 'Sessions' })));
      expect(await screen.findByText('7 sessions', { selector: '.pager-n' })).toBeInTheDocument();
      expect(header()).toHaveTextContent('7 sessions');
      const modality = screen.getByRole('group', { name: 'Modality' });
      expect(within(modality).getByRole('button', { name: /^All/ })).toHaveTextContent('All7');
      expect(within(modality).getByRole('button', { name: /^MR/ })).toHaveTextContent('MR7');

      await act(async () => fireEvent.click(within(modality).getByRole('button', { name: /^MR/ })));
      expect(await screen.findByText('2 sessions', { selector: '.pager-n' })).toBeInTheDocument();
      expect(header()).toHaveTextContent('7 sessions');

      phase = 2;
      vi.spyOn(Date, 'now').mockReturnValue(now + 2 * (FRESH_MS + 1));
      await act(async () => fireEvent.click(screen.getByRole('tab', { name: 'Browse' })));
      expect(
        await screen.findByText('Reading 7 sessions from XNAT…', {}, { timeout: 1400 }),
      ).toBeVisible();
      await screen.findByRole('region', { name: 'Latest exams' }, { timeout: 3000 });
      expect(box()).toHaveTextContent(/^7$/);
      expect(header()).toHaveTextContent('7 sessions');
      expect(
        within(screen.getByRole('list', { name: 'Sessions by modality' })).getByRole('listitem'),
      ).toHaveTextContent('MR7100%');
    } finally {
      vi.restoreAllMocks();
    }
  });

  it("doesn't count a filtered view as the whole project while a filter clears", async () => {
    // Each filtered view has a search of its own, which may have been built later. Only a read
    // of every session holds Alpha's, so its row shows once that read has come back.
    const read = (total: number, asOf: number, rows = [E3]) => ({
      total,
      page: 1,
      size: 50,
      rows,
      asOf,
      facets: { modality: [{ value: 'MR', count: total }], year: [] },
    });
    server({
      'GET /api/projects/P1/sessions': (_: unknown, url: string) => {
        const p = new URL(url, 'http://x').searchParams;
        return p.get('modality')
          ? read(2, 9000)
          : p.get('q')
            ? read(1, 9000)
            : read(40, 1000, [E3, E1]);
      },
    });
    const alpha = () => screen.queryByRole('row', { name: /Alpha/ });
    let slow = false;
    const api = liveApi();
    const sessions = api.projectSessions;
    api.projectSessions = (pid, q) =>
      slow && !q.q && !q.modality?.length
        ? new Promise((r) => setTimeout(r, 1500)).then(() => sessions(pid, q))
        : sessions(pid, q);
    history.pushState(null, '', '/p/P1/sessions');
    render(<App api={api} me={me} />);
    const pager = () => screen.getByText(/ sessions?$/, { selector: '.pager-n' });
    const header = () => screen.getByText(/ sessions?$/, { selector: '.p-meta span' });
    const modality = () => screen.getByRole('group', { name: 'Modality' });
    const all = () => within(modality()).getByRole('button', { name: /^All/ });
    expect(await screen.findByText('40 sessions', { selector: '.pager-n' })).toBeInTheDocument();

    await act(async () => fireEvent.click(within(modality()).getByRole('button', { name: /^MR/ })));
    expect(await screen.findByText('2 sessions', { selector: '.pager-n' })).toBeInTheDocument();
    expect(alpha()).toBeNull();
    slow = true;
    await act(async () => fireEvent.click(all()));
    expect(alpha()).toBeNull();
    expect(pager()).toHaveTextContent('40 sessions');
    expect(header()).toHaveTextContent('40 sessions');
    await waitFor(() => expect(alpha()).not.toBeNull(), { timeout: 3000 });
    expect(pager()).toHaveTextContent('40 sessions');
    expect(header()).toHaveTextContent('40 sessions');

    slow = false;
    fireEvent.change(screen.getByLabelText('Filter sessions'), { target: { value: 'Beta' } });
    expect(
      await screen.findByText('1 session', { selector: '.pager-n' }, { timeout: 3000 }),
    ).toBeInTheDocument();
    expect(all()).toHaveTextContent('All1');
    expect(alpha()).toBeNull();
    slow = true;
    fireEvent.change(screen.getByLabelText('Filter sessions'), { target: { value: '' } });
    await act(async () => new Promise((r) => setTimeout(r, 600)));
    expect(alpha()).toBeNull();
    expect(all()).toHaveTextContent('All40');
    expect(pager()).toHaveTextContent('40 sessions');
    expect(header()).toHaveTextContent('40 sessions');
    await waitFor(() => expect(alpha()).not.toBeNull(), { timeout: 3000 });
    expect(all()).toHaveTextContent('All40');
    expect(pager()).toHaveTextContent('40 sessions');
  });

  it.each([
    ['were built at the same time', 1000],
    ['say nothing of when they were built', undefined],
  ])('shows the same read everywhere on a project page when two reads %s', async (_, asOf) => {
    let phase = 0;
    server({
      'GET /api/projects/P1/sessions': () => ({
        total: phase ? 7 : 5,
        page: 1,
        size: 50,
        rows: [E3],
        ...(asOf === undefined ? {} : { asOf }),
        facets: { modality: [{ value: 'MR', count: phase ? 7 : 5 }], year: [] },
      }),
    });
    history.pushState(null, '', '/p/P1');
    render(<App api={liveApi()} me={me} />);
    expect(await screen.findByText('5', { selector: '.stat b' })).toBeInTheDocument();
    const now = Date.now();
    try {
      phase = 1;
      vi.spyOn(Date, 'now').mockReturnValue(now + FRESH_MS + 1);
      await act(async () => fireEvent.click(screen.getByRole('tab', { name: 'Sessions' })));
      expect(await screen.findByText('7 sessions', { selector: '.pager-n' })).toBeInTheDocument();
      expect(screen.getByText(/ sessions?$/, { selector: '.p-meta span' })).toHaveTextContent(
        '7 sessions',
      );
      expect(
        within(screen.getByRole('group', { name: 'Modality' })).getByRole('button', {
          name: /^All/,
        }),
      ).toHaveTextContent('All7');
    } finally {
      vi.restoreAllMocks();
    }
  });

  it("opens another project's subjects at their first page", async () => {
    const pageOf = (url: string) => +(new URL(url, 'http://x').searchParams.get('page') || 1);
    server({
      'GET /api/projects': {
        projects: [
          { id: 'P1', name: 'Project One', role: 'owner' },
          { id: 'P2', name: 'Project Two', role: 'owner' },
        ],
      },
      'GET /api/projects/P1/subjects': (_: unknown, url: string) => ({
        total: 250,
        page: pageOf(url),
        size: 100,
        rows: [{ id: `S${pageOf(url)}`, label: `Subject on page ${pageOf(url)}` }],
      }),
      'GET /api/projects/P2/subjects': (_: unknown, url: string) => ({
        total: 1,
        page: pageOf(url),
        size: 100,
        rows: pageOf(url) === 1 ? [{ id: 'S9', label: 'Gamma' }] : [],
      }),
      'GET /api/projects/P2/sessions': { total: 0, page: 1, size: 50, rows: [] },
    });
    history.pushState(null, '', '/p/P1');
    render(<App api={liveApi()} me={me} />);
    await screen.findByText('Subject on page 1');
    await act(async () => fireEvent.click(screen.getByRole('button', { name: 'Page 3' })));
    await screen.findByText('Subject on page 3');
    const crumbs = screen.getByRole('navigation', { name: 'Breadcrumb' });
    await act(async () =>
      fireEvent.click(within(crumbs).getByRole('button', { name: /Project One/ })),
    );
    await act(async () =>
      fireEvent.click(await screen.findByRole('menuitem', { name: /Project Two/ })),
    );
    expect(await screen.findByText('Gamma')).toBeInTheDocument();
  });

  it("builds Find's search again when XNAT has let it expire", async () => {
    let built = 0;
    const calls = server({
      'POST /api/find': () => found(`t${++built}`, [E3], 120),
      'GET /api/find/t1': () =>
        new Response(JSON.stringify({ detail: 'This search has expired.' }), { status: 410 }),
      'GET /api/find/t2': { total: 120, page: 2, size: 50, rows: [E1] },
    });
    history.pushState(null, '', '/find?f=' + encodeURIComponent('{"modalities":["MR"]}'));
    render(<App api={liveApi()} me={me} />);
    expect(await screen.findByText('Beta_E3')).toBeInTheDocument();
    await act(async () => fireEvent.click(screen.getByRole('button', { name: 'Page 2' })));
    expect(await screen.findByText('Alpha_E1')).toBeInTheDocument();
    expect(calls.filter((c) => c.method === 'POST' && c.url === '/api/find')).toHaveLength(2);
    expect(calls.map((c) => c.url)).toEqual(
      expect.arrayContaining([
        '/api/find/t1?page=2&sort=date&dir=desc',
        '/api/find/t2?page=2&sort=date&dir=desc',
      ]),
    );
  });

  it('knows an email-style user by their XNAT login among a project’s members', async () => {
    server({
      'GET /api/projects/P1/people': {
        people: [
          { login: 'jane_wustl.edu', name: 'Jane Doe', email: '', role: 'owner' },
          { login: 'bob', name: 'Bob Bell', email: '', role: 'member' },
        ],
      },
      'GET /api/projects/P1/access': { requests: [] },
      'GET /api/people': {
        people: [
          { username: 'jane@wustl.edu', login: 'jane_wustl.edu', name: 'Jane Doe', xnat: true },
          { username: 'carl@wustl.edu', login: 'carl_wustl.edu', name: 'Carl Moss', xnat: true },
        ],
      },
    });
    history.pushState(null, '', '/p/P1/people');
    const jane = { ...me, username: 'jane@wustl.edu', xnatLogin: 'jane_wustl.edu' };
    render(<App api={liveApi()} me={jane} />);
    const you = await screen.findByText('(you)', {}, { timeout: 3000 });
    const row = you.closest('tr')!;
    expect(within(row).getByText('jane_wustl.edu')).toBeInTheDocument();
    await act(async () => fireEvent.click(row));
    const drawer = screen.getByRole('dialog', { name: 'Jane Doe' });
    expect(within(drawer).getByRole('button', { name: 'Remove from project' })).toBeDisabled();
    await act(async () => fireEvent.click(within(drawer).getByRole('button', { name: 'Close' })));

    await act(async () => fireEvent.click(screen.getByRole('button', { name: 'Add people' })));
    fireEvent.change(screen.getByPlaceholderText('Name or username'), {
      target: { value: 'wustl' },
    });
    const found = await screen.findByRole('listbox', { name: 'People' });
    expect(await within(found).findByText('carl@wustl.edu', {}, { timeout: 3000 })).toBeVisible();
    expect(within(found).queryByText('Jane Doe')).toBeNull();
  });

  it("tells password managers to leave a project's Add people field alone", async () => {
    server({
      'GET /api/projects/P1/people': {
        people: [{ login: 'jane_wustl.edu', name: 'Jane Doe', email: '', role: 'owner' }],
      },
      'GET /api/projects/P1/access': { requests: [] },
    });
    history.pushState(null, '', '/p/P1/people');
    const jane = { ...me, username: 'jane@wustl.edu', xnatLogin: 'jane_wustl.edu' };
    render(<App api={liveApi()} me={jane} />);
    const add = await screen.findByRole('button', { name: 'Add people' }, { timeout: 3000 });
    await act(async () => fireEvent.click(add));
    expectNoFill(screen.getByPlaceholderText('Name or username'));
  });

  it('names the session types XNAT could not search, in Find and a project', async () => {
    server({
      'POST /api/find': { ...found('t1', [E3]), partial: ['xnat:ctSessionData'] },
      'GET /api/projects/P1/sessions': {
        total: 1,
        page: 1,
        size: 50,
        rows: [E3],
        facets: { modality: [{ value: 'MR', count: 1 }], year: [] },
        partial: ['xnat:ctSessionData', 'xnat:petSessionData'],
      },
    });
    history.pushState(null, '', '/find?f=' + encodeURIComponent('{"modalities":["MR"]}'));
    const { unmount } = render(<App api={liveApi()} me={me} />);
    expect(await screen.findByText('Not searched: CT sessions')).toBeInTheDocument();
    unmount();
    history.pushState(null, '', '/p/P1/sessions');
    render(<App api={liveApi()} me={me} />);
    expect(await screen.findByText('Not searched: CT and PET sessions')).toBeInTheDocument();
  });

  it('opens a Find for all of its scan types from the address', async () => {
    const calls = server({ 'POST /api/find': found('t1', [E3]) });
    const filter = { scanTerms: ['t1 mprage', 'flair'], scanAll: true };
    history.pushState(null, '', '/find?f=' + encodeURIComponent(JSON.stringify(filter)));
    render(<App api={liveApi()} me={me} />);
    expect(await screen.findByText('Beta_E3')).toBeInTheDocument();
    const match = screen.getByRole('radiogroup', { name: 'Scan types to match' });
    expect(within(match).getByRole('radio', { name: 'All' })).toHaveAttribute(
      'aria-checked',
      'true',
    );
    const posts = () => calls.filter((c) => c.method === 'POST' && c.url === '/api/find');
    expect(posts()[0].body).toMatchObject({ scan: ['t1 mprage', 'flair'], scanAll: true });
    await act(async () => fireEvent.click(within(match).getByRole('radio', { name: 'Any' })));
    await waitFor(() => expect(posts()).toHaveLength(2));
    expect(posts()[1].body).not.toHaveProperty('scanAll');
    expect(location.search).not.toContain('scanAll');
  });

  it('clears previous Find rows when a role filter leaves no projects', async () => {
    const calls = server({ 'POST /api/find': found('t1', [E3]) });
    history.pushState(null, '', '/find?f=' + encodeURIComponent('{"modalities":["MR"]}'));
    render(<App api={liveApi()} me={me} />);
    expect(await screen.findByText('Beta_E3')).toBeInTheDocument();
    const filters = screen.getByRole('complementary', { name: 'Filters' });
    await act(async () => fireEvent.click(within(filters).getByRole('button', { name: 'Member' })));
    const results = screen.getByRole('region', { name: 'Results' });
    expect(within(results).getByText('0 sessions')).toBeInTheDocument();
    expect(within(results).queryByText('Beta_E3')).not.toBeInTheDocument();
    expect(
      within(results).getByRole('checkbox', { name: 'Select the sessions on this page' }),
    ).toBeDisabled();
    expect(calls.filter((c) => c.method === 'POST' && c.url === '/api/find')).toHaveLength(1);
  });

  it('selects every session a Find matches through its IDs, up to a thousand', async () => {
    const ids = Array.from({ length: 120 }, (_, i) => `E${i + 1}`);
    const calls = server({
      'POST /api/find': found('t1', [E1, E2, E3], 120),
      'GET /api/find/t1/ids': { ids },
    });
    history.pushState(null, '', '/find?f=' + encodeURIComponent('{"modalities":["MR"]}'));
    render(<App api={liveApi()} me={me} />);
    fireEvent.click(await pageBox());
    await act(async () =>
      fireEvent.click(screen.getByRole('button', { name: 'Select all 120 matching' })),
    );
    const tray = await screen.findByRole('region', { name: 'Selected sessions' });
    expect(within(tray).getByText('120 sessions')).toBeInTheDocument();
    expect(calls.some((c) => c.url === '/api/find/t1/ids?limit=1000')).toBe(true);
    expect(await within(tray).findByText(/117 no longer visible/)).toBeInTheDocument();
  });

  it("looks up a shared worklist's sessions and names the ones the user can't see", async () => {
    const item = (id: string) => ({
      id,
      state: 'todo',
      assignee: null,
      doneBy: null,
      doneAt: null,
      result: null,
    });
    const counts = { total: 2, todo: 2, done: 0, skipped: 0, mine: 0 };
    const calls = server({
      'GET /api/me': { ...me },
      'GET /api/worklists': {
        worklists: [
          {
            id: 'W1',
            name: 'Shared review',
            kind: 'qc',
            command: null,
            role: 'owner',
            createdBy: 'u',
            createdByName: 'U',
            created: '2026-12-01',
            launchedAt: null,
            people: 1,
            counts,
          },
        ],
      },
      'GET /api/worklists/W1': {
        id: 'W1',
        name: 'Shared review',
        kind: 'qc',
        command: null,
        ask: '',
        filter: {},
        createdBy: 'u',
        created: '2026-12-01',
        launchedAt: null,
        role: 'owner',
        members: [{ username: 'u', name: 'U', role: 'owner' }],
        hidden: 0,
        counts,
        items: [item('E1'), item('E404')],
        activity: [],
      },
    });
    const api = liveApi();
    history.pushState(null, '', '/w/W1');
    render(<App api={api} me={await api.me()} />);
    const row = (await screen.findByText('E404')).closest('tr')!;
    expect(await within(row).findByText('No longer visible to you')).toBeVisible();
    expect(screen.getByText('Alpha_E1')).toBeVisible();
    expect(
      calls.find((c) => c.method === 'POST' && c.url === '/api/sessions/lookup')?.body,
    ).toEqual({ ids: ['E1', 'E404'] });
    noFullListing(calls);
  });

  const sharePeople = [
    { username: 'dave@wustl.edu', login: 'dave_wustl.edu', name: 'Dave Diaz' },
    { username: 'erin', login: 'erin', name: 'Erin Ek' },
    { username: 'finn', login: 'finn', name: 'Finn Fox' },
  ];
  async function openShare(extra: Record<string, Route>) {
    const counts = { total: 2, todo: 2, done: 0, skipped: 0, mine: 0 };
    const item = (id: string) => ({
      id,
      project: 'P1',
      state: 'todo',
      assignee: null,
      doneBy: null,
      doneAt: null,
      result: null,
    });
    const members = [{ username: 'u', name: 'U', role: 'owner' }];
    const calls = server({
      'GET /api/me': { ...me },
      'GET /api/worklists': {
        worklists: [
          {
            id: 'W1',
            name: 'Shared review',
            kind: 'qc',
            role: 'owner',
            createdBy: 'u',
            createdByName: 'U',
            created: '2026-12-01',
            people: 1,
            counts,
          },
        ],
      },
      'GET /api/worklists/W1': () => ({
        id: 'W1',
        name: 'Shared review',
        kind: 'qc',
        ask: '',
        filter: {},
        createdBy: 'u',
        created: '2026-12-01',
        role: 'owner',
        members,
        hidden: 0,
        counts,
        items: [item('E1'), item('E2')],
        activity: [],
      }),
      'GET /api/people': { people: sharePeople },
      ...Object.fromEntries(
        sharePeople.map((p) => [
          `PUT /api/worklists/W1/members/${encodeURIComponent(p.username)}`,
          () => {
            members.push({ username: p.username, name: p.name, role: 'reader' });
            return { ok: true };
          },
        ]),
      ),
      ...extra,
    });
    const api = liveApi();
    history.pushState(null, '', '/w/W1');
    render(<App api={api} me={await api.me()} />);
    await screen.findByText('2 sessions, created', { exact: false });
    const share = screen.getAllByRole('button').find((b) => b.textContent?.endsWith('Share'));
    await act(async () => fireEvent.click(share!));
    return calls;
  }
  async function shareWith(name: string) {
    await act(async () => {
      fireEvent.change(screen.getByPlaceholderText('Add people by name or username'), {
        target: { value: name.slice(0, 3).toLowerCase() },
      });
      await new Promise((ok) => setTimeout(ok, 300));
    });
    await act(async () => fireEvent.click(await screen.findByText(name, {}, { timeout: 3000 })));
  }
  const inP1 = {
    account: true,
    role: 'member',
    projects: [{ id: 'P1', name: 'Project One', canAdd: true, owners: ['U'] }],
    unchecked: 0,
  };

  it('warns whom a worklist is shared with may not open its projects, and adds them', async () => {
    const calls = await openShare({
      'GET /api/worklists/W1/access/dave%40wustl.edu': {
        ...inP1,
        projects: [
          ...inP1.projects,
          { id: 'P2', name: 'Project Two', canAdd: false, owners: ['Olga Ortiz'] },
        ],
        unchecked: 1,
      },
      'PUT /api/projects/P1/members/dave%40wustl.edu': { role: 'member' },
    });
    await shareWith('Dave Diaz');
    expect(
      await screen.findByText('Dave Diaz may not be able to open sessions in 2 projects'),
    ).toBeVisible();
    expect(screen.getByText('1 more project not checked')).toBeVisible();
    const list = screen.getByRole('list', { name: 'Projects Dave Diaz may not be able to open' });
    expect(within(list).getByText('Owners: Olga Ortiz')).toBeVisible();
    await act(async () =>
      fireEvent.click(within(list).getByRole('button', { name: 'Add as member' })),
    );
    expect(await within(list).findByText('Added as member')).toBeVisible();
    expect(calls.filter((c) => c.method === 'PUT').map((c) => [c.url, c.body])).toEqual([
      ['/api/worklists/W1/members/dave%40wustl.edu', { role: 'reader' }],
      ['/api/projects/P1/members/dave%40wustl.edu', { role: 'member', add: true }],
    ]);
  });

  it("keeps each share's warning and adds apart, and shows an access check that failed", async () => {
    let checked: (r: Response) => void = () => {};
    let added: (r: Response) => void = () => {};
    await openShare({
      'GET /api/worklists/W1/access/dave%40wustl.edu': () =>
        new Promise<Response>((ok) => {
          checked = ok;
        }),
      'GET /api/worklists/W1/access/erin': inP1,
      'GET /api/worklists/W1/access/finn': () =>
        new Response(JSON.stringify({ detail: 'XNAT did not answer.' }), { status: 502 }),
      'PUT /api/projects/P1/members/dave%40wustl.edu': () =>
        new Promise<Response>((ok) => {
          added = ok;
        }),
    });
    await shareWith('Dave Diaz');
    await shareWith('Erin Ek');
    expect(
      await screen.findByText('Erin Ek may not be able to open sessions in 1 project'),
    ).toBeVisible();
    await act(async () => checked(new Response(JSON.stringify(inP1))));
    const daves = await screen.findByRole('list', {
      name: 'Projects Dave Diaz may not be able to open',
    });
    const erins = screen.getByRole('list', { name: 'Projects Erin Ek may not be able to open' });
    await act(async () =>
      fireEvent.click(within(daves).getByRole('button', { name: 'Add as member' })),
    );
    await act(async () => added(new Response(JSON.stringify({ role: 'member' }))));
    expect(await within(daves).findByText('Added as member')).toBeVisible();
    expect(within(erins).getByRole('button', { name: 'Add as member' })).toBeEnabled();
    await shareWith('Finn Fox');
    expect(await screen.findByText('Access for Finn Fox not checked')).toBeVisible();
    expect(screen.getByText('XNAT did not answer.')).toBeVisible();
  });

  it('asks XNAT for subjects and sessions from the palette, after a pause in typing', async () => {
    const calls = server({
      'GET /api/quick': {
        projects: [],
        subjects: [{ id: 'S1', label: 'Alpha', project: 'P1' }],
        sessions: [E1],
      },
    });
    render(<App api={liveApi()} me={me} />);
    await screen.findByText('Project One');
    fireEvent.keyDown(window, { key: 'k', metaKey: true });
    const box = await screen.findByRole('combobox');
    fireEvent.change(box, { target: { value: 'A' } });
    fireEvent.change(box, { target: { value: 'Al' } });
    fireEvent.change(box, { target: { value: 'Alp' } });
    const subject = await screen.findByRole('option', { name: /^Alpha\s*Project One/ });
    expect(screen.getByRole('option', { name: /^Alpha_E1/ })).toBeVisible();
    expect(calls.filter((c) => c.url.startsWith('/api/quick')).map((c) => c.url)).toEqual([
      '/api/quick?q=Alp',
    ]);
    await act(async () => fireEvent.click(subject));
    expect(await screen.findByRole('heading', { name: 'Alpha' })).toBeVisible();
  });

  it("shows the projects when XNAT can't count their sessions", async () => {
    server({
      'GET /api/projects/counts': () =>
        new Response(JSON.stringify({ detail: 'XNAT did not answer.' }), { status: 502 }),
    });
    render(<App api={liveApi()} me={me} />);
    const row = (await screen.findByText('Project One')).closest('tr')!;
    await waitFor(() => expect(within(row).getByText('—')).toBeInTheDocument());
  });
});

describe('each view reads its own data', () => {
  const toProject = async (name = 'Pulmonary Nodule Cohort') => {
    const row = await screen.findByText(name, { selector: 'a' }, { timeout: 3000 });
    await act(async () => fireEvent.click(row));
  };

  it("fills in each project's sessions by type once XNAT has counted them", async () => {
    await open();
    await screen.findByText('Pulmonary Nodule Cohort', { selector: 'a' }, { timeout: 3000 });
    expect(
      await screen.findByRole(
        'img',
        { name: '150 sessions: MR 0, CT 150, PET 0, Other 0' },
        { timeout: 3000 },
      ),
    ).toBeInTheDocument();
    expect(screen.getByRole('img', { name: /^26 sessions: / })).toBeInTheDocument();
    fireEvent.click(
      within(screen.getByRole('columnheader', { name: /Sessions by type/ })).getByRole('button'),
    );
    const first = screen.getAllByRole('row')[1];
    expect(within(first).getByText('Lung Screening LDCT')).toBeInTheDocument();
  });

  it("says how many sessions it is reading when a project's first page is slow", async () => {
    const api = sampleApi();
    const page = api.projectSessions;
    api.projectSessions = (pid, q) =>
      new Promise((r) => setTimeout(r, 1500)).then(() => page(pid, q));
    render(<App api={api} me={await api.me()} />);
    await toProject();
    expect(
      await screen.findByText('Reading 150 sessions from XNAT…', {}, { timeout: 2000 }),
    ).toBeVisible();
    const years = await screen.findByRole(
      'group',
      { name: 'Sessions per exam year' },
      { timeout: 3000 },
    );
    expect(within(years).getByRole('img', { name: '2025: 53 sessions' })).toBeInTheDocument();
    expect(
      within(screen.getByRole('list', { name: 'Sessions by modality' })).getByRole('listitem'),
    ).toHaveTextContent('CT150100%');
    expect(screen.getByRole('region', { name: 'Latest exams' })).toBeVisible();
  });

  it('pages, filters and sorts the Sessions tab', async () => {
    await open();
    await toProject();
    await act(async () => fireEvent.click(screen.getByRole('tab', { name: 'Sessions' })));
    expect(await screen.findByText('1–50 of 150 sessions', {}, { timeout: 3000 })).toBeVisible();
    await act(async () => fireEvent.click(screen.getByRole('button', { name: 'Page 2' })));
    expect(await screen.findByText('51–100 of 150 sessions', {}, { timeout: 3000 })).toBeVisible();

    fireEvent.change(screen.getByLabelText('Filter sessions'), { target: { value: 'PN-0022' } });
    expect(await screen.findByText('4 sessions', {}, { timeout: 3000 })).toBeVisible();
    await act(async () =>
      fireEvent.click(
        within(screen.getByRole('columnheader', { name: /^Session/ })).getByRole('button'),
      ),
    );
    const labels = () =>
      screen
        .getAllByRole('row')
        .slice(1)
        .map((r) => r.querySelector('td:nth-child(2)')!.textContent);
    await waitFor(() => expect(labels()).toEqual([...labels()].sort()));
    expect(labels()).toHaveLength(4);
    expect(
      within(screen.getByRole('group', { name: 'Modality' })).getByRole('button', { name: /^CT/ }),
    ).toHaveTextContent('CT4');
  });

  it('selects every session the Sessions tab matches', async () => {
    await open();
    await toProject();
    await act(async () => fireEvent.click(screen.getByRole('tab', { name: 'Sessions' })));
    fireEvent.click(await pageBox());
    await act(async () =>
      fireEvent.click(screen.getByRole('button', { name: 'Select all 150 matching' })),
    );
    const tray = await screen.findByRole('region', { name: 'Selected sessions' });
    await waitFor(() => expect(within(tray).getByText('150 sessions')).toBeInTheDocument(), {
      timeout: 3000,
    });
  });

  it("searches a project's subjects and shows a subject's sessions over time", async () => {
    await open();
    await toProject();
    fireEvent.change(await screen.findByLabelText('Filter subjects'), {
      target: { value: 'PN-002' },
    });
    const subjects = screen.getByRole('listbox', { name: 'Subjects' });
    await waitFor(() => expect(within(subjects).getAllByRole('option')).toHaveLength(10), {
      timeout: 3000,
    });
    await act(async () => fireEvent.click(within(subjects).getByText('PN-0022')));
    expect(
      await screen.findByText('4 sessions over 22 months', { exact: false }, { timeout: 3000 }),
    ).toBeInTheDocument();
    const dots = await screen.findAllByRole('button', { name: /, CT, CT CHEST WO CONTRAST$/ });
    expect(dots).toHaveLength(4);
    expect(screen.queryByRole('list', { name: 'Sessions over time' })).not.toBeInTheDocument();
    await act(async () => fireEvent.click(dots[0]));
    expect(await screen.findByRole('list', { name: 'Scans' }, { timeout: 3000 })).toBeVisible();
  });

  it("switches subjects from the breadcrumb by searching the project's subjects", async () => {
    await open();
    await toProject();
    const subjects = await screen.findByRole('listbox', { name: 'Subjects' });
    const target2 = await within(subjects).findByText('PN-0022', {}, { timeout: 3000 });
    await act(async () => fireEvent.click(target2));
    const crumbs = screen.getByRole('navigation', { name: 'Breadcrumb' });
    const crumb = await within(crumbs).findByRole('button', { name: /PN-0022/ }, { timeout: 3000 });
    await act(async () => fireEvent.click(crumb));
    fireEvent.change(await screen.findByRole('textbox', { name: 'Search' }), {
      target: { value: 'PN-0031' },
    });
    const item = await screen.findByRole('menuitem', { name: /^PN-0031/ }, { timeout: 3000 });
    await act(async () => fireEvent.click(item));
    expect(
      await screen.findByRole('heading', { name: 'PN-0031' }, { timeout: 3000 }),
    ).toBeVisible();
  });

  it('finds subjects and sessions from the palette', async () => {
    await open();
    await screen.findByText('Pulmonary Nodule Cohort', { selector: 'a' }, { timeout: 3000 });
    fireEvent.keyDown(window, { key: 'k', metaKey: true });
    fireEvent.change(await screen.findByRole('combobox'), { target: { value: 'PN-0022' } });
    expect(
      await screen.findByRole('option', { name: /^PN-0022\s*Pulmonary/ }, { timeout: 3000 }),
    ).toBeVisible();
    expect(screen.getAllByRole('option', { name: /^PN-0022_CT_/ })).toHaveLength(4);
  });
});

describe('Find', () => {
  const toFind = async () => {
    await open();
    const find = await screen.findByRole('button', { name: 'Find sessions' }, { timeout: 3000 });
    await act(async () => fireEvent.click(find));
  };

  it('starts from nothing and shows results only once a filter is set', async () => {
    const api = sampleApi();
    const searched = vi.spyOn(api, 'find');
    render(<App api={api} me={await api.me()} />);
    const target3 = await screen.findByRole('button', { name: 'Find sessions' }, { timeout: 3000 });
    await act(async () => fireEvent.click(target3));
    expect(screen.getByRole('heading', { name: 'Find sessions' })).toBeVisible();
    expect(screen.queryByRole('table')).toBeNull();
    expect(searched).not.toHaveBeenCalled();

    const modality = screen.getByRole('region', { name: 'Modality' });
    await act(async () => fireEvent.click(within(modality).getByRole('button', { name: /^MR/ })));
    expect(await screen.findByRole('button', { name: 'Remove MR' })).toBeVisible();
    expect(await screen.findByText('1–50 of 96 sessions', {}, { timeout: 3000 })).toBeVisible();
    expect(searched).toHaveBeenCalledTimes(1);
    expect(searched.mock.calls[0][0]).toMatchObject({ modalities: ['MR'] });

    await act(async () => fireEvent.click(screen.getByRole('button', { name: 'Clear all' })));
    expect(screen.queryByRole('table')).toBeNull();
    expect(screen.getByRole('region', { name: 'Recent searches' })).toHaveTextContent('MR');
  });

  it('keeps offering the other modalities once one is picked, and adds their sessions', async () => {
    await toFind();
    const projects = screen.getByRole('region', { name: 'Projects' });
    await act(async () =>
      fireEvent.click(within(projects).getByRole('button', { name: /^LI-RADS Progression/ })),
    );
    await screen.findByText(/of 114 sessions$/, {}, { timeout: 3000 });
    const meters = () => screen.getByRole('group', { name: 'Modality' });
    await act(async () => fireEvent.click(within(meters()).getByRole('button', { name: /^CT/ })));
    await waitFor(
      () => expect(screen.getByText(/^1–\d+ of \d+ sessions$/)).not.toHaveTextContent(/of 114 /),
      { timeout: 3000 },
    );
    const mr = await within(meters()).findByRole('button', { name: /^MR/ }, { timeout: 3000 });
    expect(mr).toHaveAttribute('aria-pressed', 'false');
    await act(async () => fireEvent.click(mr));
    expect(await screen.findByText(/of 114 sessions$/, {}, { timeout: 3000 })).toBeVisible();
  });

  it('pages the results and selects every session they hold', async () => {
    await toFind();
    const modality = screen.getByRole('region', { name: 'Modality' });
    await act(async () => fireEvent.click(within(modality).getByRole('button', { name: /^CT/ })));
    await screen.findByText('1–50 of 299 sessions', {}, { timeout: 3000 });
    await act(async () => fireEvent.click(screen.getByRole('button', { name: 'Page 2' })));
    expect(await screen.findByText('51–100 of 299 sessions', {}, { timeout: 3000 })).toBeVisible();
    fireEvent.click(await pageBox());
    await act(async () =>
      fireEvent.click(screen.getByRole('button', { name: 'Select all 299 matching' })),
    );
    expect(await screen.findByText('All 299 matching sessions are selected.')).toBeVisible();
    const tray = screen.getByRole('region', { name: 'Selected sessions' });
    await waitFor(() => expect(within(tray).getByText('299 sessions')).toBeInTheDocument());
    expect(await within(tray).findByText(/across 4 projects/, {}, { timeout: 3000 })).toBeVisible();
  });

  it('runs a search again when XNAT says it has expired', async () => {
    const api = sampleApi();
    const searched = vi.spyOn(api, 'find');
    const page = api.findPage;
    let expired = false;
    api.findPage = (token, at, sort, dir) => {
      if (!expired) {
        expired = true;
        return Promise.reject(new ApiError(410, 'This search has expired.'));
      }
      return page(token, at, sort, dir);
    };
    render(<App api={api} me={await api.me()} />);
    const target4 = await screen.findByRole('button', { name: 'Find sessions' }, { timeout: 3000 });
    await act(async () => fireEvent.click(target4));
    await act(async () =>
      fireEvent.click(
        within(screen.getByRole('region', { name: 'Modality' })).getByRole('button', {
          name: /^CT/,
        }),
      ),
    );
    await screen.findByText('1–50 of 299 sessions', {}, { timeout: 3000 });
    await act(async () => fireEvent.click(screen.getByRole('button', { name: 'Page 2' })));
    expect(await screen.findByText('51–100 of 299 sessions', {}, { timeout: 3000 })).toBeVisible();
    expect(searched).toHaveBeenCalledTimes(2);
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('offers any or all once two scan types are picked, and keeps the choice in the search', async () => {
    const api = sampleApi();
    const count = async (scan: string[], scanAll?: boolean) =>
      (await api.find({ scan, scanAll })).total;
    const [chest, thin] = [await count(['axial chest']), await count(['5mm'])];
    const either = await count(['axial chest', '5mm']);
    const both = await count(['axial chest', '5mm'], true);
    expect(both).toBeGreaterThan(0);
    expect(both).toBeLessThan(either);
    expect(both).toBeLessThanOrEqual(Math.min(chest, thin));
    expect(either).toBeGreaterThanOrEqual(Math.max(chest, thin));
    const searched = vi.spyOn(api, 'find');
    render(<App api={api} me={await api.me()} />);
    const go = await screen.findByRole('button', { name: 'Find sessions' }, { timeout: 3000 });
    await act(async () => fireEvent.click(go));
    const addScan = async (words: string) => {
      const box = screen.getAllByLabelText('Words a scan type should contain')[0];
      fireEvent.change(box, { target: { value: words } });
      await act(async () => fireEvent.submit(box.closest('form')!));
    };
    const shows = (n: number) =>
      within(screen.getByRole('region', { name: 'Results' })).findAllByText(
        fmt.plural(n, 'session'),
        {},
        { timeout: 3000 },
      );
    const match = () => screen.queryByRole('radiogroup', { name: 'Scan types to match' });
    await addScan('Axial Chest');
    expect(match()).toBeNull();
    await shows(chest);
    await addScan('5MM');
    expect(within(match()!).getByRole('radio', { name: 'Any' })).toHaveAttribute(
      'aria-checked',
      'true',
    );
    expect(searched.mock.lastCall![0]).toMatchObject({ scan: ['axial chest', '5mm'] });
    expect(searched.mock.lastCall![0]).not.toHaveProperty('scanAll');
    await shows(either);

    await act(async () => fireEvent.click(within(match()!).getByRole('radio', { name: 'All' })));
    expect(searched.mock.lastCall![0]).toMatchObject({
      scan: ['axial chest', '5mm'],
      scanAll: true,
    });
    await shows(both);
    const inUse = screen.getByLabelText('Filters in use');
    expect(within(inUse).getByRole('button', { name: 'Remove All scan types' })).toBeVisible();

    await act(async () =>
      fireEvent.click(screen.getByRole('button', { name: 'Remove scan type 5mm' })),
    );
    expect(match()).toBeNull();
    await shows(chest);
    await addScan('lung');
    expect(within(match()!).getByRole('radio', { name: 'Any' })).toHaveAttribute(
      'aria-checked',
      'true',
    );
    expect(searched.mock.lastCall![0]).toMatchObject({ scan: ['axial chest', 'lung'] });
    expect(searched.mock.lastCall![0]).not.toHaveProperty('scanAll');
  });

  it('turns a request into filters, then results', async () => {
    await toFind();
    fireEvent.change(screen.getByLabelText('Describe the sessions you need'), {
      target: { value: 'MRI from 2025' },
    });
    await act(async () => fireEvent.click(screen.getByRole('button', { name: 'Find' })));
    const inUse = await screen.findByLabelText('Filters in use', {}, { timeout: 3000 });
    expect(within(inUse).getByRole('button', { name: 'Remove MR' })).toBeVisible();
    expect(within(inUse).getByRole('button', { name: 'Remove Exam year 2025' })).toBeVisible();
    expect(await screen.findByRole('table', {}, { timeout: 3000 })).toBeVisible();
  });
});

describe('sessions held elsewhere', () => {
  const GONE = 'XNAT_E99999';

  it('say plainly in a worklist which are no longer visible', async () => {
    const api = sampleApi();
    const [s] = await someSessions(api, 1);
    await api.createList({
      kind: 'qc',
      name: 'Mixed',
      items: [{ session: s.id }, { session: GONE }],
    });
    render(<App api={api} me={await api.me()} />);
    const target5 = await screen.findByText('Mixed', {}, { timeout: 3000 });
    await act(async () => fireEvent.click(target5));
    expect(
      await screen.findByText(
        /1 session in this worklist is no longer visible to you/,
        {},
        { timeout: 3000 },
      ),
    ).toBeVisible();
    const row = screen.getByText(GONE).closest('tr')!;
    expect(within(row).getByText('No longer visible to you')).toBeVisible();
    expect(screen.getByText(s.label)).toBeVisible();
  });

  it('say so in a download, which leaves them out', async () => {
    const api = sampleApi();
    const [s] = await someSessions(api, 1);
    const scans = await api.scans(s.id);
    await api.createDownload({
      sessions: [s.id, GONE],
      scanTypes: [...new Set(scans.map((x) => x.type || x.desc))],
      formats: ['DICOM'],
      layout: 'session',
      simplified: true,
      mode: 'folder',
    });
    render(<App api={api} me={{ ...(await api.me()), showDownloads: true }} />);
    await act(async () => fireEvent.click(screen.getByRole('button', { name: /^Downloads/ })));
    const target6 = await screen.findByRole('button', { name: 'Start' }, { timeout: 3000 });
    await act(async () => fireEvent.click(target6));
    expect(
      await screen.findByText(
        /1 session in this download is no longer visible to you/,
        {},
        { timeout: 3000 },
      ),
    ).toBeVisible();
  });

  it('say so for recent sessions and the selection, and let the selection drop them', async () => {
    const api = sampleApi();
    const [s] = await someSessions(api, 1);
    localStorage.setItem(
      'scout-data-explorer-recent',
      JSON.stringify([
        { id: s.id, at: '2026-12-01' },
        { id: GONE, at: '2026-12-01' },
      ]),
    );
    await api.createDownload({
      sessions: [s.id, GONE],
      scanTypes: ['T1'],
      formats: ['DICOM'],
      layout: 'session',
      simplified: true,
      mode: 'folder',
    });
    render(<App api={api} me={{ ...(await api.me()), showDownloads: true }} />);
    expect(
      await screen.findByText(
        /1 session you opened recently is no longer visible to you/,
        {},
        { timeout: 3000 },
      ),
    ).toBeVisible();
    expect(screen.getByRole('button', { name: new RegExp(s.label) })).toBeVisible();

    await act(async () => fireEvent.click(screen.getByRole('button', { name: /^Downloads/ })));
    const target7 = await screen.findByRole('button', { name: 'Select' }, { timeout: 3000 });
    await act(async () => fireEvent.click(target7));
    const tray = screen.getByRole('region', { name: 'Selected sessions' });
    expect(
      await within(tray).findByText(/1 no longer visible/, {}, { timeout: 3000 }),
    ).toBeVisible();
    await act(async () => fireEvent.click(within(tray).getByRole('button', { name: 'Remove' })));
    expect(within(tray).getByText('1 session')).toBeVisible();
  });

  it('say so when the address names a session that is gone', async () => {
    const api = { ...sampleApi(), routed: true };
    history.pushState(null, '', `/p/PULM_NODULE/e/${GONE}`);
    try {
      render(<App api={api} me={await api.me()} />);
      expect(
        await screen.findByText(/is no longer visible to you/, {}, { timeout: 3000 }),
      ).toBeVisible();
    } finally {
      history.replaceState(null, '', '/');
    }
  });
});

it("moves through a session's scans with the arrow keys and opens one with Enter", async () => {
  const api = sampleApi();
  render(<App api={api} me={await api.me()} />);
  const project = await screen.findByText('Pulmonary Nodule Cohort', {}, { timeout: 3000 });
  await act(async () => fireEvent.click(project));
  const subjects = await screen.findByRole('listbox', { name: 'Subjects' }, { timeout: 3000 });
  const subject = await within(subjects).findByText('PN-0022', {}, { timeout: 3000 });
  await act(async () => fireEvent.click(subject));
  const sessions = await screen.findByRole('listbox', { name: 'Sessions' }, { timeout: 3000 });
  const first = (await within(sessions).findAllByRole('option', {}, { timeout: 3000 }))[0];
  await act(async () => fireEvent.click(first));
  const list = await screen.findByRole('list', { name: 'Scans' }, { timeout: 3000 });
  const rows = await within(list).findAllByRole('button', { name: /^Show scan/ });
  rows[0].focus();
  await act(async () => fireEvent.keyDown(rows[0], { key: 'ArrowDown' }));
  expect(rows[1]).toHaveFocus();
  expect(rows[1]).toHaveAttribute('aria-pressed', 'true');
  await act(async () => fireEvent.keyDown(rows[1], { key: 'Enter' }));
  expect(
    await screen.findByRole('list', { name: 'Scans in this session' }, { timeout: 3000 }),
  ).toBeInTheDocument();
  expect(
    screen.getByRole('heading', { level: 3, name: 'DICOM header' }).closest('aside'),
  ).not.toBeNull();
});
