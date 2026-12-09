import { useCallback, useMemo, useState, type CSSProperties, type ReactNode } from 'react';
import {
  activeFilterCount,
  pruneColumnFilters,
  type ColumnFilter,
  type FilterState,
} from '../../api/client';
import { Modal } from '../../Modal';
import type { ColumnFilterSpec } from './columnKind';
import { fmtHeader } from './format';
import { paginationBtn } from './styles';

const SEX_OPTIONS = ['M', 'F', 'U'] as const;

export function FiltersModal(props: {
  initial: FilterState;
  availableColumns: string[];
  modalityOptions?: string[];
  extraColumns?: ColumnFilterSpec[];
  onApply: (next: FilterState) => void;
  onRefineInChat: (next: FilterState) => void;
  onClose: () => void;
}) {
  const [staged, setStaged] = useState<FilterState>(props.initial);
  const [needFilters, setNeedFilters] = useState(false);
  const available = new Set(props.availableColumns);
  const has = (col: string) => available.has(col);

  // Modalities present in the cohort; union with the selection so a checked value can't vanish.
  const modalityChoices = useMemo<string[]>(() => {
    const base = props.modalityOptions ?? [];
    return Array.from(new Set([...base, ...(staged.modality ?? [])])).sort();
  }, [props.modalityOptions, staged.modality]);

  const setAgeBound = (which: 'min' | 'max', value: string) =>
    setStaged((s) => ({
      ...s,
      patient_age: { ...s.patient_age, [which]: value || undefined },
    }));
  const setDateBound = (which: 'min' | 'max', value: string) =>
    setStaged((s) => ({
      ...s,
      message_dt: { ...s.message_dt, [which]: value || undefined },
    }));
  const toggleEnum = (col: 'sex' | 'modality', value: string) =>
    setStaged((s) => {
      const cur = new Set(s[col] ?? []);
      if (cur.has(value)) cur.delete(value);
      else cur.add(value);
      const next = Array.from(cur);
      return { ...s, [col]: next.length > 0 ? next : undefined };
    });
  const setStringField = (
    col: 'service_name' | 'epic_mrn' | 'patient_mpi' | 'accession_number' | 'sending_facility',
    value: string,
  ) => setStaged((s) => ({ ...s, [col]: value || undefined }));

  const specs = new Map((props.extraColumns ?? []).map((s) => [s.field, s]));
  const added = Object.keys(staged.columns ?? {}).filter((f) => specs.has(f));
  const addable = (props.extraColumns ?? []).filter((s) => !staged.columns?.[s.field]);
  const setColumn = (field: string, next: ColumnFilter | undefined) =>
    setStaged((s) => {
      const columns = { ...s.columns };
      if (next) columns[field] = next;
      else delete columns[field];
      return { ...s, columns: Object.keys(columns).length ? columns : undefined };
    });

  return (
    <Modal
      onClose={props.onClose}
      ariaLabel="Filter rows"
      minWidth={420}
      maxWidth={560}
      maxHeight="calc(100vh - 32px)"
      showClose
    >
      <div style={{ fontSize: '0.85rem' }}>
        <h3 style={{ margin: '0 2rem 0.5rem 0', fontSize: '1rem' }}>Filter rows</h3>

        {has('patient_age') && (
          <FieldRow label="Age">
            <RangeInputs
              min={staged.patient_age?.min ?? ''}
              max={staged.patient_age?.max ?? ''}
              inputType="number"
              placeholder={{ min: 'min', max: 'max' }}
              onChange={setAgeBound}
            />
          </FieldRow>
        )}

        {has('sex') && (
          <FieldRow label="Sex">
            <CheckboxRow
              options={SEX_OPTIONS as readonly string[]}
              selected={staged.sex ?? []}
              onToggle={(v) => toggleEnum('sex', v)}
            />
          </FieldRow>
        )}

        {has('modality') && modalityChoices.length > 0 && (
          <FieldRow label="Modality">
            <CheckboxRow
              options={modalityChoices}
              selected={staged.modality ?? []}
              onToggle={(v) => toggleEnum('modality', v)}
            />
          </FieldRow>
        )}

        {has('message_dt') && (
          <FieldRow label="Date">
            <RangeInputs
              min={staged.message_dt?.min ?? ''}
              max={staged.message_dt?.max ?? ''}
              inputType="date"
              placeholder={{ min: 'from', max: 'to' }}
              onChange={setDateBound}
            />
          </FieldRow>
        )}

        {has('service_name') && (
          <FieldRow label="Service">
            <TextInput
              value={staged.service_name ?? ''}
              onChange={(v) => setStringField('service_name', v)}
            />
          </FieldRow>
        )}

        {has('epic_mrn') && (
          <FieldRow label="Epic MRN">
            <TextInput
              value={staged.epic_mrn ?? ''}
              onChange={(v) => setStringField('epic_mrn', v)}
            />
          </FieldRow>
        )}

        {has('patient_mpi') && (
          <FieldRow label="Patient MPI">
            <TextInput
              value={staged.patient_mpi ?? ''}
              onChange={(v) => setStringField('patient_mpi', v)}
            />
          </FieldRow>
        )}

        {has('accession_number') && (
          <FieldRow label="Accession">
            <TextInput
              value={staged.accession_number ?? ''}
              onChange={(v) => setStringField('accession_number', v)}
            />
          </FieldRow>
        )}

        {has('sending_facility') && (
          <FieldRow label="Facility">
            <TextInput
              value={staged.sending_facility ?? ''}
              onChange={(v) => setStringField('sending_facility', v)}
            />
          </FieldRow>
        )}

        {added.map((field) => (
          <FieldRow
            key={field}
            label={fmtHeader(field)}
            title={field}
            onRemove={() => setColumn(field, undefined)}
          >
            <ColumnFilterInput
              filter={staged.columns![field]}
              options={specs.get(field)?.options ?? []}
              onChange={(next) => setColumn(field, next)}
            />
          </FieldRow>
        ))}

        {addable.length > 0 && (
          <FieldRow label="">
            <AddFilterPicker
              columns={addable}
              onPick={(spec) => setColumn(spec.field, { kind: spec.kind } as ColumnFilter)}
            />
          </FieldRow>
        )}

        <div style={{ marginTop: '0.5rem' }}>
          <div style={{ fontSize: '0.72rem', color: 'var(--rv-danger)', margin: '0 0 0.4rem' }}>
            {needFilters && activeFilterCount(staged) === 0
              ? 'Select at least one filter first.'
              : ' '}
          </div>
          <div style={{ display: 'flex', gap: '0.5rem', alignItems: 'center' }}>
            <button
              type="button"
              onClick={() => setStaged({})}
              className="scout-toolbar-btn"
              style={paginationBtn}
            >
              Reset
            </button>
            <span style={{ flex: 1 }} />
            <button
              type="button"
              onClick={props.onClose}
              className="scout-toolbar-btn"
              style={paginationBtn}
            >
              Cancel
            </button>
            <button
              type="button"
              onClick={() => {
                if (activeFilterCount(staged) === 0) setNeedFilters(true);
                else props.onRefineInChat(pruneColumnFilters(staged));
              }}
              className="scout-toolbar-btn"
              style={paginationBtn}
            >
              Filter in Chat
            </button>
            <button
              type="button"
              onClick={() => props.onApply(pruneColumnFilters(staged))}
              // Keeps paginationBtn's own border (a real outline against
              // the blue fill, not accent-on-accent) and only changes
              // border/brightness on hover - see .scout-toolbar-btn-accent.
              className="scout-toolbar-btn-accent"
              style={{
                ...paginationBtn,
                background: 'var(--rv-accent)',
                color: '#fff',
              }}
            >
              Apply
            </button>
          </div>
        </div>
      </div>
    </Modal>
  );
}

function FieldRow(props: {
  label: string;
  title?: string;
  onRemove?: () => void;
  children: ReactNode;
}) {
  return (
    <div
      style={{
        display: 'flex',
        alignItems: 'flex-start',
        gap: '0.75rem',
        padding: '0.2rem 0',
      }}
    >
      <div
        title={props.title}
        style={{
          width: 100,
          flexShrink: 0,
          color: 'var(--rv-muted)',
          fontWeight: 600,
          paddingTop: '0.25rem',
          overflow: 'hidden',
          textOverflow: 'ellipsis',
          whiteSpace: 'nowrap',
        }}
      >
        {props.label}
      </div>
      <div style={{ flex: 1, minWidth: 0 }}>{props.children}</div>
      {props.onRemove && (
        <button
          type="button"
          onClick={props.onRemove}
          aria-label={`Remove the ${props.label} filter`}
          title="Remove filter"
          className="scout-toolbar-btn"
          style={{ ...paginationBtn, padding: '0.2rem 0.45rem' }}
        >
          ×
        </button>
      )}
    </div>
  );
}

function AddFilterPicker(props: {
  columns: ColumnFilterSpec[];
  onPick: (spec: ColumnFilterSpec) => void;
}) {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState('');
  // Once, on open: the dialog body scrolls, so bring the whole list into view.
  const panelRef = useCallback((el: HTMLDivElement | null) => {
    if (!el) return;
    el.querySelector('input')?.focus({ preventScroll: true });
    el.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
  }, []);
  const q = query.trim().toLowerCase();
  const matches = q
    ? props.columns.filter(
        (s) => fmtHeader(s.field).toLowerCase().includes(q) || s.field.toLowerCase().includes(q),
      )
    : props.columns;
  const pick = (spec: ColumnFilterSpec) => {
    props.onPick(spec);
    setOpen(false);
    setQuery('');
  };

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '0.35rem' }}>
      <button
        type="button"
        aria-expanded={open}
        onClick={() => {
          setOpen((o) => !o);
          setQuery('');
        }}
        className="scout-toolbar-btn"
        style={{ ...paginationBtn, alignSelf: 'flex-start' }}
      >
        + Add additional filter
      </button>
      {open && (
        <div
          ref={panelRef}
          style={{
            border: '1px solid var(--rv-border)',
            borderRadius: 4,
            padding: '0.4rem',
            display: 'flex',
            flexDirection: 'column',
            gap: '0.3rem',
          }}
        >
          <input
            type="search"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter' && matches.length > 0) {
                e.preventDefault();
                pick(matches[0]);
              } else if (e.key === 'Escape') {
                // Closes the picker, not the whole dialog.
                e.stopPropagation();
                setOpen(false);
              }
            }}
            placeholder="Find a column"
            aria-label="Find a column"
            style={{
              fontSize: '0.8rem',
              padding: '0.25rem 0.4rem',
              border: '1px solid var(--rv-border)',
              borderRadius: 3,
              background: 'var(--rv-surface)',
              color: 'var(--rv-fg)',
            }}
          />
          <div style={{ maxHeight: 200, overflowY: 'auto' }}>
            {matches.map((s) => (
              <button
                key={s.field}
                type="button"
                title={s.field}
                onClick={() => pick(s)}
                className="scout-toolbar-btn"
                style={{
                  display: 'block',
                  width: '100%',
                  textAlign: 'left',
                  padding: '0.2rem 0.35rem',
                  border: 'none',
                  background: 'transparent',
                  color: 'var(--rv-fg)',
                  fontSize: '0.8rem',
                  whiteSpace: 'nowrap',
                  overflow: 'hidden',
                  textOverflow: 'ellipsis',
                }}
              >
                {fmtHeader(s.field)}
              </button>
            ))}
            {matches.length === 0 && (
              <div style={{ color: 'var(--rv-muted)', padding: '0.2rem 0.35rem' }}>
                No matching columns
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  );
}

function ColumnFilterInput(props: {
  filter: ColumnFilter;
  options: string[];
  onChange: (next: ColumnFilter) => void;
}) {
  const { filter, onChange } = props;
  switch (filter.kind) {
    case 'range':
    case 'date':
      return (
        <RangeInputs
          min={filter.min ?? ''}
          max={filter.max ?? ''}
          inputType={filter.kind === 'range' ? 'number' : 'date'}
          placeholder={
            filter.kind === 'range' ? { min: 'min', max: 'max' } : { min: 'from', max: 'to' }
          }
          onChange={(which, value) => onChange({ ...filter, [which]: value || undefined })}
        />
      );
    case 'values': {
      const selected = filter.values ?? [];
      // A checked value stays listed even if no loaded row has it anymore.
      const options = Array.from(new Set([...props.options, ...selected])).sort();
      return (
        <CheckboxRow
          options={options}
          selected={selected}
          onToggle={(v) =>
            onChange({
              kind: 'values',
              values: selected.includes(v) ? selected.filter((s) => s !== v) : [...selected, v],
            })
          }
        />
      );
    }
    case 'text':
      return (
        <TextInput
          value={filter.value ?? ''}
          onChange={(value) => onChange({ kind: 'text', value: value || undefined })}
        />
      );
  }
}

function RangeInputs(props: {
  min: string;
  max: string;
  inputType: 'number' | 'date';
  placeholder: { min: string; max: string };
  onChange: (which: 'min' | 'max', value: string) => void;
}) {
  const style: CSSProperties = {
    flex: 1,
    minWidth: 0,
    fontSize: '0.85rem',
    padding: '0.3rem 0.45rem',
    border: '1px solid var(--rv-border)',
    borderRadius: 3,
    boxSizing: 'border-box',
  };
  return (
    <div style={{ display: 'flex', alignItems: 'center', gap: '0.35rem' }}>
      <input
        type={props.inputType}
        value={props.min}
        onChange={(e) => props.onChange('min', e.target.value)}
        placeholder={props.placeholder.min}
        style={style}
      />
      <span style={{ color: 'var(--rv-muted)' }}>-</span>
      <input
        type={props.inputType}
        value={props.max}
        onChange={(e) => props.onChange('max', e.target.value)}
        placeholder={props.placeholder.max}
        style={style}
      />
    </div>
  );
}

function TextInput(props: { value: string; onChange: (value: string) => void }) {
  return (
    <input
      type="text"
      value={props.value}
      onChange={(e) => props.onChange(e.target.value)}
      placeholder="contains…"
      style={{
        width: '100%',
        fontSize: '0.85rem',
        padding: '0.3rem 0.45rem',
        border: '1px solid var(--rv-border)',
        borderRadius: 3,
        boxSizing: 'border-box',
      }}
    />
  );
}

function CheckboxRow(props: {
  options: readonly string[];
  selected: string[];
  onToggle: (value: string) => void;
}) {
  const set = new Set(props.selected);
  return (
    <div style={{ display: 'flex', flexWrap: 'wrap', gap: '0.4rem 0.75rem' }}>
      {props.options.map((opt) => (
        <label
          key={opt}
          style={{
            display: 'inline-flex',
            alignItems: 'center',
            gap: '0.25rem',
            cursor: 'pointer',
            whiteSpace: 'nowrap',
          }}
        >
          <input type="checkbox" checked={set.has(opt)} onChange={() => props.onToggle(opt)} />
          {opt}
        </label>
      ))}
    </div>
  );
}
