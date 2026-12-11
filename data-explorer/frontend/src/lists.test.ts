import { beforeEach, describe, expect, it } from 'vitest';
import { ApiError } from './http';
import { legacyWorklists, localDownload, localLists } from './lists';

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

  it('starts the work over when the task changes', async () => {
    const { lists, id } = await create(['E1']);
    await lists.setItem(id, 'E1', { state: 'done', result: { verdict: 'fail' } });
    await lists.updateList(id, { kind: 'annotate' });
    const w = await lists.list(id);
    expect(w.kind).toBe('annotate');
    expect(w.items[0]).toMatchObject({ state: 'todo', result: null });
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
