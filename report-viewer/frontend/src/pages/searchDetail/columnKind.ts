// The search SQL projects whatever it likes, so columns are typed by sniffing
// values rather than from a static list.

import { toNumber, toTimestamp } from '../../values';

export type ColumnKind = 'numeric' | 'categorical' | 'temporal' | 'identifier' | 'none';

// Identifiers: never summarized as a distribution, never a measure.
export const IDENTIFIER_FIELDS = new Set([
  'primary_report_identifier',
  'accession_number',
  'epic_mrn',
  'resolved_epic_mrn',
  'patient_mpi',
  'resolved_mpi',
  'study_instance_uid',
]);

const SAMPLE_SIZE = 200;

type Row = Record<string, unknown>;

function sampleValues(field: string, rows: Row[]): unknown[] {
  const out: unknown[] = [];
  for (const row of rows) {
    const v = row[field];
    if (v == null || v === '') continue;
    out.push(v);
    if (out.length >= SAMPLE_SIZE) break;
  }
  return out;
}

/** `isDate` comes from the table's column config; everything else is inferred. */
export function columnKind(field: string, rows: Row[], isDate = false): ColumnKind {
  const sample = sampleValues(field, rows);

  // Arrays and structs have no scalar axis, so they render as none instead
  // of stringified objects.
  if (sample.some((v) => typeof v === 'object')) return 'none';

  if (IDENTIFIER_FIELDS.has(field)) return 'identifier';
  if (isDate) return 'temporal';
  if (sample.length === 0) return 'none';

  if (sample.every((v) => toNumber(v) !== undefined)) return 'numeric';
  if (sample.every((v) => toTimestamp(v) !== undefined)) return 'temporal';
  return 'categorical';
}

const MAX_FILTER_OPTIONS = 12;

export interface ColumnFilterSpec {
  field: string;
  kind: 'range' | 'date' | 'values' | 'text';
  /** Distinct values, for a `values` filter. */
  options?: string[];
}

/** A range for numbers and dates, checkboxes for a short list of values, and
 *  a substring match for everything else. */
export function columnFilterSpec(field: string, rows: Row[]): ColumnFilterSpec {
  const kind = columnKind(field, rows);
  if (kind === 'numeric') return { field, kind: 'range' };
  if (kind === 'temporal') return { field, kind: 'date' };
  if (kind === 'categorical') {
    const seen = new Set<string>();
    for (const row of rows) {
      const v = row[field];
      if (v == null || v === '') continue;
      if (typeof v === 'object') return { field, kind: 'text' };
      seen.add(String(v));
      if (seen.size > MAX_FILTER_OPTIONS) return { field, kind: 'text' };
    }
    return { field, kind: 'values', options: Array.from(seen).sort() };
  }
  return { field, kind: 'text' };
}
