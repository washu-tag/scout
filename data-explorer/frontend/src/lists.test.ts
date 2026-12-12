import { beforeEach, describe, expect, it } from 'vitest';
import { ApiError } from './http';
import { legacyWorklists, localDownload, localLists } from './lists';
import type { WorklistKind } from './types';

const me = { username: 'mlin', name: 'Mei Lin' };
const directory = [
  { username: 'mlin', name: 'Mei Lin' },
  { username: 'tnguyen', name: 'Tuan Nguyen' },
];

beforeEach(() => localStorage.clear());

describe('worklists kept in this browser', () => {
  const create = async (sessions = ['E1', 'E2', 'E3']) => {
    const lists = localLists(me, directory, null);
    const { id } = await lists.createList({
      name: 'QC',
      kind: 'qc',
      items: sessions.map((session) => ({ session })),
    });
    return { lists, id };
  };

  it('creates a worklist the creator owns', async () => {
    const { lists, id } = await create();
    const [summary] = await lists.lists();
    expect(summary).toMatchObject({
      id,
      name: 'QC',
      role: 'owner',
      people: 1,
      counts: { total: 3, todo: 3 },
    });
    await expect(localLists(me, directory, null).lists()).resolves.toHaveLength(1);
  });

  it('hands out the next open session, then the reader’s own', async () => {
    const { lists, id } = await create();
    await lists.assign(id, { sessions: ['E2'], assignee: 'mlin' });
    expect(await lists.next(id)).toBe('E2');
    await lists.setItem(id, 'E2', { state: 'done', result: { verdict: 'pass' } });
    expect(await lists.next(id, 'E2')).toBe('E3');
    expect(await lists.next(id, 'E3')).toBe('E3');
  });

  it('adds only sessions it does not already have', async () => {
    const { lists, id } = await create(['E1']);
    expect(await lists.addItems(id, ['E1', 'E2', 'E2'])).toEqual({ added: 1 });
  });

  it('changes the task only until work starts, as the server does', async () => {
    const { lists, id } = await create(['E1']);
    await lists.updateList(id, { kind: 'annotate' });
    await lists.setItem(id, 'E1', { state: 'done', result: { found: 1 } });
    await expect(lists.updateList(id, { kind: 'qc' })).rejects.toMatchObject({ status: 409 });
    const w = await lists.list(id);
    expect(w.kind).toBe('annotate');
    expect(w.items[0]).toMatchObject({ state: 'done', result: { found: 1 } });
  });

  it('takes only the tasks the server takes', async () => {
    localStorage.setItem(
      'scout-data-explorer-worklists',
      JSON.stringify([{ id: 'r', name: 'Old', kind: 'review', items: [] }]),
    );
    const lists = localLists(me, directory, null);
    expect(await lists.lists()).toEqual([]);
    await expect(
      lists.createList({ name: 'R', kind: 'review' as WorklistKind, items: [{ session: 'E1' }] }),
    ).rejects.toMatchObject({ status: 400 });
  });

  it('keeps an owner and refuses unknown assignees', async () => {
    const { lists, id } = await create();
    await expect(lists.unshare(id, 'mlin')).rejects.toMatchObject({ status: 409 });
    await expect(lists.assign(id, { sessions: ['E1'], assignee: 'tnguyen' })).rejects.toMatchObject(
      { status: 400 },
    );
    await lists.share(id, 'tnguyen', 'reader');
    expect(await lists.assign(id, { split: true })).toEqual({ assigned: 3 });
  });

  it("takes the usernames XNAT takes, and Keycloak's @", async () => {
    const { lists, id } = await create();
    for (const who of ["o'brien", 'm.lin@example.org'])
      await expect(lists.share(id, who, 'reader')).resolves.toEqual({ ok: true });
    for (const who of ['.mlin', '1mlin', 'a'.repeat(65)])
      await expect(lists.share(id, who, 'reader')).rejects.toMatchObject({ status: 400 });
  });

  it('hides worklists from people they are not shared with', async () => {
    const { id } = await create();
    const other = localLists({ username: 'tnguyen', name: 'Tuan Nguyen' }, directory, null);
    expect(await other.lists()).toEqual([]);
    await expect(other.list(id)).rejects.toBeInstanceOf(ApiError);
  });
});

describe('worklists saved only in this browser before server storage', () => {
  it('drops the ones without a current task', () => {
    const key = 'scout-data-explorer-worklists';
    localStorage.setItem(
      key,
      JSON.stringify([
        { id: 'a', kind: 'review', items: [] },
        { id: 'b', items: [] },
        { id: 'c', kind: 'qc', items: [] },
      ]),
    );
    expect(legacyWorklists().map((w) => w.id)).toEqual(['c']);
    expect(JSON.parse(localStorage.getItem(key) || '[]').map((w: { id: string }) => w.id)).toEqual([
      'c',
    ]);
  });

  it("reads each item's QC result and annotation count, in either saved shape", () => {
    localStorage.setItem(
      'scout-data-explorer-worklists',
      JSON.stringify([
        {
          id: 'c',
          kind: 'qc',
          items: [
            { id: 'E1', state: 'done', qc: { verdict: 'fail' } },
            { id: 'E2', state: 'done', found: 2 },
            { id: 'E3', state: 'done', result: { verdict: 'pass', found: 1 } },
          ],
        },
      ]),
    );
    expect(legacyWorklists()[0].items.map((i) => i.result)).toEqual([
      { verdict: 'fail' },
      { found: 2 },
      { verdict: 'pass', found: 1 },
    ]);
  });
});

describe('downloads kept in this browser', () => {
  it('records a plan and its progress', async () => {
    const plan = {
      sessions: ['E1'],
      scanTypes: ['CT'],
      formats: ['DICOM'],
      layout: 'project',
      simplified: true,
    };
    const { id } = await localDownload.create({ ...plan, mode: 'folder' });
    await localDownload.update(id, { status: 'running', filesDone: 3, failed: null });
    expect(await localDownload.get(id)).toMatchObject({
      ...plan,
      id,
      status: 'running',
      filesDone: 3,
    });
    expect(await localDownload.list()).toHaveLength(1);
    await expect(localDownload.get('local-missing')).rejects.toMatchObject({ status: 404 });
  });
});
