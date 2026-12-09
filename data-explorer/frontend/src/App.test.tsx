import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import App from './App';
import { INDEX_TTL, liveApi } from './live';
import { sampleApi } from './sample';
import type { Api, Me } from './types';

beforeEach(() => {
  localStorage.clear();
  window.matchMedia ??= (() => ({ matches: false })) as unknown as typeof window.matchMedia;
});

async function open() {
  const api = sampleApi();
  const me = await api.me();
  render(<App api={api} me={me} />);
  return api;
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
    expect(screen.getByRole('region', { name: 'Recently added' })).toBeInTheDocument();
    expect(screen.queryByRole('listbox', { name: 'Sessions' })).not.toBeInTheDocument();

    const subjects = screen.getByRole('listbox', { name: 'Subjects' });
    await within(subjects).findByText('PN-0026', {}, { timeout: 3000 });
    fireEvent.click(screen.getByRole('button', { name: /^One session/ }));
    expect(within(subjects).getAllByRole('option')).toHaveLength(15);
    fireEvent.click(
      within(screen.getByRole('group', { name: 'Show subjects' })).getByRole('button', {
        name: /^All/,
      }),
    );

    await act(async () => fireEvent.click(within(subjects).getByText('PN-0026')));
    expect(await screen.findByText('Sessions over time')).toBeInTheDocument();
    expect(
      within(screen.getByRole('list', { name: 'Sessions over time' })).getAllByText('CT').length,
    ).toBeGreaterThan(0);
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
    const subject = await within(subjects).findByText('PN-0026', {}, { timeout: 3000 });
    await act(async () => fireEvent.click(subject));
    const sessions = await screen.findByRole('listbox', { name: 'Sessions' }, { timeout: 3000 });
    fireEvent.click(within(sessions).getAllByRole('checkbox')[0]);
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

  it('marks finished worklists complete and puts them after the others', async () => {
    localStorage.setItem('scout-data-explorer-sample-seeded', '1');
    const api = sampleApi();
    const me = await api.me();
    const { sessions } = await api.index();
    const items = sessions.slice(0, 2).map((s) => ({ session: s.id }));
    await api.createList({ name: 'Open review', items });
    await api.createList({
      name: 'Finished review',
      items: [
        { ...items[0], state: 'done' },
        { ...items[1], state: 'skipped' },
      ],
    });
    await api.createList({
      name: 'Finished runs',
      kind: 'process',
      items: items.map((i) => ({ ...i, state: 'done' })),
    });
    render(<App api={api} me={me} />);
    const section = (await screen.findByText('Finished review', {}, { timeout: 3000 })).closest(
      'section',
    )!;
    const cards = within(section).getAllByRole('button');
    expect(cards.map((c) => c.querySelector('.card-title')!.textContent)).toEqual([
      'Finished runs',
      'Open review',
      'Finished review',
    ]);
    expect(within(cards[2]).getByText('Complete')).toBeInTheDocument();
    expect(within(cards[0]).queryByText('Complete')).not.toBeInTheDocument();
    expect(within(cards[1]).queryByText('Complete')).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Worklists' }));
    const done = await screen.findByRole('menuitem', { name: /^Finished review/ });
    expect(within(done).getByText('Complete')).toBeInTheDocument();
    const open = screen.getByRole('menuitem', { name: /^Open review/ });
    expect(within(open).queryByText('Complete')).not.toBeInTheDocument();
  });

  it.each([
    ['from Find', { ask: 'CT exams', filter: { modalities: ['CT'] } }, true],
    ['from a selection', {}, false],
  ])('offers to find matching sessions only on a worklist made %s', async (_, from, shown) => {
    const api = sampleApi();
    const me = await api.me();
    const { sessions } = await api.index();
    await api.createList({
      name: 'Solo review',
      items: sessions.slice(0, 2).map((s) => ({ session: s.id })),
      ...from,
    });
    render(<App api={api} me={me} />);
    const card = await screen.findByText('Solo review', {}, { timeout: 3000 });
    await act(async () => fireEvent.click(card));
    await screen.findByRole('heading', { name: 'Solo review' });
    expect(screen.queryByRole('button', { name: 'Find matching sessions' }) !== null).toBe(shown);
  });

  it.each([
    ['Complete', false],
    ['Killed', false],
    ['Running', true],
  ])('offers to check a run in XNAT only until it ends (%s)', async (status, shown) => {
    const api = sampleApi();
    const me = await api.me();
    const { sessions } = await api.index();
    const s = sessions[0];
    await api.createList({
      name: 'Debug runs',
      kind: 'process',
      command: { wrapperId: 7, label: 'Debug', root: 'session' },
      items: [{ session: s.id }],
    });
    api.runs = async () => [{ id: 1, session: s.id, wrapperId: 7, at: Date.now(), status }];
    await openInWorklist(api, me, 'Debug runs', s.label);
    const card = await screen.findByRole('region', { name: 'Processing' }, { timeout: 3000 });
    await within(card).findByText(/^(Finished|The run ended|Running in XNAT)/);
    expect(within(card).queryByRole('button', { name: 'Check now' }) !== null).toBe(shown);
  });

  it('links a session in a worklist to its project', async () => {
    const api = sampleApi();
    const me = await api.me();
    const { projects, sessions } = await api.index();
    const s = sessions[0];
    const name = projects.find((p) => p.id === s.project)!.name;
    await api.createList({ name: 'Solo review', items: [{ session: s.id }] });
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
    const { sessions } = await api.index();
    await api.createList({
      name: 'Solo review',
      items: sessions.slice(0, 2).map((s) => ({ session: s.id })),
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
    const subject = await within(subjects).findByText('PN-0026', {}, { timeout: 3000 });
    await act(async () => fireEvent.click(subject));
    const sessions = await screen.findByRole('listbox', { name: 'Sessions' }, { timeout: 3000 });
    fireEvent.click(within(sessions).getAllByRole('checkbox')[0]);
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
    fireEvent.click(screen.getByRole('checkbox', { name: 'Select the sessions shown' }));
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
    const { sessions } = await api.index();
    await api.createList({
      name: 'Solo review',
      items: sessions.slice(0, 2).map((s) => ({ session: s.id })),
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
    const { sessions } = await api.index();
    const ids = sessions.slice(0, 2).map((s) => s.id);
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
      const { sessions } = await api.index();
      const ids = sessions.slice(0, 2).map((s) => s.id);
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
      const api = { ...sampleApi(), mode: 'live' as const };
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
      const { sessions } = await api.index();
      const ids = sessions.slice(0, 2).map((s) => s.id);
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
        const api = { ...sampleApi(), mode: 'live' as const };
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
      const api = { ...sampleApi(), mode: 'live' as const };
      const { sessions } = await api.index();
      await api.createDownload({
        sessions: [sessions[0].id],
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
      const api = { ...sampleApi(), mode: 'live' as const };
      const me = { ...(await api.me()), showDownloads: true };
      const { sessions } = await api.index();
      const ids = sessions.slice(0, 2).map((s) => s.id);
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
      expect(await folder(first)).toBe(base);
      expect(await folder(again)).toBe(`${base}-2`);
      await make();
      expect(await folder(again)).toBe(`${base}-2`);
    });
  });
});

describe('the live site', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.useRealTimers();
    history.replaceState(null, '', '/');
  });

  it('shows a session added in XNAT after the page opened, once the index is a minute old', async () => {
    vi.useFakeTimers({ toFake: ['Date'] });
    const rows = [['E1', 'S1_MR', 'P1', 'S1', 'Alpha', '2020-01-01']];
    const subjects = [{ ID: 'S1', label: 'Alpha' }];
    const routes: Record<string, unknown> = {
      '/api/projects': { projects: [{ id: 'P1', name: 'Project One', role: 'owner' }] },
      '/api/sessions': {
        fields: ['id', 'label', 'project', 'subjectId', 'subjectLabel', 'date'],
        rows,
      },
      '/api/xnat/data/projects/P1/subjects': { ResultSet: { Result: subjects } },
    };
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string) => {
        const body = routes[url.split('?')[0]];
        return new Response(JSON.stringify(body ?? { detail: 'Not found' }), {
          status: body ? 200 : 404,
        });
      }),
    );
    const me = {
      username: 'u',
      name: 'U',
      xnatUrl: '',
      launchpadUrl: '',
      canLaunch: false,
      showDownloads: false,
    };
    render(<App api={liveApi()} me={me} />);
    const project = await screen.findByText('Project One');
    await waitFor(() => expect(screen.queryByText(/counting sessions/)).toBeNull());

    rows.push(['E2', 'S2_MR', 'P1', 'S2', 'Beta', '2026-12-09']);
    subjects.push({ ID: 'S2', label: 'Beta' });
    vi.setSystemTime(Date.now() + INDEX_TTL);
    await act(async () => fireEvent.click(project));
    const list = screen.getByRole('listbox', { name: 'Subjects' });
    await act(async () => fireEvent.click(await within(list).findByText('Beta')));
    expect(await screen.findByText('Sessions over time')).toBeInTheDocument();
  });

  it("says why the sessions can't be counted, beside the projects", async () => {
    const detail =
      "XNAT's list of your sessions is larger than the 24 MiB Data Explorer reads at once, so it can't be shown. An administrator can raise the limit (maxJsonBytes).";
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string) =>
        url.startsWith('/api/sessions')
          ? new Response(JSON.stringify({ detail }), { status: 502 })
          : new Response(
              JSON.stringify({ projects: [{ id: 'P1', name: 'Project One', role: 'owner' }] }),
            ),
      ),
    );
    const me = {
      username: 'u',
      name: 'U',
      xnatUrl: '',
      launchpadUrl: '',
      canLaunch: false,
      showDownloads: false,
    };
    render(<App api={liveApi()} me={me} />);
    expect(await screen.findByRole('alert')).toHaveTextContent(detail);
    expect(screen.getByText('Project One')).toBeInTheDocument();
  });

  it('orders labels as people read them in Find, the sessions table and the subjects', async () => {
    const routes: Record<string, unknown> = {
      '/api/projects': { projects: [{ id: 'P1', name: 'Project One', role: 'owner' }] },
      '/api/sessions': {
        fields: ['id', 'label', 'project', 'subjectId', 'subjectLabel', 'date'],
        rows: [
          ['E1', 'S10', 'P1', 'X1', 'Sub10', '2020-01-03'],
          ['E2', 'S2', 'P1', 'X2', 'Sub2', ''],
          ['E3', 's3', 'P1', 'X3', 'sub3', '2020-01-01'],
          ['E4', 'S3', 'P1', 'X4', 'Sub3', '2020-01-02'],
        ],
      },
      '/api/xnat/data/projects/P1/subjects': { ResultSet: { Result: [] } },
    };
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string) => {
        const body = routes[url.split('?')[0]];
        return new Response(JSON.stringify(body ?? { detail: 'Not found' }), {
          status: body ? 200 : 404,
        });
      }),
    );
    const me = {
      username: 'u',
      name: 'U',
      xnatUrl: '',
      launchpadUrl: '',
      canLaunch: false,
      showDownloads: false,
    };
    const labels = () =>
      screen
        .getAllByRole('row')
        .slice(1)
        .map((r) => r.querySelector('td:nth-child(2)')!.textContent);
    const sortBy = (name: RegExp) =>
      act(async () =>
        fireEvent.click(within(screen.getByRole('columnheader', { name })).getByRole('button')),
      );
    render(<App api={liveApi()} me={me} />);
    await screen.findByText('Project One');
    await waitFor(() => expect(screen.queryByText(/counting sessions/)).toBeNull());

    await act(async () => fireEvent.click(screen.getByRole('button', { name: 'Find sessions' })));
    await screen.findByLabelText('Filter results');
    expect(labels()).toEqual(['S10Sub10', 'S3Sub3', 's3sub3', 'S2Sub2']);
    await sortBy(/^Session\b/);
    expect(labels()).toEqual(['S2Sub2', 's3sub3', 'S3Sub3', 'S10Sub10']);
    await sortBy(/^Session\b/);
    expect(labels()).toEqual(['S10Sub10', 'S3Sub3', 's3sub3', 'S2Sub2']);
    fireEvent.change(screen.getByLabelText('Filter results'), { target: { value: '3' } });
    await waitFor(() => expect(labels()).toEqual(['S3Sub3', 's3sub3']));

    const go = (path: string) =>
      act(async () => {
        history.pushState(null, '', path);
        window.dispatchEvent(new PopStateEvent('popstate'));
      });
    await go('/p/P1/sessions');
    await screen.findByLabelText('Filter sessions');
    expect(labels()).toEqual(['S10', 'S3', 's3', 'S2']);
    await sortBy(/^Session\b/);
    expect(labels()).toEqual(['S2', 's3', 'S3', 'S10']);
    fireEvent.change(screen.getByLabelText('Filter sessions'), { target: { value: 's1' } });
    await waitFor(() => expect(labels()).toEqual(['S10']));

    await go('/p/P1');
    const subjects = await screen.findByRole('listbox', { name: 'Subjects' });
    const names = () =>
      within(subjects)
        .getAllByRole('option')
        .map((o) => o.querySelector('.row-l1')?.textContent);
    await waitFor(() => expect(names()).toEqual(['Sub10', 'Sub3', 'sub3', 'Sub2']));
    fireEvent.change(screen.getByLabelText('Sort subjects'), { target: { value: 'label' } });
    expect(names()).toEqual(['Sub2', 'sub3', 'Sub3', 'Sub10']);
  });

  it('shows a new session under a subject without leaving the project', async () => {
    vi.useFakeTimers({ toFake: ['Date'] });
    const rows = [['E1', 'S1_MR', 'P1', 'S1', 'Alpha', '2020-01-01']];
    const subjects = [{ ID: 'S1', label: 'Alpha' }];
    const routes: Record<string, unknown> = {
      '/api/projects': { projects: [{ id: 'P1', name: 'Project One', role: 'owner' }] },
      '/api/sessions': {
        fields: ['id', 'label', 'project', 'subjectId', 'subjectLabel', 'date'],
        rows,
      },
      '/api/xnat/data/projects/P1/subjects': { ResultSet: { Result: subjects } },
    };
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string) => {
        const body = routes[url.split('?')[0]];
        return new Response(JSON.stringify(body ?? { detail: 'Not found' }), {
          status: body ? 200 : 404,
        });
      }),
    );
    const me = {
      username: 'u',
      name: 'U',
      xnatUrl: '',
      launchpadUrl: '',
      canLaunch: false,
      showDownloads: false,
    };
    render(<App api={liveApi()} me={me} />);
    const project = await screen.findByText('Project One');
    await act(async () => fireEvent.click(project));
    let list = await screen.findByRole('listbox', { name: 'Subjects' });
    const alpha = await within(list).findByText('Alpha');

    rows.push(['E2', 'S2_MR', 'P1', 'S2', 'Beta', '2026-12-09']);
    subjects.push({ ID: 'S2', label: 'Beta' });
    vi.setSystemTime(Date.now() + INDEX_TTL);
    await act(async () => fireEvent.click(alpha));
    list = await screen.findByRole('listbox', { name: 'Subjects' });
    const beta = await within(list).findByText('Beta');
    await act(async () => fireEvent.click(beta));
    expect((await screen.findAllByText('S2_MR')).length).toBeGreaterThan(0);
  });
});
