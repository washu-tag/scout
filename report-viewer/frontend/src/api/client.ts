// Single thin fetch wrapper. The SPA is served from the same origin as
// the FastAPI backend (via the /spa/ StaticFiles mount), so absolute URLs
// like /api/searches resolve correctly and the oauth2-proxy session
// cookie rides along automatically (credentials: 'same-origin' is the
// default). The backend reads identity from the oauth2-proxy headers
// Traefik injects at the ingress, so no bearer plumbing is needed here.

import { productName } from '../productName';
import { ISO_DATEISH, toNumber, toTimestamp } from '../values';

export class ApiError extends Error {
  status: number;
  body: unknown;
  constructor(status: number, message: string, body: unknown) {
    super(message);
    this.status = status;
    this.body = body;
  }
}

// Never surfaces the raw FastAPI `detail` (can leak SQL fragments / stack
// remnants). Status code stays as small print for support triage.
export function friendlyError(err: unknown, subject: string): string {
  if (!(err instanceof ApiError)) {
    return `Couldn't reach the report-viewer service. Check your connection or try again in a moment.`;
  }
  switch (err.status) {
    case 401:
    case 403:
      return `Your session has expired, or you don't have access to ${subject}. Refresh the page to sign back in.`;
    case 404:
      return `${subject ? subject[0].toUpperCase() + subject.slice(1) : 'It'} couldn't be found.`;
    default:
      return `Something went wrong loading ${subject}. Try again in a moment; if it keeps happening, let the ${productName()} team know.`;
  }
}

export async function api<T>(path: string, init?: RequestInit): Promise<T> {
  const resp = await fetch(path, {
    ...init,
    headers: {
      Accept: 'application/json',
      ...(init?.headers ?? {}),
    },
  });
  if (!resp.ok) {
    let body: unknown = null;
    try {
      body = await resp.json();
    } catch {
      try {
        body = await resp.text();
      } catch {
        /* keep null */
      }
    }
    const detail =
      (body && typeof body === 'object' && 'detail' in body
        ? String((body as { detail: unknown }).detail)
        : null) ?? resp.statusText;
    throw new ApiError(resp.status, detail, body);
  }
  return (await resp.json()) as T;
}

export interface SearchMeta {
  id: string;
  sql: string;
  owner_sub: string;
  created_at: string;
  executed_sql: string;
  ordered: boolean;
  match_terms: string[];
  match_diagnoses: string[];
  sql_explanation: string;
  owui_chat_id: string;
}

export function listSearches(): Promise<SearchMeta[]> {
  return api<SearchMeta[]>('/api/searches');
}

export interface AppConfig {
  chatOrigin: string;
  productName: string;
}

export function getConfig(): Promise<AppConfig> {
  return api<AppConfig>('/api/config');
}

export interface RowsResponse {
  id: string;
  columns: string[];
  rows: Array<Record<string, unknown>>;
  total: number;
  truncated: boolean;
}

export function getSearch(searchId: string): Promise<SearchMeta> {
  return api<SearchMeta>(`/api/searches/${encodeURIComponent(searchId)}`);
}

// Raw Trino stats for an in-flight query; `{}` when none is running.
export interface QueryProgress {
  state?: string;
  queued?: boolean;
  scheduled?: boolean;
  totalSplits?: number;
  completedSplits?: number;
  processedRows?: number;
  processedBytes?: number;
  fetchedRows?: number;
  // Set once the query has returned, so these are the final totals.
  done?: boolean;
}

// One id per query attempt, so a retry cannot read the stats of the attempt it
// replaced, and two tabs on the same search stay independent.
export function newProgressId(): string {
  return typeof crypto.randomUUID === 'function'
    ? crypto.randomUUID()
    : `${Date.now()}-${Math.random().toString(36).slice(2)}`;
}

export function getSearchProgress(searchId: string, progressId: string): Promise<QueryProgress> {
  return api<QueryProgress>(
    `/api/searches/${encodeURIComponent(searchId)}/progress?progress_id=${encodeURIComponent(progressId)}`,
  );
}

export function getPlotProgress(plotId: string, progressId: string): Promise<QueryProgress> {
  return api<QueryProgress>(
    `/api/plots/${encodeURIComponent(plotId)}/progress?progress_id=${encodeURIComponent(progressId)}`,
  );
}

// Backend-declared, role-filtered toolbar actions - see
// scout_report_viewer.actions.ActionDescriptor for what each
// action_type does.
export interface ActionDescriptor {
  id: string;
  title: string;
  weight: number;
  action_type: 'open-url' | 'client' | 'backend-call';
  url: string | null;
  required_role: string | null;
  client_handler: string | null;
}

export function listSearchActions(searchId: string): Promise<ActionDescriptor[]> {
  return api<ActionDescriptor[]>(`/api/searches/${encodeURIComponent(searchId)}/actions`);
}

export interface ActionInvokeResult {
  url: string;
  // Submitted ids missing from the cohort the server resolved, so not sent.
  dropped_report_count: number;
}

// visibleReportIds narrows the invoke to the caller's currently
// client-side-filtered rows (the same set downloadCsv already exports),
// so a filtered view and a backend-call action agree on what "these
// studies" means - see routes/searches.py's invoke_search_action.
// Omit (or pass undefined) for the full, unfiltered search. `filters` is the
// readable text of the filters behind visibleReportIds, passed on to the app.
export function invokeSearchAction(
  searchId: string,
  actionId: string,
  progressId: string,
  visibleReportIds?: string[],
  filters?: string[],
): Promise<ActionInvokeResult> {
  return api<ActionInvokeResult>(
    `/api/searches/${encodeURIComponent(searchId)}/actions/${encodeURIComponent(actionId)}/invoke?progress_id=${encodeURIComponent(progressId)}`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        visible_report_ids: visibleReportIds ?? null,
        filters: filters ?? null,
      }),
    },
  );
}

export const EV_CATEGORIES = ['text_and_code', 'text', 'diagnosis_code', 'unknown'] as const;

export type EvCategory = (typeof EV_CATEGORIES)[number];

// An empty ev_source is as unexplained as a missing one.
export function evidenceCategory(row: Record<string, unknown>): EvCategory {
  const s = String(row['ev_source'] ?? '').trim();
  return (EV_CATEGORIES as readonly string[]).includes(s) ? (s as EvCategory) : 'unknown';
}

// Collapsed so a phrase wrapped across report lines matches one tally.
export function collapse(v: unknown): string {
  return String(v ?? '')
    .replace(/\s+/g, ' ')
    .trim();
}

export interface FilterState {
  patient_age?: { min?: string; max?: string };
  message_dt?: { min?: string; max?: string };
  sex?: string[];
  modality?: string[];
  service_name?: string;
  epic_mrn?: string;
  patient_mpi?: string;
  accession_number?: string;
  sending_facility?: string;
  ev_source?: EvCategory[];
  ev_has_negative?: boolean;
  /** Exact, not substring, so a click from the stats panel selects its own tally. */
  ev_positive_span?: string;
  ev_negative_span?: string;
  /** Filters on the columns the search's SQL added, keyed by column name. */
  columns?: Record<string, ColumnFilter>;
}

export type ColumnFilter =
  | { kind: 'range'; min?: string; max?: string }
  | { kind: 'date'; min?: string; max?: string }
  | { kind: 'values'; values?: string[] }
  | { kind: 'text'; value?: string };

export function columnFilterActive(c: ColumnFilter): boolean {
  switch (c.kind) {
    case 'range':
    case 'date':
      return !!(c.min || c.max);
    case 'values':
      return !!c.values?.length;
    case 'text':
      return !!c.value?.trim();
  }
}

function activeColumnFilters(f: FilterState): Array<[string, ColumnFilter]> {
  return Object.entries(f.columns ?? {}).filter(([, c]) => columnFilterActive(c));
}

/** Drops column filters that were added but left empty. */
export function pruneColumnFilters(f: FilterState): FilterState {
  const active = activeColumnFilters(f);
  return { ...f, columns: active.length ? Object.fromEntries(active) : undefined };
}

/** Dialog filters only. The chip row shows its own, so counting them here
 *  would point at a dialog that cannot clear them. */
export function activeFilterCount(f: FilterState): number {
  let n = activeColumnFilters(f).length;
  if (f.patient_age && (f.patient_age.min || f.patient_age.max)) n++;
  if (f.message_dt && (f.message_dt.min || f.message_dt.max)) n++;
  if (f.sex && f.sex.length > 0) n++;
  if (f.modality && f.modality.length > 0) n++;
  if (f.service_name && f.service_name.length > 0) n++;
  if (f.epic_mrn && f.epic_mrn.length > 0) n++;
  if (f.patient_mpi && f.patient_mpi.length > 0) n++;
  if (f.accession_number && f.accession_number.length > 0) n++;
  if (f.sending_facility && f.sending_facility.length > 0) n++;
  return n;
}

/** Any filter at all, chips included, unlike the dialog-only badge count. */
export function anyFilterActive(f: FilterState): boolean {
  return (
    activeFilterCount(f) > 0 ||
    !!f.ev_source?.length ||
    f.ev_has_negative !== undefined ||
    !!f.ev_positive_span ||
    !!f.ev_negative_span
  );
}

export const EV_CATEGORY_LABEL: Record<EvCategory, string> = {
  text_and_code: 'text + diagnosis',
  text: 'report text',
  diagnosis_code: 'diagnosis',
  unknown: 'unexplained',
};

/** Dialog filters as readable text, one clause per filter. Typed values are
 *  JSON-quoted, so a quote inside one is escaped rather than ending it. */
export function filterClauses(filters: FilterState): string[] {
  const clauses: string[] = [];
  const range = (field: string, min?: string, max?: string) => {
    if (min && max) clauses.push(`${field} between ${min} and ${max}`);
    else if (min) clauses.push(`${field} >= ${min}`);
    else if (max) clauses.push(`${field} <= ${max}`);
  };
  range('patient_age', filters.patient_age?.min, filters.patient_age?.max);
  range('message_dt', filters.message_dt?.min, filters.message_dt?.max);
  if (filters.sex && filters.sex.length > 0) {
    clauses.push(`sex in (${filters.sex.join(', ')})`);
  }
  if (filters.modality && filters.modality.length > 0) {
    clauses.push(`modality in (${filters.modality.join(', ')})`);
  }
  for (const field of [
    'service_name',
    'epic_mrn',
    'patient_mpi',
    'accession_number',
    'sending_facility',
  ] as const) {
    const value = filters[field]?.trim();
    if (value) clauses.push(`${field} contains ${JSON.stringify(value)}`);
  }
  for (const [field, c] of activeColumnFilters(filters)) {
    if (c.kind === 'range' || c.kind === 'date') range(field, c.min, c.max);
    else if (c.kind === 'values') {
      clauses.push(`${field} in (${(c.values ?? []).map((v) => JSON.stringify(v)).join(', ')})`);
    } else clauses.push(`${field} contains ${JSON.stringify(c.value?.trim())}`);
  }
  return clauses;
}

/** Evidence chip filters as readable text, one clause per filter, phrases
 *  JSON-quoted. */
export function evidenceFilterClauses(f: FilterState): string[] {
  const clauses: string[] = [];
  if (f.ev_source && f.ev_source.length > 0) {
    clauses.push(`matched on (${f.ev_source.map((c) => EV_CATEGORY_LABEL[c]).join(', ')})`);
  }
  if (f.ev_has_negative !== undefined) {
    clauses.push(f.ev_has_negative ? 'has a negated phrase' : 'has no negated phrase');
  }
  if (f.ev_positive_span) clauses.push(`matched phrase is ${JSON.stringify(f.ev_positive_span)}`);
  if (f.ev_negative_span) clauses.push(`negated phrase is ${JSON.stringify(f.ev_negative_span)}`);
  return clauses;
}

export interface ReportDetail {
  source_file: string | null;
  message_control_id: string | null;
  accession_number: string | null;
  epic_mrn: string | null;
  resolved_epic_mrn: string | null;
  mpi: string | null;
  resolved_mpi: string | null;
  message_dt: string | null;
  modality: string | null;
  service_name: string | null;
  sending_facility: string | null;
  diagnostic_service_id: string | null;
  patient_age: number | null;
  sex: string | null;
  race: string | null;
  ethnic_group: string | null;
  birth_date: string | null;
  requested_dt: string | null;
  observation_dt: string | null;
  observation_end_dt: string | null;
  results_report_status_change_dt: string | null;
  report_status: string | null;
  study_instance_uid: string | null;
  principal_result_interpreter: unknown;
  assistant_result_interpreter: unknown;
  technician: unknown;
  report_text: string | null;
  report_section_impression: string | null;
  report_section_findings: string | null;
  report_section_addendum: string | null;
  diagnoses: Array<Record<string, unknown>> | null;
  highlights?: Highlight[];
}

// Shares /api/reports/read with the OWUI scout_get_reports tool.
// Row visibility is enforced by OPA at Trino; no app-side cohort check.
export type Highlight = {
  field: string;
  start: number;
  end: number;
  polarity: 'positive' | 'negative';
};

export async function getReport(
  reportId: string,
  idColumn: string,
  searchId?: string,
): Promise<ReportDetail> {
  const resp = await api<{
    columns: string[];
    rows: Array<Record<string, unknown>>;
    highlights?: Highlight[][];
  }>('/api/reports/read', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ ids: [reportId], id_column: idColumn, search_id: searchId }),
  });
  const row = resp.rows[0] ?? {};
  // Offsets index the text in this same response, so they cannot drift.
  row.highlights = resp.highlights?.[0] ?? [];
  // reports_latest exposes the lake file path as `primary_report_identifier`;
  // the frontend refers to it as `source_file`.
  if (row.primary_report_identifier !== undefined && row.source_file === undefined) {
    row.source_file = row.primary_report_identifier;
  }
  return row as unknown as ReportDetail;
}

// The whole cohort in one request (lean columns, capped server-side); the SPA
// sorts/filters/paginates it client-side. Report text loads per-row on expand.
export function getSearchRows(
  searchId: string,
  progressId: string,
  signal?: AbortSignal,
): Promise<RowsResponse> {
  return api<RowsResponse>(
    `/api/searches/${encodeURIComponent(searchId)}/rows?progress_id=${encodeURIComponent(progressId)}`,
    { signal },
  );
}

export type PlotDetail = {
  id: string;
  spec: Record<string, unknown>;
  rows: Array<Record<string, unknown>>;
  sql: string;
  sql_explanation: string;
  truncated: boolean;
};

export function getPlotMeta(plotId: string): Promise<PlotMeta> {
  return api<PlotMeta>(`/api/plots/${encodeURIComponent(plotId)}/meta`);
}

export function getPlot(
  plotId: string,
  progressId: string,
  signal?: AbortSignal,
): Promise<PlotDetail> {
  return api<PlotDetail>(
    `/api/plots/${encodeURIComponent(plotId)}?progress_id=${encodeURIComponent(progressId)}`,
    { signal },
  );
}

export interface PlotMeta {
  id: string;
  sql: string;
  owner_sub: string;
  created_at: string;
  sql_explanation: string;
  owui_chat_id: string;
}

export function listPlots(): Promise<PlotMeta[]> {
  return api<PlotMeta[]>('/api/plots');
}

// `YYYY-MM-DD` of a date as the table shows it: the UTC day of an ISO
// timestamp (fmtDate's rule, so an offset moves it), a bare ISO date as
// written, otherwise the UTC day of a date the SQL formatted (`11/06/2026`).
function reportDay(raw: unknown): string | null {
  if (typeof raw !== 'string' || raw === '') return null;
  if (ISO_DATEISH.test(raw) && raw.length === 10) return raw;
  const t = toTimestamp(raw);
  if (t !== undefined) return new Date(t).toISOString().slice(0, 10);
  return ISO_DATEISH.test(raw) ? raw.slice(0, 10) : null;
}

// A value with nothing to compare, like a blank against a range, never matches.
// Text matches the cell as displayed, so arrays and structs match their JSON.
function columnMatcher(c: ColumnFilter): (v: unknown) => boolean {
  switch (c.kind) {
    case 'range': {
      const min = c.min ? Number(c.min) : null;
      const max = c.max ? Number(c.max) : null;
      return (v) => {
        const n = toNumber(v);
        return n !== undefined && (min === null || n >= min) && (max === null || n <= max);
      };
    }
    case 'date':
      return (v) => {
        const d = reportDay(v);
        return d !== null && (!c.min || d >= c.min) && (!c.max || d <= c.max);
      };
    case 'values': {
      const set = new Set(c.values);
      return (v) => v != null && set.has(String(v));
    }
    case 'text': {
      const q = (c.value ?? '').trim().toLowerCase();
      return (v) => {
        const s = v == null ? '' : typeof v === 'object' ? JSON.stringify(v) : String(v);
        return s.toLowerCase().includes(q);
      };
    }
  }
}

// Filters the in-memory cohort: text = case-insensitive substring, multi =
// membership, range = inclusive (message_dt compared by calendar day).
export function filterRows(
  rows: Array<Record<string, unknown>>,
  f: FilterState,
): Array<Record<string, unknown>> {
  const svc = f.service_name?.trim().toLowerCase() || null;
  const mrn = f.epic_mrn?.trim().toLowerCase() || null;
  const pmpi = f.patient_mpi?.trim().toLowerCase() || null;
  const acc = f.accession_number?.trim().toLowerCase() || null;
  const fac = f.sending_facility?.trim().toLowerCase() || null;
  const sexSet = f.sex && f.sex.length ? new Set(f.sex) : null;
  const modSet = f.modality && f.modality.length ? new Set(f.modality) : null;
  const ageMin = f.patient_age?.min ? Number(f.patient_age.min) : null;
  const ageMax = f.patient_age?.max ? Number(f.patient_age.max) : null;
  const dtMin = f.message_dt?.min || null;
  const dtMax = f.message_dt?.max || null;
  const evSet = f.ev_source && f.ev_source.length ? new Set<string>(f.ev_source) : null;
  const posSpan = f.ev_positive_span?.toLowerCase() ?? null;
  const negSpan = f.ev_negative_span?.toLowerCase() ?? null;
  const columnTests = activeColumnFilters(f).map(
    ([field, c]) => [field, columnMatcher(c)] as const,
  );

  const has = (v: unknown, q: string) =>
    String(v ?? '')
      .toLowerCase()
      .includes(q);
  return rows.filter((r) => {
    for (const [field, test] of columnTests) if (!test(r[field])) return false;
    if (svc && !has(r.service_name, svc)) return false;
    if (mrn && !has(r.epic_mrn, mrn)) return false;
    if (pmpi && !has(r.patient_mpi, pmpi)) return false;
    if (acc && !has(r.accession_number, acc)) return false;
    if (fac && !has(r.sending_facility, fac)) return false;
    if (sexSet && !sexSet.has(String(r.sex))) return false;
    if (modSet && !modSet.has(String(r.modality))) return false;
    if (evSet && !evSet.has(evidenceCategory(r))) return false;
    if (posSpan !== null && collapse(r.ev_positive_span).toLowerCase() !== posSpan) return false;
    if (negSpan !== null && collapse(r.ev_negative_span).toLowerCase() !== negSpan) return false;
    if (f.ev_has_negative !== undefined) {
      if ((collapse(r.ev_negative_span) !== '') !== f.ev_has_negative) return false;
    }
    if (ageMin !== null || ageMax !== null) {
      const raw = r.patient_age;
      if (raw == null || raw === '') return false;
      const a = Number(raw);
      if (!Number.isFinite(a)) return false;
      if (ageMin !== null && a < ageMin) return false;
      if (ageMax !== null && a > ageMax) return false;
    }
    if (dtMin || dtMax) {
      const d = reportDay(r.message_dt);
      if (d === null) return false; // no date can't match a range
      if (dtMin && d < dtMin) return false;
      if (dtMax && d > dtMax) return false;
    }
    return true;
  });
}

// CSV cell with a spreadsheet formula-injection guard (mirrors the server
// export): wrap in quotes, escape embedded quotes, and prefix a leading
// =/+/-/@ or control char with a single quote so it isn't evaluated.
// Arrays, maps and ROWs are JSON, matching the table's fmtCell.
function csvCell(v: unknown): string {
  let s = v == null ? '' : typeof v === 'object' ? JSON.stringify(v) : String(v);
  if (/^[=+\-@\t\r]/.test(s)) s = `'${s}`;
  return `"${s.replace(/"/g, '""')}"`;
}

export function rowsToCsv(columns: string[], rows: Array<Record<string, unknown>>): string {
  const header = columns.map(csvCell).join(',');
  const body = rows.map((r) => columns.map((c) => csvCell(r[c])).join(',')).join('\r\n');
  return body ? `${header}\r\n${body}` : header;
}

// Builds and downloads the CSV entirely client-side from the in-memory rows -
// no server round-trip. Caller passes the current filtered+sorted set.
export function downloadCsv(
  filename: string,
  columns: string[],
  rows: Array<Record<string, unknown>>,
): void {
  const blob = new Blob([rowsToCsv(columns, rows)], { type: 'text/csv;charset=utf-8;' });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}
