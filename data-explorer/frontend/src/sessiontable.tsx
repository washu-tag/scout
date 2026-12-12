/* The sessions table a project and Find share: a page of rows to sort, select and open. */
import { Fragment } from 'react';
import type { ReactNode } from 'react';
import type { Ctx } from './ctx';
import { fmt } from './format';
import type { Dir, Session, SessionSort } from './types';
import { Icon, Mod, SortTh } from './ui';

export const PAGE = 50;
/** The most sessions Select all takes. */
export const SELECT_MAX = 1000;

export interface SessionColumn {
  head: string;
  sort?: SessionSort;
  /** The row's cell, a ``<td>``. */
  cell: (s: Session) => ReactNode;
}

export const COLUMNS = {
  modality: {
    head: 'Modality',
    sort: 'modality',
    cell: (s) => (
      <td>
        <Mod m={s.modality} />
      </td>
    ),
  },
  date: {
    head: 'Exam date',
    sort: 'date',
    cell: (s) => <td className="num">{fmt.date(s.date)}</td>,
  },
  accession: {
    head: 'Accession',
    cell: (s) => <td className="mono muted">{s.accession || '—'}</td>,
  },
  added: {
    head: 'Added',
    sort: 'inserted',
    cell: (s) => <td className="muted">{fmt.rel(s.inserted)}</td>,
  },
} satisfies Record<string, SessionColumn>;

const pageSelected = (ctx: Ctx, rows: Session[]) =>
  rows.length > 0 && rows.every((r) => ctx.sel.has(r.id));

export function SessionTable({
  ctx,
  rows,
  columns,
  sort,
  setSort,
  onOpen,
  busy,
  children,
}: {
  ctx: Ctx;
  rows: Session[];
  columns: SessionColumn[];
  sort: [SessionSort, Dir];
  setSort: (sort: [SessionSort, Dir]) => void;
  onOpen: (s: Session) => void;
  busy: boolean;
  /** What shows under the rows while they load, or when there are none. */
  children?: ReactNode;
}) {
  const ids = rows.map((r) => r.id);
  const pageSel = pageSelected(ctx, rows);
  return (
    <div className={`tbl${busy ? ' busy' : ''}`}>
      <table>
        <thead>
          <tr>
            <th style={{ width: '1%' }}>
              <input
                type="checkbox"
                className="check"
                aria-label="Select the sessions on this page"
                checked={pageSel}
                disabled={!ids.length}
                onChange={() => ctx.toggleSel(ids, !pageSel)}
              />
            </th>
            {columns.map((c) =>
              c.sort ? (
                <SortTh
                  key={c.head}
                  col={c.sort}
                  sort={sort}
                  setSort={setSort}
                  first={c.sort === 'date' || c.sort === 'inserted' ? 'desc' : 'asc'}
                >
                  {c.head}
                </SortTh>
              ) : (
                <th key={c.head}>{c.head}</th>
              ),
            )}
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr
              key={r.id}
              className={`click${ctx.sel.has(r.id) ? ' sel' : ''}`}
              onClick={() => onOpen(r)}
            >
              <td onClick={(ev) => ev.stopPropagation()}>
                <input
                  type="checkbox"
                  className="check"
                  aria-label={`Select ${r.label}`}
                  checked={ctx.sel.has(r.id)}
                  onChange={() => ctx.toggleSel([r.id])}
                />
              </td>
              {columns.map((c) => (
                <Fragment key={c.head}>{c.cell(r)}</Fragment>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
      {children}
    </div>
  );
}

/** With the whole page selected and more matching: offers the rest, or says they are selected. */
export function SelectAllNote({
  ctx,
  rows,
  total,
  busy,
  selected,
  onSelectAll,
}: {
  ctx: Ctx;
  rows: Session[];
  total: number;
  busy: boolean;
  selected?: boolean;
  onSelectAll: () => void;
}) {
  if (!pageSelected(ctx, rows) || total <= rows.length) return null;
  return (
    <div className="note t-indigo sel-note">
      <Icon name="check" />
      <span>
        {selected ? (
          total > SELECT_MAX ? (
            `The first ${fmt.num(SELECT_MAX)} of ${fmt.num(total)} matching sessions are selected.`
          ) : (
            `All ${fmt.plural(total, 'matching session')} are selected.`
          )
        ) : (
          <>
            {'The '}
            {fmt.plural(rows.length, 'session')}
            {' on this page are selected. '}
            <button className="link" disabled={busy} onClick={onSelectAll}>
              {busy
                ? 'Selecting…'
                : total > SELECT_MAX
                  ? `Select the first ${fmt.num(SELECT_MAX)} of ${fmt.num(total)} matching`
                  : `Select all ${fmt.num(total)} matching`}
            </button>
          </>
        )}
      </span>
    </div>
  );
}
