/* Small charts in the app's tokens: thin marks with a 2px surface gap, a readout on hover and
   focus for every mark, and figures printed beside the marks so nothing hides in a tooltip. */
import { useState } from 'react';
import type { ReactNode } from 'react';
import { fmt, parseDate } from './format';
import type { Facet, ModalityCounts, Session } from './types';

/** XNAT's session types, in the order every chart draws them. */
export const KINDS = [
  { label: 'MR', color: 'var(--c-mr)' },
  { label: 'CT', color: 'var(--c-ct)' },
  { label: 'PET', color: 'var(--c-pet)' },
  { label: 'Other', color: 'var(--c-other)' },
] as const;

/** A modality's mark color: MR, CT and PET have their own, every other modality shares Other's. */
export const modColor = (m: string) =>
  m === 'MR'
    ? KINDS[0].color
    : m === 'CT'
      ? KINDS[1].color
      : m === 'PT' || m === 'PET'
        ? KINDS[2].color
        : KINDS[3].color;

/** MR, CT, PET and the rest, out of a total that covers every session counted. */
export function splitCounts(c: ModalityCounts) {
  const known = c.MR + c.CT + c.PET;
  const total = Math.max(c.total || 0, known + (c.other || 0));
  return { total, parts: [c.MR, c.CT, c.PET, total - known] };
}

const share = (n: number, total: number) =>
  !total ? '' : n / total < 0.01 && n > 0 ? '<1%' : `${Math.round((100 * n) / total)}%`;

function Tip({ at, children }: { at: number; children: ReactNode }) {
  return (
    <span className="tip" style={{ left: `${Math.min(90, Math.max(10, at))}%` }}>
      {children}
    </span>
  );
}

const TipLine = ({
  color,
  value,
  label,
}: {
  color?: string;
  value: ReactNode;
  label: ReactNode;
}) => (
  <span className="tip-l">
    {color && <i className="tip-key" style={{ background: color }} />}
    <b className="num">{value}</b>
    <span>{label}</span>
  </span>
);

export const TypeLegend = () => (
  <span className="legend" aria-hidden="true">
    {KINDS.map((k) => (
      <span key={k.label}>
        <i style={{ background: k.color }} />
        {k.label}
      </span>
    ))}
  </span>
);

/** One project's sessions split by type: a thin bar the width of its own total. */
export function TypeBar({ counts }: { counts: ModalityCounts }) {
  const [on, setOn] = useState<number | null>(null);
  const { total, parts } = splitCounts(counts);
  const said = KINDS.map((k, i) => `${k.label} ${fmt.num(parts[i])}`).join(', ');
  const center = (i: number) =>
    total ? ((parts.slice(0, i).reduce((a, b) => a + b, 0) + parts[i] / 2) / total) * 100 : 50;
  if (!total) return <span className="tbar tbar-none" aria-label="No sessions" />;
  return (
    <span
      className="tbar"
      tabIndex={0}
      role="img"
      aria-label={`${fmt.plural(total, 'session')}: ${said}`}
      onFocus={() => setOn(-1)}
      onBlur={() => setOn(null)}
      onPointerLeave={() => setOn(null)}
    >
      {parts.map(
        (n, i) =>
          n > 0 && (
            <span
              key={i}
              className={`tbar-s${on === i ? ' on' : ''}`}
              style={{ flexGrow: n }}
              onPointerEnter={() => setOn(i)}
            >
              <i style={{ background: KINDS[i].color }} />
            </span>
          ),
      )}
      {on !== null && (
        <Tip at={on < 0 ? 50 : center(on)}>
          {(on < 0 ? KINDS.map((_, i) => i).filter((i) => parts[i]) : [on]).map((i) => (
            <TipLine
              key={i}
              color={KINDS[i].color}
              value={fmt.num(parts[i])}
              label={`${KINDS[i].label} · ${share(parts[i], total)}`}
            />
          ))}
        </Tip>
      )}
    </span>
  );
}

export interface Meter {
  key: string;
  label: ReactNode;
  title?: string;
  value: number;
  color?: string;
  on?: boolean;
}

/** Ranked bars on one baseline, each with its figure; buttons when ``onPick`` is given. */
export function Meters({
  items,
  total,
  onPick,
  label,
  stack,
}: {
  items: Meter[];
  total?: number;
  onPick?: (key: string) => void;
  label: string;
  /** Narrow: each bar under its name. */
  stack?: boolean;
}) {
  const max = Math.max(1, ...items.map((i) => i.value));
  return (
    <div
      className={`meters${stack ? ' stack' : ''}`}
      role={onPick ? 'group' : 'list'}
      aria-label={label}
    >
      {items.map((it) => {
        const body = (
          <>
            <span className="meter-l trunc" title={it.title}>
              {it.label}
            </span>
            <span className="meter-t" aria-hidden="true">
              <i
                style={{
                  width: `${Math.max(it.value ? 1.5 : 0, (it.value / max) * 100)}%`,
                  background: it.color,
                }}
              />
            </span>
            <span className="meter-n num">
              {fmt.num(it.value)}
              {total ? <small>{share(it.value, total)}</small> : null}
            </span>
          </>
        );
        return onPick ? (
          <button
            key={it.key}
            className={`meter${it.on ? ' on' : ''}`}
            aria-pressed={!!it.on}
            onClick={() => onPick(it.key)}
          >
            {body}
          </button>
        ) : (
          <div key={it.key} className="meter" role="listitem">
            {body}
          </div>
        );
      })}
    </div>
  );
}

const YEARS_SHOWN = 30;

/** Sessions per exam year as columns, every year between the first and last drawn. */
export function Years({
  facets,
  selected,
  onPick,
  height = 96,
  ticks = 8,
  label,
}: {
  facets: Facet[];
  selected?: (year: string) => boolean;
  onPick?: (year: string) => void;
  height?: number;
  /** About how many years to name along the axis, counting back from the latest. */
  ticks?: number;
  label: string;
}) {
  const [on, setOn] = useState<number | null>(null);
  const counts = new Map(
    facets.filter((f) => /^\d{4}$/.test(f.value)).map((f) => [+f.value, f.count]),
  );
  if (!counts.size) return null;
  const hi = Math.max(...counts.keys());
  const lo = Math.max(Math.min(...counts.keys()), hi - YEARS_SHOWN + 1);
  const years = Array.from({ length: hi - lo + 1 }, (_, i) => lo + i);
  const earlier = [...counts].filter(([y]) => y < lo).reduce((a, [, n]) => a + n, 0);
  const max = Math.max(1, ...years.map((y) => counts.get(y) || 0));
  const peak = years.find((y) => counts.get(y) === max);
  const marked = !!selected && years.some((y) => selected(String(y)));
  const plot = height - 20;
  const every = Math.ceil(years.length / ticks);
  return (
    <div className="cols" role="group" aria-label={label} onPointerLeave={() => setOn(null)}>
      <div className="cols-plot" style={{ height: plot }}>
        {years.map((y, i) => {
          const n = counts.get(y) || 0;
          const dim = marked && !selected!(String(y));
          const bar = (
            <>
              <i
                style={{
                  height: n ? Math.max(2, (n / max) * (plot - 16)) : 0,
                  background: dim ? 'var(--c-dim)' : 'var(--c-one)',
                }}
              />
              {y === peak && <b className="col-peak num">{fmt.num(n)}</b>}
            </>
          );
          const hover = {
            onPointerEnter: () => setOn(i),
            onFocus: () => setOn(i),
            onBlur: () => setOn(null),
          };
          return onPick ? (
            <button
              key={y}
              className="col"
              aria-label={`${y}: ${fmt.plural(n, 'session')}`}
              aria-pressed={!!selected?.(String(y))}
              disabled={!n}
              onClick={() => onPick(String(y))}
              {...hover}
            >
              {bar}
            </button>
          ) : (
            <span
              key={y}
              className="col"
              tabIndex={0}
              role="img"
              aria-label={`${y}: ${fmt.plural(n, 'session')}`}
              {...hover}
            >
              {bar}
            </span>
          );
        })}
        {on !== null && (
          <Tip at={((on + 0.5) / years.length) * 100}>
            <TipLine
              value={fmt.num(counts.get(years[on]) || 0)}
              label={`${counts.get(years[on]) === 1 ? 'session' : 'sessions'} in ${years[on]}`}
            />
          </Tip>
        )}
      </div>
      <div className="cols-x num" aria-hidden="true">
        {years.map((y, i) => (
          <span key={y}>{(years.length - 1 - i) % every === 0 ? y : ''}</span>
        ))}
      </div>
      {earlier > 0 && (
        <p className="cols-note muted">{`${fmt.plural(earlier, 'session')} before ${lo}`}</p>
      )}
    </div>
  );
}

/** A subject's sessions along their years, one mark per exam date. */
export function Timeline({
  sessions,
  current,
  onOpen,
}: {
  sessions: Session[];
  current?: string;
  onOpen: (s: Session) => void;
}) {
  const [on, setOn] = useState<string | null>(null);
  const dated = sessions
    .map((s) => ({ s, t: parseDate(s.date) }))
    .filter((x): x is { s: Session; t: Date } => !!x.t)
    .sort((a, b) => a.t.getTime() - b.t.getTime());
  if (!dated.length) return null;
  const y0 = dated[0].t.getFullYear();
  const y1 = dated[dated.length - 1].t.getFullYear();
  const start = new Date(y0, 0, 1).getTime();
  const end = new Date(y1 + 1, 0, 1).getTime();
  const x = (t: number) => ((t - start) / (end - start)) * 100;
  const step = y1 - y0 > 11 ? Math.ceil((y1 - y0 + 1) / 8) : 1;
  const ticks = Array.from({ length: y1 - y0 + 1 }, (_, i) => y0 + i);
  const kinds = [...new Set(dated.map(({ s }) => modColor(s.modality)))];
  const hit = dated.find(({ s }) => s.id === on);
  const note = (s: Session) => s.type || s.label;
  return (
    <div className="dates">
      <div className="dates-plot" onPointerLeave={() => setOn(null)}>
        <span className="dates-axis" aria-hidden="true" />
        {ticks.map((y) => (
          <span
            key={y}
            className="dates-tick"
            style={{ left: `${x(new Date(y, 0, 1).getTime())}%` }}
            aria-hidden="true"
          >
            {(y - y0) % step === 0 && <span className="dates-year num">{y}</span>}
          </span>
        ))}
        {dated.map(({ s, t }) => (
          <button
            key={s.id}
            className={`dates-dot${s.id === current ? ' on' : ''}`}
            style={{ left: `${x(t.getTime())}%`, ['--dot' as string]: modColor(s.modality) }}
            aria-label={`${fmt.date(s.date)}, ${s.modality || 'no modality'}${note(s) ? ', ' + note(s) : ''}`}
            onPointerEnter={() => setOn(s.id)}
            onFocus={() => setOn(s.id)}
            onBlur={() => setOn(null)}
            onClick={() => onOpen(s)}
          >
            <i />
          </button>
        ))}
        {hit && (
          <Tip at={x(hit.t.getTime())}>
            <TipLine
              color={modColor(hit.s.modality)}
              value={fmt.date(hit.s.date)}
              label={[hit.s.modality, note(hit.s)].filter(Boolean).join(' · ')}
            />
          </Tip>
        )}
      </div>
      {kinds.length > 1 && (
        <span className="legend" aria-hidden="true">
          {KINDS.filter((k) => kinds.includes(k.color)).map((k) => (
            <span key={k.label}>
              <i className="round" style={{ background: k.color }} />
              {k.label}
            </span>
          ))}
        </span>
      )}
    </div>
  );
}
