import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { flushSync } from 'react-dom';
import { useParams } from 'react-router-dom';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import {
  createColumnHelper,
  flexRender,
  getCoreRowModel,
  getSortedRowModel,
  getPaginationRowModel,
  useReactTable,
  type Column,
  type Header,
  type SortingFn,
  type SortingState,
  type VisibilityState,
  type PaginationState,
} from '@tanstack/react-table';
import {
  activeFilterCount,
  anyFilterActive,
  downloadCsv,
  evidenceFilterClauses,
  filterClauses,
  filterRows,
  friendlyError,
  getSearch,
  getSearchProgress,
  getSearchRows,
  listSearchActions,
  newProgressId,
  type FilterState,
} from '../api/client';
import { HEIGHT_COMPACT, HEIGHT_EXPANDED, setHeight as setIframeHeight } from '../iframeHeight';
import { buildFilterPrompt, onViewerFillChange, requestViewerFill, viewerFill } from '../chat';
import { useChatPrompt } from '../ChatPrompt';
import { LoadingSpinner, QueryProgressInline, useLoadingProgress } from '../QueryProgress';
import { EvidenceFilterChips } from './searchDetail/EvidenceFilterChips';
import { FiltersModal } from './searchDetail/FiltersModal';
import { ExplainSqlModal } from './searchDetail/ExplainSqlModal';
import { ActionsToolbar } from './searchDetail/ActionsToolbar';
import { ContractIcon, ExpandIcon } from './searchDetail/icons';
import { fmtCell, fmtDate, fmtHeader } from './searchDetail/format';
import { columnFilterSpec, columnKind, type ColumnKind } from './searchDetail/columnKind';
import { toNumber, toTimestamp } from '../values';
import { ColumnProfileRow } from './searchDetail/ColumnProfileRow';
import { EvidenceCell } from './searchDetail/EvidenceCell';
import { hasEvidence } from './searchDetail/evidenceStats';
import { ReviewPanel } from './searchDetail/ReviewPanel';
import { ROW_ACTIVE_BG, compactBtn, paginationBtn } from './searchDetail/styles';

const COLUMNS_CONFIG: Array<{
  field: string;
  title: string;
  width: number;
  defaultHidden?: boolean;
  align?: 'right' | 'center';
  mono?: boolean;
  kind?: 'date' | 'evidence';
}> = [
  { field: 'epic_mrn', title: 'Epic MRN', width: 80, mono: true },
  { field: 'patient_mpi', title: 'Patient MPI', width: 90, mono: true, defaultHidden: true },
  { field: 'accession_number', title: 'Accession', width: 76, mono: true },
  {
    field: 'resolved_epic_mrn',
    title: 'Resolved MRN',
    width: 100,
    mono: true,
    defaultHidden: true,
  },
  {
    field: 'resolved_mpi',
    title: 'Resolved MPI',
    width: 100,
    mono: true,
    defaultHidden: true,
  },
  {
    field: 'scout_patient_id',
    title: 'Scout Patient ID',
    width: 100,
    mono: true,
    defaultHidden: true,
  },
  { field: 'message_dt', title: 'Date', width: 118, kind: 'date' },
  { field: 'modality', title: 'Modality', width: 84 },
  { field: 'service_name', title: 'Service', width: 162 },
  { field: 'sending_facility', title: 'Facility', width: 120, defaultHidden: true },
  { field: 'patient_age', title: 'Age', width: 50, align: 'right', defaultHidden: true },
  { field: 'sex', title: 'Sex', width: 54, align: 'center', defaultHidden: true },
  { field: 'evidence', title: 'Label', width: 110, defaultHidden: true },
  { field: 'ev_source', title: 'Matched on', width: 140, kind: 'evidence' },
];

type Row = Record<string, unknown>;

// The expander enlarges the embedding iframe, so it means nothing in a
// standalone tab. It asks chat to cover its page with the viewer; where chat
// can't, it goes full screen if the frames allow it, and otherwise grows the
// iframe's height.
const embedded = window.parent !== window;
const canFullscreen = document.fullscreenEnabled;

// Non-ActionsToolbar siblings in the toolbar row: pagination cluster,
// Filters, Columns, and (if embedded) the expander button.
const OTHER_TOOLBAR_SIBLINGS = 3 + (embedded ? 1 : 0);

// Exported with Matched on so the CSV has the phrases, not just the category.
const EVIDENCE_EXPORT = ['ev_positive_span', 'ev_negative_span', 'ev_dx_codes', 'ev_dx_text'];

const CONFIGURED_FIELDS = new Set(COLUMNS_CONFIG.map((c) => c.field));
// Used by the page but never shown as a column of their own.
const INTERNAL_FIELDS = new Set(['primary_report_identifier', ...EVIDENCE_EXPORT]);
const EXTRA_COLUMN_WIDTH = 110;
// Pinned while the table scrolls sideways, when one leads the visible columns.
const PINNABLE_FIELDS = new Set([
  'epic_mrn',
  'patient_mpi',
  'accession_number',
  'resolved_epic_mrn',
  'resolved_mpi',
  'scout_patient_id',
]);
// Past this many columns, the Columns menu gets a search box.
const COLUMN_SEARCH_THRESHOLD = 15;

const INITIAL_VISIBILITY: VisibilityState = Object.fromEntries(
  COLUMNS_CONFIG.filter((c) => c.defaultHidden).map((c) => [c.field, false]),
);

/** Defaults that depend on what the search returned. */
function dataVisibility(columns: string[], rows: Row[]): VisibilityState {
  // Four columns reads thin for a plain "latest reports" search.
  const bare = !columns.includes('ev_source');
  const visibility: VisibilityState = { patient_age: bare, sex: bare };
  // MPI-only legacy cohorts would otherwise show no patient ID.
  const blank = (v: unknown) => v == null || v === '';
  if (rows.some((r) => blank(r.epic_mrn) && !blank(r.patient_mpi))) visibility.patient_mpi = true;
  return visibility;
}

function columnLabel(col: Column<Row, unknown>): string {
  return String(col.columnDef.header ?? col.id);
}

const FIT_MIN_WIDTH = 40;
const FIT_MAX_WIDTH = 600;

const TOOLTIP_MAX_CHARS = 500;

/** On hover, a cell its column cuts off shows its full text as a tooltip.
 *  scrollWidth misses text that only reaches into the end padding, which
 *  still draws an ellipsis. */
function titleIfTruncated(td: HTMLElement) {
  const text = td.textContent ?? '';
  if (fittedWidth(td, td) <= td.getBoundingClientRect().width) td.title = '';
  else td.title = text.length > TOOLTIP_MAX_CHARS ? `${text.slice(0, TOOLTIP_MAX_CHARS)}…` : text;
}

/** Natural width of `content` plus `cell`'s horizontal padding. Measured on a
 *  hidden copy, since a full-width child would report the column's width. */
function fittedWidth(content: HTMLElement, cell: HTMLElement): number {
  const probe = document.createElement('div');
  probe.style.cssText = 'position:absolute;visibility:hidden;width:max-content;white-space:nowrap';
  for (const node of Array.from(content.childNodes)) probe.appendChild(node.cloneNode(true));
  cell.appendChild(probe);
  const width = probe.getBoundingClientRect().width;
  probe.remove();
  const style = getComputedStyle(cell);
  return width + parseFloat(style.paddingLeft) + parseFloat(style.paddingRight);
}

type SortKey = (v: unknown) => number | undefined;

const SORT_KEYS: Partial<Record<ColumnKind, SortKey>> = {
  numeric: toNumber,
  temporal: toTimestamp,
};

// Values `key` can't read sort after those it can; empty ones are left to
// sortUndefined, which keeps them last in both directions.
function sortBy(key: SortKey): SortingFn<Row> {
  return (a, b, id) => {
    const x = key(a.getValue(id));
    const y = key(b.getValue(id));
    if (x === undefined || y === undefined) {
      return x === y ? 0 : x === undefined ? 1 : -1;
    }
    return x - y;
  };
}

/** Patient, then date: how Scout lists reports. Dates that parse sort by time
 *  before any that don't, empty values go last, and ties keep the order the
 *  rows came back in. */
function inPatientOrder(rows: Row[], columns: string[]): Row[] {
  const patient = columns.includes('scout_patient_id')
    ? ['scout_patient_id']
    : ['epic_mrn', 'patient_mpi'].filter((c) => columns.includes(c));
  const keys = columns.includes('message_dt') ? [...patient, 'message_dt'] : patient;
  if (!keys.length) return rows;
  type Key = [rank: number, value: number | string];
  const keyOf = (column: string, v: unknown): Key => {
    if (v === null || v === undefined || v === '') return [2, ''];
    if (column === 'message_dt') {
      const t = toTimestamp(v);
      if (t !== undefined) return [0, t];
    }
    return [1, typeof v === 'object' ? JSON.stringify(v) : String(v)];
  };
  const compare = (a: Key, b: Key): number => {
    if (a[0] !== b[0]) return a[0] - b[0];
    if (a[1] === b[1]) return 0;
    return a[1] < b[1] ? -1 : 1;
  };
  return rows
    .map((row) => ({ row, keys: keys.map((k) => keyOf(k, row[k])) }))
    .sort((a, b) => {
      for (let i = 0; i < keys.length; i++) {
        const c = compare(a.keys[i], b.keys[i]);
        if (c) return c;
      }
      return 0;
    })
    .map((d) => d.row);
}

const columnHelper = createColumnHelper<Row>();

// Lets the empty table render its headers before the first fetch returns.
const DEFAULT_COLUMNS = COLUMNS_CONFIG.filter((c) => !c.defaultHidden).map((c) => c.field);

// Least self-evidencing first: a code-only row has no text in the report to
// check against, while a text match shows the reviewer its own phrase.
const REVIEW_ORDER = ['diagnosis_code', 'text', 'text_and_code'];

/** The phrase the chip shows, so equal evidence sorts together. */
function evidenceText(row: Row): string {
  return String(
    row.ev_negative_span || row.ev_positive_span || row.ev_dx_codes || '',
  ).toLowerCase();
}

function reviewRank(row: Row): number {
  if (row.ev_negative_span) return 0;
  // Unknown outranks everything explained: we could not say why it is here.
  const source = String(row.ev_source ?? '');
  if (!source) return 1;
  const i = REVIEW_ORDER.indexOf(source);
  return 2 + (i === -1 ? REVIEW_ORDER.length : i);
}

export default function SearchDetailPage() {
  const { searchId = '' } = useParams<{ searchId: string }>();
  const requestPrompt = useChatPrompt();
  const [pagination, setPagination] = useState<PaginationState>({ pageIndex: 0, pageSize: 100 });
  const [sorting, setSorting] = useState<SortingState>([]);
  const [appliedFilters, setAppliedFilters] = useState<FilterState>({});
  const [filtersModalOpen, setFiltersModalOpen] = useState(false);
  const [sqlModalOpen, setSqlModalOpen] = useState(false);
  const [colPickerOpen, setColPickerOpen] = useState(false);
  const [colPickerMaxHeight, setColPickerMaxHeight] = useState<number>();
  const [colQuery, setColQuery] = useState('');
  const [scrolledX, setScrolledX] = useState(false);
  const [scrollBoxWidth, setScrollBoxWidth] = useState<number>();
  const scrollBoxObserver = useRef<ResizeObserver | null>(null);
  const scrollBoxEl = useRef<HTMLDivElement | null>(null);
  const scrollBoxRef = useCallback((el: HTMLDivElement | null) => {
    scrollBoxObserver.current?.disconnect();
    scrollBoxEl.current = el;
    if (!el) return;
    const measure = () => setScrollBoxWidth(el.clientWidth);
    measure();
    scrollBoxObserver.current = new ResizeObserver(measure);
    scrollBoxObserver.current.observe(el);
  }, []);
  const colPickerRef = useRef<HTMLDivElement>(null);
  // Held at its opening size, so searching doesn't shrink it around the matches.
  const [colPickerSize, setColPickerSize] = useState<{ width: number; height: number }>();
  const colPickerPanelRef = useCallback((el: HTMLDivElement | null) => {
    if (!el) return;
    const { width, height } = el.getBoundingClientRect();
    setColPickerSize({ width, height });
  }, []);
  const [columnVisibility, setColumnVisibility] = useState<VisibilityState>(INITIAL_VISIBILITY);
  const [iframeExpanded, setIframeExpanded] = useState(false);
  const [fullscreen, setFullscreen] = useState(false);
  useEffect(() => {
    const onChange = () => setFullscreen(document.fullscreenElement !== null);
    document.addEventListener('fullscreenchange', onChange);
    return () => document.removeEventListener('fullscreenchange', onChange);
  }, []);
  const [fill, setFill] = useState(viewerFill);
  useEffect(() => onViewerFillChange(setFill), []);
  const enlarged = fill.filled || fullscreen || iframeExpanded;
  const expanderLabel = fullscreen
    ? 'Exit full screen'
    : enlarged
      ? 'Shrink viewer'
      : 'Enlarge viewer';
  const [review, setReview] = useState<{ id: string; at: number } | null>(null);
  const appliedFiltersKey = useMemo(() => JSON.stringify(appliedFilters), [appliedFilters]);

  const meta = useQuery({
    queryKey: ['search', searchId],
    queryFn: () => getSearch(searchId),
    enabled: !!searchId,
  });

  // One fetch of the whole cohort; sort/filter/paginate happen client-side.
  const ROWS_KEY = ['search', searchId, 'rows'];
  // Set per attempt so a retry polls its own progress, not the attempt it replaced.
  const progressId = useRef('');
  const rowsQ = useQuery({
    queryKey: ROWS_KEY,
    queryFn: ({ signal }) => {
      progressId.current = newProgressId();
      return getSearchRows(searchId, progressId.current, signal);
    },
    enabled: !!searchId,
  });

  // Cancelling aborts the fetch, which the server turns into a Trino cancel.
  const queryClient = useQueryClient();
  const [cancelled, setCancelled] = useState(false);

  const fetchProgress = useCallback(
    () =>
      progressId.current ? getSearchProgress(searchId, progressId.current) : Promise.resolve({}),
    [searchId],
  );
  const loadingState = useLoadingProgress(!rowsQ.data && rowsQ.isLoading, fetchProgress);
  const showLoading = loadingState.show;

  const actionsQ = useQuery({
    queryKey: ['search', searchId, 'actions'],
    queryFn: () => listSearchActions(searchId),
    enabled: !!searchId,
  });

  // A fresh cohort must not inherit a selection or an open reader.
  useEffect(() => {
    setReview(null);
  }, [rowsQ.data]);

  // Once per search, so a column the user hides stays hidden after a refetch.
  const defaultsFor = useRef<string | null>(null);
  useEffect(() => {
    if (!rowsQ.data || defaultsFor.current === searchId) return;
    defaultsFor.current = searchId;
    const { columns, rows } = rowsQ.data;
    setColumnVisibility((v) => ({ ...v, ...dataVisibility(columns, rows) }));
  }, [rowsQ.data, searchId]);

  useEffect(() => {
    if (!colPickerOpen) return;
    const onEvent = (e: MouseEvent | KeyboardEvent) => {
      if (e instanceof KeyboardEvent && e.key !== 'Escape') return;
      if (e instanceof MouseEvent && colPickerRef.current?.contains(e.target as Node)) return;
      setColPickerOpen(false);
    };
    document.addEventListener('mousedown', onEvent);
    document.addEventListener('keydown', onEvent);
    return () => {
      document.removeEventListener('mousedown', onEvent);
      document.removeEventListener('keydown', onEvent);
    };
  }, [colPickerOpen]);

  const available = useMemo<string[]>(() => rowsQ.data?.columns ?? DEFAULT_COLUMNS, [rowsQ.data]);

  // Distinct modalities present in the loaded cohort, for the filter dialog -
  // derived client-side from the full result set (no separate endpoint).
  const modalityOptions = useMemo(() => {
    const set = new Set<string>();
    for (const r of rowsQ.data?.rows ?? []) {
      const v = r.modality;
      if (v != null && v !== '') set.add(String(v));
    }
    return Array.from(set).sort();
  }, [rowsQ.data]);

  // The profile row sticks below the header, so it needs the header's actual
  // rendered height. A callback ref, not an effect, since the table only
  // renders once rows arrive and an effect keyed on mount would find no
  // header yet. Floored so a fractional height rounds down to a slight
  // overlap rather than up to a visible gap.
  const [headerHeight, setHeaderHeight] = useState(28);
  const headerObserver = useRef<ResizeObserver | null>(null);
  const headerRowRef = useCallback((el: HTMLTableRowElement | null) => {
    headerObserver.current?.disconnect();
    if (!el) return;
    const measure = () => setHeaderHeight(Math.floor(el.getBoundingClientRect().height));
    measure();
    headerObserver.current = new ResizeObserver(measure);
    headerObserver.current.observe(el);
  }, []);

  // Whether the toolbar row below has actually wrapped to a second line -
  // "Filters"'s marginLeft: auto (below) should only push it rightward on
  // a single line; once anything has wrapped, every line should just flow
  // left-aligned, or the auto margin leaves the exact same dead gap on
  // whichever line "Filters" ends up on that it was meant to avoid.
  // Detected by comparing children's vertical centers, not raw offsetTop:
  // the row's alignItems: center means same-line siblings of different
  // heights (a <select> vs. a small button) naturally land at different
  // offsetTops, so that comparison alone reported "wrapped" almost always.
  // Centers coincide for anything actually sharing a line regardless of
  // height; a second line's centers differ by roughly a full line height.
  const [toolbarWrapped, setToolbarWrapped] = useState(false);
  // Width available to ActionsToolbar: row width minus its other siblings'
  // natural widths, read from their own refs rather than ActionsToolbar's.
  // The sibling count is fixed rather than read from live DOM child count,
  // since ActionsToolbar renders a variable number of its own flat items.
  const [actionsAvailableWidth, setActionsAvailableWidth] = useState(0);
  const [toolbarGapPx, setToolbarGapPx] = useState(8);
  const leftClusterRef = useRef<HTMLDivElement>(null);
  const filtersRef = useRef<HTMLButtonElement>(null);
  const expanderRef = useRef<HTMLButtonElement>(null);
  const toolbarObserver = useRef<ResizeObserver | null>(null);
  const toolbarRowRef = useCallback((el: HTMLDivElement | null) => {
    toolbarObserver.current?.disconnect();
    if (!el) return;
    const measure = () => {
      const children = Array.from(el.children) as HTMLElement[];
      const centers = children.map((c) => c.offsetTop + c.offsetHeight / 2);
      const firstCenter = centers[0];
      setToolbarWrapped(centers.some((y) => Math.abs(y - firstCenter) > 1));

      const gapPx = parseFloat(getComputedStyle(el).columnGap) || 0;
      setToolbarGapPx(gapPx);
      const fixedWidth =
        (leftClusterRef.current?.offsetWidth ?? 0) +
        (filtersRef.current?.offsetWidth ?? 0) +
        (colPickerRef.current?.offsetWidth ?? 0) +
        (expanderRef.current?.offsetWidth ?? 0);
      const nextAvailable = Math.max(
        0,
        el.clientWidth - fixedWidth - gapPx * OTHER_TOOLBAR_SIBLINGS,
      );
      setActionsAvailableWidth(nextAvailable);
    };
    measure();
    toolbarObserver.current = new ResizeObserver(measure);
    toolbarObserver.current.observe(el);
    if (leftClusterRef.current) toolbarObserver.current.observe(leftClusterRef.current);
    if (filtersRef.current) toolbarObserver.current.observe(filtersRef.current);
  }, []);

  const dateFields = useMemo(
    () => new Set(COLUMNS_CONFIG.filter((c) => c.kind === 'date').map((c) => c.field)),
    [],
  );

  const extraFields = useMemo(
    () => available.filter((f) => !CONFIGURED_FIELDS.has(f) && !INTERNAL_FIELDS.has(f)),
    [available],
  );
  const extraFilterSpecs = useMemo(
    () => extraFields.map((f) => columnFilterSpec(f, rowsQ.data?.rows ?? [])),
    [extraFields, rowsQ.data],
  );
  // Extra columns belong to one search's SQL, so their filters don't carry to
  // the next. Reset during render, so no frame filters by a stale column.
  const [columnFiltersFor, setColumnFiltersFor] = useState(searchId);
  if (columnFiltersFor !== searchId) {
    setColumnFiltersFor(searchId);
    if (appliedFilters.columns) setAppliedFilters((f) => ({ ...f, columns: undefined }));
  }

  const columns = useMemo(() => {
    const rows = rowsQ.data?.rows ?? [];
    return [
      ...COLUMNS_CONFIG.filter((c) => available.includes(c.field)).map((c) =>
        columnHelper.accessor((row: Row) => row[c.field] ?? undefined, {
          id: c.field,
          header: c.title,
          size: c.width,
          cell: (info) => {
            if (c.kind === 'date') return fmtDate(info.getValue());
            if (c.kind === 'evidence') return <EvidenceCell row={info.row.original} />;
            return fmtCell(info.getValue());
          },
          sortingFn:
            c.kind === 'evidence'
              ? (a, b) =>
                  reviewRank(a.original) - reviewRank(b.original) ||
                  evidenceText(a.original).localeCompare(evidenceText(b.original))
              : c.kind === 'date'
                ? sortBy(toTimestamp)
                : 'auto',
          // Evidence ranks on the whole row, so an empty ev_source still sorts.
          sortUndefined: c.kind === 'evidence' ? false : 'last',
          meta: { align: c.align, mono: c.mono },
        }),
      ),
      ...extraFields.map((field) => {
        const kind = columnKind(field, rows);
        const key = SORT_KEYS[kind];
        const format = kind === 'temporal' ? fmtDate : fmtCell;
        return columnHelper.accessor((row: Row) => row[field] ?? undefined, {
          id: field,
          header: fmtHeader(field),
          size: EXTRA_COLUMN_WIDTH,
          cell: (info) => format(info.getValue()),
          sortingFn: key ? sortBy(key) : 'auto',
          sortUndefined: 'last',
          meta: { align: kind === 'numeric' ? 'right' : undefined },
        });
      }),
    ];
  }, [available, extraFields, rowsQ.data]);

  // A search that sets its own order opens in it; any other opens by patient,
  // then date. TanStack then sorts/paginates on demand.
  const ordered = meta.data?.ordered;
  const cohort = useMemo(() => {
    const rows = rowsQ.data?.rows ?? [];
    return rowsQ.data && ordered === false ? inPatientOrder(rows, rowsQ.data.columns) : rows;
  }, [rowsQ.data, ordered]);
  const data = useMemo(() => filterRows(cohort, appliedFilters), [cohort, appliedFiltersKey]);

  const table = useReactTable({
    data,
    columns,
    state: { sorting, columnVisibility, pagination },
    onSortingChange: (updater) => {
      setSorting(updater);
      setPagination((p) => ({ ...p, pageIndex: 0 }));
    },
    onColumnVisibilityChange: setColumnVisibility,
    onPaginationChange: setPagination,
    // Stable id so selection survives client-side sort/filter/paginate.
    getRowId: (row: Row, index) =>
      row.primary_report_identifier != null ? String(row.primary_report_identifier) : String(index),
    getCoreRowModel: getCoreRowModel(),
    getSortedRowModel: getSortedRowModel(),
    getPaginationRowModel: getPaginationRowModel(),
    columnResizeMode: 'onChange',
    defaultColumn: { minSize: 40 },
  });

  const firstVisible = table.getVisibleLeafColumns()[0];
  const pinnedId =
    firstVisible && PINNABLE_FIELDS.has(firstVisible.id) ? firstVisible.id : undefined;

  const allColumns = table.getAllLeafColumns();
  const visibleCount = allColumns.filter((c) => c.getIsVisible()).length;
  useEffect(() => {
    if (visibleCount === 0) setReview(null);
  }, [visibleCount]);
  const query = colQuery.trim().toLowerCase();
  const matchingColumns = query
    ? allColumns.filter(
        (c) => columnLabel(c).toLowerCase().includes(query) || c.id.toLowerCase().includes(query),
      )
    : allColumns;
  const setMatchingVisible = (visible: boolean) =>
    setColumnVisibility({
      ...columnVisibility,
      ...Object.fromEntries(matchingColumns.map((c) => [c.id, visible])),
    });
  const resetColumns = () => {
    if (!rowsQ.data) return;
    table.resetColumnSizing();
    setColumnVisibility({
      ...INITIAL_VISIBILITY,
      ...dataVisibility(rowsQ.data.columns, rowsQ.data.rows),
    });
  };

  // Columns stretch to fill the box until the user sizes one, then keep
  // their pixel widths and the trailing filler takes any spare room.
  const totalSize = table.getTotalSize();
  const userSized = Object.keys(table.getState().columnSizing).length > 0;
  const fillScale =
    !userSized && scrollBoxWidth && scrollBoxWidth > totalSize ? scrollBoxWidth / totalSize : 1;
  const widthOf = (col: Column<Row, unknown>) => Math.floor(col.getSize() * fillScale);
  const filledSizes = () =>
    Object.fromEntries(table.getVisibleLeafColumns().map((c) => [c.id, widthOf(c)]));

  // Fits the header, its profile chart, and the cells on the current page.
  const fitColumn = (columnId: string, th: HTMLElement) => {
    const label = th.querySelector<HTMLElement>('[data-col-label]');
    let widest = label ? fittedWidth(label, th) : 0;
    const cells =
      th.closest('table')?.querySelectorAll<HTMLElement>('td[data-col], td[data-profile-col]') ??
      [];
    for (const td of cells) {
      if (td.dataset.col === columnId || td.dataset.profileCol === columnId) {
        widest = Math.max(widest, fittedWidth(td, td));
      }
    }
    const width = Math.min(FIT_MAX_WIDTH, Math.max(FIT_MIN_WIDTH, Math.ceil(widest) + 4));
    const filled = fillScale > 1 ? filledSizes() : null;
    table.setColumnSizing((sizes) => ({ ...sizes, ...filled, [columnId]: width }));
  };

  // The resize handler reads the column's size when the drag starts, so the
  // stretched widths are committed first and the edge tracks the cursor.
  const startResize = (header: Header<Row, unknown>, e: React.MouseEvent | React.TouchEvent) => {
    if (fillScale > 1) flushSync(() => table.setColumnSizing(filledSizes()));
    header.getResizeHandler()(e);
  };

  // Sorted, not paginated: the reader walks the whole filtered cohort.
  const queue = table.getSortedRowModel().rows;
  const pageSize = pagination.pageSize;

  // Position first, since report ids repeat on a row-per-diagnosis cohort;
  // the id only re-finds the row after a filter reshuffles the queue.
  const reviewAt =
    review === null
      ? -1
      : queue[review.at]?.id === review.id
        ? review.at
        : queue.findIndex((r) => r.id === review.id);

  // Follow the reader, so closing the panel lands where they stopped.
  const goToReview = (next: number) => {
    const row = queue[next];
    if (!row) return;
    setReview({ id: row.id, at: next });
    setPagination((p) => ({ ...p, pageIndex: Math.floor(next / pageSize) }));
  };

  const total = data.length;
  const lastPage = table.getPageCount() || 1;
  const pageIndex = table.getState().pagination.pageIndex;

  // Derived from `data` (the already-filtered dataset), not
  // `table.getPrePaginationRowModel()`: useReactTable returns the same
  // table-instance reference across renders (it mutates in place), so
  // memoizing on `[table]` would only ever run once and freeze at whatever
  // was loaded on the first render. Sorting doesn't change which rows are
  // present, only their order, so `data` is an equivalent - and reactive -
  // source for this set.
  const visibleReportIds = useMemo(
    () =>
      data
        .map((row) => row.primary_report_identifier)
        .filter((id): id is string => typeof id === 'string'),
    [data],
  );
  const appliedFilterClauses = useMemo(
    () => [...filterClauses(appliedFilters), ...evidenceFilterClauses(appliedFilters)],
    [appliedFiltersKey],
  );

  return (
    <div
      style={{
        display: 'flex',
        flexDirection: 'column',
        flex: '1 1 auto',
        minHeight: 0,
      }}
    >
      <div
        style={{
          display: 'flex',
          alignItems: 'center',
          marginBottom: '0.3rem',
          fontSize: '0.85rem',
          flex: '0 0 auto',
        }}
      >
        {cancelled && !rowsQ.data ? (
          <>
            <span style={{ color: 'var(--rv-muted)', fontSize: '0.7rem' }}>
              Cancelled · {loadingState.seconds}s
            </span>
            <button
              type="button"
              style={compactBtn}
              onClick={() => {
                setCancelled(false);
                rowsQ.refetch();
              }}
            >
              Retry
            </button>
          </>
        ) : (
          showLoading &&
          !rowsQ.error && (
            <>
              <QueryProgressInline {...loadingState} doneLabel="Reports loaded" />
              {!rowsQ.data && (
                <button
                  type="button"
                  style={compactBtn}
                  onClick={() => {
                    setCancelled(true);
                    queryClient.cancelQueries({ queryKey: ROWS_KEY, exact: true });
                  }}
                >
                  Cancel
                </button>
              )}
            </>
          )
        )}
        <span style={{ flex: 1 }} />
        {
          <span
            title="Search ID"
            style={{
              color: 'var(--rv-muted)',
              fontSize: '0.7rem',
              fontFamily: 'ui-monospace, SFMono-Regular, Menlo, monospace',
              userSelect: 'all',
            }}
          >
            {searchId}
          </span>
        }
      </div>
      {rowsQ.error && (
        <p style={{ color: 'var(--rv-danger)' }}>{friendlyError(rowsQ.error, 'these rows')}</p>
      )}
      {
        <div
          style={{
            display: 'flex',
            flexDirection: 'column',
            flex: '1 1 auto',
            minHeight: 0,
          }}
        >
          {rowsQ.data?.truncated && (
            <div
              style={{
                flex: '0 0 auto',
                marginBottom: '0.4rem',
                padding: '0.35rem 0.6rem',
                fontSize: '0.78rem',
                color: 'var(--rv-muted)',
                background: 'var(--rv-surface-2)',
                border: '1px solid var(--rv-border)',
                borderRadius: 4,
              }}
            >
              More than {rowsQ.data?.total.toLocaleString()} reports match, exceeding the display
              limit. Narrow your search to view all matching reports.
            </div>
          )}
          {/* Containing block for the review panel. The box inside scrolls,
              so anchoring to it would scroll the panel away with the rows. */}
          <div style={{ position: 'relative', flex: '1 1 auto', minHeight: 0 }}>
            <div
              ref={scrollBoxRef}
              onScroll={(e) => setScrolledX(e.currentTarget.scrollLeft > 0)}
              style={{
                position: 'absolute',
                inset: 0,
                overflowX: 'auto',
                overflowY: 'auto',
                background: 'var(--rv-surface)',
                border: '1px solid var(--rv-border)',
                borderRadius: 4,
              }}
            >
              <table
                style={{
                  borderCollapse: 'collapse',
                  fontSize: '0.85rem',
                  width: '100%',
                  minWidth: totalSize,
                  // Fixed layout so column-resize widths actually render.
                  tableLayout: 'fixed',
                }}
              >
                <thead>
                  {table.getHeaderGroups().map((hg, hgIndex) => (
                    <tr key={hg.id} ref={hgIndex === 0 ? headerRowRef : undefined}>
                      {hg.headers.map((header) => {
                        const colMeta = header.column.columnDef.meta as
                          | { align?: 'right' | 'center' }
                          | undefined;
                        const sorted = header.column.getIsSorted();
                        const isResizing = header.column.getIsResizing();
                        const label = columnLabel(header.column);
                        const pinned = header.column.id === pinnedId;
                        return (
                          <th
                            key={header.id}
                            onClick={header.column.getToggleSortingHandler()}
                            title={label === header.id ? label : `${label} (${header.id})`}
                            style={{
                              textAlign: colMeta?.align ?? 'left',
                              padding: '0.35rem 0.45rem',
                              fontSize: '0.78rem',
                              fontWeight: 600,
                              color: 'var(--rv-muted)',
                              background: 'var(--rv-surface-2)',
                              // border-collapse: collapse + sticky drops
                              // border-bottom on scroll; box-shadow survives.
                              boxShadow:
                                pinned && scrolledX
                                  ? 'inset 0 -1px 0 var(--rv-border), inset -1px 0 0 var(--rv-border)'
                                  : 'inset 0 -1px 0 var(--rv-border)',
                              whiteSpace: 'nowrap',
                              overflow: 'hidden',
                              textOverflow: 'ellipsis',
                              width: widthOf(header.column),
                              // So a column's size is its whole width, padding included.
                              boxSizing: 'border-box',
                              cursor: 'pointer',
                              userSelect: 'none',
                              position: 'sticky',
                              top: 0,
                              ...(pinned ? { left: 0, zIndex: 3 } : { zIndex: 1 }),
                            }}
                          >
                            <span data-col-label>
                              {flexRender(header.column.columnDef.header, header.getContext())}
                              {sorted === 'asc' ? ' ↑' : sorted === 'desc' ? ' ↓' : ''}
                            </span>
                            <div
                              className="scout-col-resize"
                              title="Drag to resize, double-click to fit"
                              onMouseDown={(e) => startResize(header, e)}
                              onTouchStart={(e) => startResize(header, e)}
                              onClick={(e) => e.stopPropagation()}
                              onDoubleClick={(e) => {
                                e.stopPropagation();
                                const th = e.currentTarget.closest('th');
                                if (th) fitColumn(header.column.id, th);
                              }}
                              style={{
                                position: 'absolute',
                                right: 0,
                                top: 0,
                                bottom: 0,
                                width: 8,
                                cursor: 'col-resize',
                                userSelect: 'none',
                                touchAction: 'none',
                                ...(isResizing
                                  ? { borderRight: '2px solid var(--rv-accent)' }
                                  : {}),
                              }}
                            />
                          </th>
                        );
                      })}
                      <th
                        aria-hidden
                        style={{
                          padding: 0,
                          background: 'var(--rv-surface-2)',
                          boxShadow: 'inset 0 -1px 0 var(--rv-border)',
                          position: 'sticky',
                          top: 0,
                          zIndex: 1,
                        }}
                      />
                    </tr>
                  ))}
                  {!!rowsQ.data && (
                    <ColumnProfileRow
                      columns={table.getVisibleLeafColumns()}
                      rows={data}
                      dateFields={dateFields}
                      stickyTop={headerHeight}
                      pinnedId={pinnedId}
                      pinnedDivider={scrolledX}
                    />
                  )}
                </thead>
                <tbody>
                  {visibleCount === 0 && !!rowsQ.data && (
                    <tr>
                      <td
                        style={{ padding: '1rem', textAlign: 'center', color: 'var(--rv-muted)' }}
                      >
                        No columns shown. Choose some from Columns.
                      </td>
                    </tr>
                  )}
                  {(visibleCount > 0 ? table.getRowModel().rows : []).map((row, onPage) => {
                    const at = pageIndex * pageSize + onPage;
                    const active = reviewAt === at;
                    return (
                      <React.Fragment key={row.id}>
                        <tr
                          className={active ? undefined : 'scout-row'}
                          onClick={() => setReview({ id: row.id, at })}
                          style={{
                            borderBottom: '1px solid var(--rv-border)',
                            cursor: 'pointer',
                            background: active ? ROW_ACTIVE_BG : 'transparent',
                          }}
                        >
                          {row.getVisibleCells().map((cell) => {
                            const colMeta = cell.column.columnDef.meta as
                              | { align?: 'right' | 'center'; mono?: boolean }
                              | undefined;
                            const pinned = cell.column.id === pinnedId;
                            return (
                              <td
                                key={cell.id}
                                data-col={cell.column.id}
                                className={pinned ? 'scout-pinned' : undefined}
                                // Matched on's chips carry their own tooltips.
                                onMouseEnter={
                                  cell.column.id === 'ev_source'
                                    ? undefined
                                    : (e) => titleIfTruncated(e.currentTarget)
                                }
                                style={{
                                  padding: '0.3rem 0.45rem',
                                  fontSize: '0.78rem',
                                  textAlign: colMeta?.align ?? 'left',
                                  whiteSpace: 'nowrap',
                                  overflow: 'hidden',
                                  textOverflow: 'ellipsis',
                                  fontFamily: colMeta?.mono
                                    ? 'ui-monospace, SFMono-Regular, Menlo, monospace'
                                    : 'inherit',
                                  ...(pinned
                                    ? {
                                        position: 'sticky',
                                        left: 0,
                                        ...(scrolledX
                                          ? { boxShadow: 'inset -1px 0 0 var(--rv-border)' }
                                          : null),
                                        ...(active ? { background: ROW_ACTIVE_BG } : null),
                                      }
                                    : null),
                                }}
                              >
                                {flexRender(cell.column.columnDef.cell, cell.getContext())}
                              </td>
                            );
                          })}
                          <td aria-hidden />
                        </tr>
                      </React.Fragment>
                    );
                  })}
                  {visibleCount > 0 && table.getRowModel().rows.length === 0 && !!rowsQ.data && (
                    <tr>
                      <td
                        colSpan={table.getVisibleFlatColumns().length + 1}
                        style={{ padding: 0, textAlign: 'center', color: 'var(--rv-muted)' }}
                      >
                        {/* Sized to the visible box, so it stays in view on a wide table. */}
                        <div
                          style={{
                            position: 'sticky',
                            left: 0,
                            width: scrollBoxWidth,
                            padding: '1rem',
                            boxSizing: 'border-box',
                          }}
                        >
                          {anyFilterActive(appliedFilters)
                            ? 'No rows match your filters.'
                            : 'No reports in this search.'}
                        </div>
                      </td>
                    </tr>
                  )}
                </tbody>
              </table>
              {!rowsQ.data && !cancelled && !rowsQ.error && (
                <LoadingSpinner show={showLoading} fill />
              )}
              {!rowsQ.data && cancelled && (
                <div
                  style={{
                    position: 'absolute',
                    inset: 0,
                    display: 'flex',
                    alignItems: 'center',
                    justifyContent: 'center',
                    color: 'var(--rv-muted)',
                    fontSize: '0.8rem',
                  }}
                >
                  Query cancelled. Retry to load these reports.
                </div>
              )}
            </div>
            {reviewAt >= 0 && (
              <ReviewPanel
                queue={queue.map((r) => r.original)}
                index={reviewAt}
                onIndex={goToReview}
                onClose={() => setReview(null)}
              />
            )}
          </div>
          {hasEvidence(rowsQ.data?.rows ?? []) && (
            <EvidenceFilterChips
              rows={rowsQ.data?.rows ?? []}
              filters={appliedFilters}
              onChange={setAppliedFilters}
            />
          )}
          <div
            ref={toolbarRowRef}
            style={{
              position: 'relative',
              display: 'flex',
              gap: '0.5rem',
              alignItems: 'center',
              marginTop: '0.75rem',
              fontSize: '0.85rem',
              flex: '0 0 auto',
              // Wrap is the fallback once content genuinely doesn't fit one
              // line - without it, buttons overflow past the window edge
              // instead of reaching a second line.
              flexWrap: 'wrap',
            }}
          >
            <div
              ref={leftClusterRef}
              style={{ display: 'flex', gap: '0.5rem', alignItems: 'center' }}
            >
              <button
                type="button"
                onClick={() => table.previousPage()}
                disabled={!rowsQ.data || !table.getCanPreviousPage()}
                className="scout-toolbar-btn"
                style={{ ...paginationBtn, flexShrink: 0 }}
              >
                Prev
              </button>
              <span
                style={{
                  whiteSpace: 'nowrap',
                  flexShrink: 0,
                  fontVariantNumeric: 'tabular-nums',
                  minWidth: 46,
                  textAlign: 'center',
                }}
              >
                {pageIndex + 1} / {lastPage}
              </span>
              <button
                type="button"
                onClick={() => table.nextPage()}
                disabled={!rowsQ.data || !table.getCanNextPage()}
                className="scout-toolbar-btn"
                style={{ ...paginationBtn, flexShrink: 0 }}
              >
                Next
              </button>
              <span
                style={{
                  marginLeft: '0.4rem',
                  color: 'var(--rv-muted)',
                  whiteSpace: 'nowrap',
                  flexShrink: 0,
                }}
              >
                Per page:
              </span>
              <select
                value={pagination.pageSize}
                onChange={(e) => table.setPageSize(Number(e.target.value))}
                disabled={!rowsQ.data}
                style={{ fontSize: '0.85rem', flexShrink: 0 }}
              >
                <option value={50}>50</option>
                <option value={100}>100</option>
                <option value={200}>200</option>
                <option value={500}>500</option>
              </select>
              <span
                style={{
                  color: 'var(--rv-muted)',
                  fontSize: '0.75rem',
                  whiteSpace: 'nowrap',
                  flexShrink: 0,
                  fontVariantNumeric: 'tabular-nums',
                }}
              >
                {meta.error
                  ? 'Failed to load metadata'
                  : rowsQ.data
                    ? `${total.toLocaleString()} rows`
                    : ''}
              </span>
              {/* visibility (not mount) so the row doesn't reflow on fetch. */}
              <span
                aria-label="Loading"
                role="status"
                aria-hidden={!(rowsQ.isFetching && !rowsQ.isLoading)}
                style={{
                  visibility: rowsQ.isFetching && !rowsQ.isLoading ? 'visible' : 'hidden',
                  width: 13,
                  height: 13,
                  borderRadius: '50%',
                  border: '2px solid var(--rv-border)',
                  borderTopColor: '#ea580c',
                  animation: 'scoutSpin 0.8s linear infinite',
                  display: 'inline-block',
                  flexShrink: 0,
                }}
              />
            </div>
            <button
              ref={filtersRef}
              type="button"
              disabled={!rowsQ.data}
              onClick={() => setFiltersModalOpen(true)}
              style={
                activeFilterCount(appliedFilters) > 0
                  ? {
                      ...paginationBtn,
                      background: 'var(--rv-accent)',
                      color: '#fff',
                      flexShrink: 0,
                      marginLeft: toolbarWrapped ? undefined : 'auto',
                    }
                  : {
                      ...paginationBtn,
                      flexShrink: 0,
                      marginLeft: toolbarWrapped ? undefined : 'auto',
                    }
              }
              // The active/accent style keeps paginationBtn's own border
              // (not accent-colored, so it's an actual visible outline
              // against the blue fill) and gets a border/brightness-only
              // hover variant - changing the background would wash out the
              // white text.
              className={
                activeFilterCount(appliedFilters) > 0
                  ? 'scout-toolbar-btn-accent'
                  : 'scout-toolbar-btn'
              }
              title="Filter rows"
            >
              {activeFilterCount(appliedFilters) > 0
                ? `Filters (${activeFilterCount(appliedFilters)})`
                : 'Filters'}
            </button>
            <div ref={colPickerRef} style={{ position: 'relative', flexShrink: 0 }}>
              <button
                type="button"
                disabled={!rowsQ.data}
                onClick={() => {
                  // Opens upward, so it stays below the table's top edge.
                  const top = colPickerRef.current?.getBoundingClientRect().top ?? 0;
                  const tableTop = Math.max(
                    0,
                    scrollBoxEl.current?.getBoundingClientRect().top ?? 0,
                  );
                  setColPickerMaxHeight(Math.max(120, top - tableTop - 4));
                  setColPickerSize(undefined);
                  setColQuery('');
                  setColPickerOpen((v) => !v);
                }}
                className="scout-toolbar-btn"
                style={paginationBtn}
                title="Show/hide columns"
              >
                Columns ▾
              </button>
              {colPickerOpen && (
                <div
                  ref={colPickerPanelRef}
                  style={{
                    position: 'absolute',
                    bottom: '100%',
                    right: 0,
                    marginBottom: 4,
                    background: 'var(--rv-surface)',
                    border: '1px solid var(--rv-border)',
                    borderRadius: 4,
                    boxShadow: '0 4px 12px rgba(0,0,0,0.12)',
                    padding: '0.4rem 0.6rem',
                    fontSize: '0.78rem',
                    zIndex: 10,
                    minWidth: 200,
                    maxHeight: colPickerMaxHeight,
                    width: colPickerSize?.width,
                    height: colPickerSize?.height,
                    boxSizing: 'border-box',
                    display: 'flex',
                    flexDirection: 'column',
                  }}
                >
                  <div
                    style={{
                      flexShrink: 0,
                      display: 'flex',
                      flexDirection: 'column',
                      gap: '0.35rem',
                      paddingBottom: '0.35rem',
                      marginBottom: '0.2rem',
                      borderBottom: '1px solid var(--rv-border)',
                    }}
                  >
                    <div style={{ color: 'var(--rv-muted)' }}>
                      {visibleCount} of {allColumns.length} shown
                    </div>
                    <div style={{ display: 'flex', gap: '0.3rem' }}>
                      <button
                        type="button"
                        style={{ ...compactBtn, marginLeft: 0 }}
                        disabled={matchingColumns.every((c) => c.getIsVisible())}
                        onClick={() => setMatchingVisible(true)}
                      >
                        {query ? 'Show matches' : 'Show all'}
                      </button>
                      <button
                        type="button"
                        style={{ ...compactBtn, marginLeft: 0 }}
                        disabled={!matchingColumns.some((c) => c.getIsVisible())}
                        onClick={() => setMatchingVisible(false)}
                      >
                        {query ? 'Hide matches' : 'Hide all'}
                      </button>
                      <button
                        type="button"
                        style={{ ...compactBtn, marginLeft: 0 }}
                        onClick={resetColumns}
                        title="Back to the columns this search opened with"
                      >
                        Reset
                      </button>
                    </div>
                    {allColumns.length > COLUMN_SEARCH_THRESHOLD && (
                      <input
                        type="search"
                        autoFocus
                        value={colQuery}
                        onChange={(e) => setColQuery(e.target.value)}
                        placeholder="Find a column"
                        aria-label="Find a column"
                        style={{
                          fontSize: '0.75rem',
                          padding: '0.2rem 0.35rem',
                          border: '1px solid var(--rv-border)',
                          borderRadius: 3,
                          background: 'var(--rv-surface)',
                          color: 'var(--rv-fg)',
                        }}
                      />
                    )}
                  </div>
                  <div style={{ overflowY: 'auto', minHeight: 0 }}>
                    {matchingColumns.map((col) => (
                      <label
                        key={col.id}
                        title={col.id}
                        style={{
                          display: 'flex',
                          gap: '0.4rem',
                          padding: '0.15rem 0',
                          cursor: 'pointer',
                          whiteSpace: 'nowrap',
                        }}
                      >
                        <input
                          type="checkbox"
                          checked={col.getIsVisible()}
                          onChange={col.getToggleVisibilityHandler()}
                        />
                        {columnLabel(col)}
                      </label>
                    ))}
                    {matchingColumns.length === 0 && (
                      <div style={{ color: 'var(--rv-muted)', padding: '0.15rem 0' }}>
                        No matching columns
                      </div>
                    )}
                  </div>
                </div>
              )}
            </div>
            <ActionsToolbar
              searchId={searchId}
              visibleReportIds={visibleReportIds}
              filters={appliedFilterClauses}
              disabled={!rowsQ.data}
              availableWidth={actionsAvailableWidth}
              gapPx={toolbarGapPx}
              // Explain Search's per-search visibility (nothing to explain
              // yet) is a page-level concern, not something the backend
              // catalog encodes.
              actions={(actionsQ.data ?? []).filter(
                (a) => a.id !== 'explain-search' || meta.data?.sql_explanation || meta.data?.sql,
              )}
              clientHandlers={{
                'explain-search': () => setSqlModalOpen(true),
                'download-csv': () => {
                  // Always include the unique id so exported rows stay
                  // identifiable even if the user hid the id/accession
                  // columns.
                  const cols = table.getVisibleLeafColumns().map((c) => c.id);
                  if (!cols.includes('primary_report_identifier')) {
                    cols.unshift('primary_report_identifier');
                  }
                  if (cols.includes('ev_source')) {
                    const present = new Set(rowsQ.data?.columns ?? []);
                    cols.push(...EVIDENCE_EXPORT.filter((f) => present.has(f)));
                  }
                  downloadCsv(
                    `${searchId}.csv`,
                    cols,
                    table.getPrePaginationRowModel().rows.map((r) => r.original),
                  );
                },
              }}
            />
            {embedded && (
              <button
                ref={expanderRef}
                type="button"
                disabled={fill.pending}
                onClick={async () => {
                  if (document.fullscreenElement) return void document.exitFullscreen();
                  if (fill.filled) return void requestViewerFill(false);
                  if (iframeExpanded) {
                    setIframeExpanded(false);
                    return setIframeHeight(HEIGHT_COMPACT);
                  }
                  if (await requestViewerFill(true)) return;
                  if (canFullscreen) {
                    try {
                      return await document.documentElement.requestFullscreen();
                    } catch {
                      // Refused: grow the iframe instead.
                    }
                  }
                  setIframeExpanded(true);
                  setIframeHeight(HEIGHT_EXPANDED);
                }}
                title={expanderLabel}
                aria-label={expanderLabel}
                className="scout-toolbar-btn"
                style={{
                  ...paginationBtn,
                  display: 'inline-flex',
                  alignItems: 'center',
                  padding: '0.2rem 0.35rem',
                  flexShrink: 0,
                }}
              >
                {enlarged ? <ContractIcon /> : <ExpandIcon />}
              </button>
            )}
          </div>
        </div>
      }
      {sqlModalOpen && (
        <ExplainSqlModal
          explanation={meta.data?.sql_explanation ?? ''}
          sql={meta.data?.sql ?? ''}
          executedSql={meta.data?.executed_sql ?? ''}
          rows={rowsQ.data?.rows ?? []}
          keptRows={
            rowsQ.data?.truncated && meta.data?.ordered === false ? rowsQ.data.total : undefined
          }
          onFilter={(patch) => {
            setAppliedFilters((f) => ({ ...f, ...patch }));
            setSqlModalOpen(false);
          }}
          onClose={() => setSqlModalOpen(false)}
        />
      )}
      {filtersModalOpen && (
        <FiltersModal
          initial={appliedFilters}
          availableColumns={available}
          modalityOptions={modalityOptions}
          extraColumns={extraFilterSpecs}
          onApply={(next) => {
            setAppliedFilters(next);
            setFiltersModalOpen(false);
          }}
          onRefineInChat={(next) => {
            requestPrompt(buildFilterPrompt(searchId, next), {
              title: 'Filter in Chat?',
              onConfirm: () => {
                setAppliedFilters(next);
                setFiltersModalOpen(false);
              },
            });
          }}
          onClose={() => setFiltersModalOpen(false)}
        />
      )}
    </div>
  );
}
