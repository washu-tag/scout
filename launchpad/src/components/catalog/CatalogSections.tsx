'use client';

import React, { useEffect, useRef, useState } from 'react';
import { HiArrowRight, HiChevronLeft, HiChevronRight, HiOutlineExclamation } from 'react-icons/hi';
import { DEFAULT_ICON, ICONS } from '@/lib/catalog/icons';
import { ChipBadge } from '@/components/catalog/ChipBadge';
import { ChipStage } from '@/components/catalog/ChipStage';
import { ChipAnchor } from '@/components/shell/ChipAnchor';
import { CODE_CHIP, CodeCardFooter, useCodeServerControl } from '@/components/shell/CodeServer';
import { TONES } from '@/lib/catalog/tones';
import type { RenderChip, RenderGroup, RenderModel } from '@/lib/catalog/types';

// Tailwind classes must be enumerable at build time: column counts resolve
// through these literal maps, never string interpolation (ADR 0034).
const CARD_COLS: Record<number, string> = {
  1: '',
  2: 'sm:grid-cols-2',
  3: 'md:grid-cols-3',
  4: 'sm:grid-cols-2 lg:grid-cols-4',
};

// Cards across a carousel before it scrolls, at CARD_COLS's breakpoints. Where one
// card would fill the width, part of the next one shows.
const CAROUSEL_COLS: Record<number, string> = {
  1: '[--across:1]',
  2: '[--across:1.15] sm:[--across:2]',
  3: '[--across:1.15] md:[--across:3]',
  4: '[--across:1.15] sm:[--across:2] lg:[--across:4]',
};

const TILE_COLS: Record<number, string> = {
  1: 'grid-cols-1',
  2: 'grid-cols-2',
  3: 'grid-cols-2 sm:grid-cols-3',
  4: 'grid-cols-2 sm:grid-cols-4',
};

const SURFACE = 'bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800';
const MUTED = 'text-slate-600 dark:text-slate-400';

export function ChipIcon({ chip, className }: { chip: RenderChip; className: string }) {
  if (chip.iconData) {
    // Data URIs render via <img> only — never inlined into the DOM — so
    // embedded SVG stays inert (ADR 0034).
    // eslint-disable-next-line @next/next/no-img-element
    return <img src={chip.iconData} alt="" className={`h-5 w-5 ${className}`} />;
  }
  const Icon = ICONS[chip.icon] ?? ICONS[DEFAULT_ICON];
  return <Icon className={className} />;
}

const ToneIcon = ({ chip, size }: { chip: RenderChip; size: string }) => {
  const tone = TONES[chip.tone];
  return (
    <span
      className={`flex flex-none items-center justify-center border ${size} ${tone.iconBg} ${tone.icon}`}
    >
      <ChipIcon chip={chip} className="text-lg" />
    </span>
  );
};

// Full-width groups get the large card; half-width groups a smaller one, or a wide one
// when their cards stack in a single column.
type CardSize = 'large' | 'wide' | 'small';

const CARD_SIZES: Record<
  CardSize,
  { body: string; shape: string; icon: string; title: string; text: string }
> = {
  large: {
    body: 'items-start gap-x-4 gap-y-3 p-5',
    shape: 'rounded-2xl shadow-sm',
    icon: 'w-[42px] h-[42px] rounded-xl',
    title: 'text-lg',
    text: 'text-sm',
  },
  wide: {
    body: 'items-center gap-x-4 gap-y-2.5 px-5 py-4',
    shape: 'rounded-[14px] shadow-sm',
    icon: 'w-10 h-10 rounded-xl',
    title: 'text-[17px]',
    text: 'text-sm',
  },
  small: {
    body: 'items-start gap-x-3 gap-y-2.5 p-4',
    shape: 'rounded-[14px]',
    icon: 'w-9 h-9 rounded-[10px]',
    title: 'text-[15px]',
    text: 'text-[13px]',
  },
};

const ChipCard = ({ chip, size }: { chip: RenderChip; size: CardSize }) => {
  const tone = TONES[chip.tone];
  const sizes = CARD_SIZES[size];
  const server = useCodeServerControl();
  if (chip.id === CODE_CHIP && server) {
    const soon = server.view?.phase === 'soon';
    return (
      <div
        className={`flex flex-col border bg-white transition-shadow duration-200 hover:shadow-md dark:bg-slate-900 ${tone.hoverShadow} ${sizes.shape} ${
          soon
            ? 'border-amber-200 dark:border-amber-900/60'
            : `border-slate-200 dark:border-slate-800 ${tone.hoverBorder}`
        }`}
      >
        <ChipAnchor
          chip={chip}
          className={`group relative flex flex-1 flex-wrap content-between no-underline ${sizes.body}`}
        >
          <ChipCardBody chip={chip} size={size} />
        </ChipAnchor>
        <CodeCardFooter control={server} />
      </div>
    );
  }
  return (
    <ChipAnchor
      chip={chip}
      className={`group relative flex flex-wrap content-between no-underline transition-all duration-200 hover:-translate-y-0.5 hover:shadow-md ${SURFACE} ${tone.hoverBorder} ${tone.hoverShadow} ${sizes.body} ${sizes.shape}`}
    >
      <ChipCardBody chip={chip} size={size} />
    </ChipAnchor>
  );
};

const ChipCardBody = ({ chip, size }: { chip: RenderChip; size: CardSize }) => {
  const tone = TONES[chip.tone];
  const large = size === 'large';
  const sizes = CARD_SIZES[size];
  return (
    <>
      <ToneIcon chip={chip} size={sizes.icon} />
      <span className="flex min-w-0 flex-1 flex-col gap-1">
        <span
          className={`inline-flex items-center gap-1.5 font-semibold tracking-tight text-slate-900 dark:text-slate-100 ${sizes.title}`}
        >
          {chip.title}
          {large && (
            <HiArrowRight
              className={`text-base ${tone.cta} transition-transform duration-200 group-hover:translate-x-1`}
            />
          )}
        </span>
        <span className={`leading-normal ${MUTED} ${sizes.text}`}>{chip.description}</span>
      </span>
      {chip.badge && (
        <span className="basis-full min-w-0">
          <ChipBadge chip={chip} />
        </span>
      )}
      <ChipStage stage={chip.stage} edge="right-3.5" />
    </>
  );
};

const ChipRow = ({ chip }: { chip: RenderChip }) => (
  <ChipAnchor
    chip={chip}
    className="group flex items-center gap-3.5 px-4 py-2.5 no-underline transition-colors duration-200 hover:bg-slate-50 dark:hover:bg-slate-800/60"
  >
    <ToneIcon chip={chip} size="w-[34px] h-[34px] rounded-[9px]" />
    <span className="flex flex-1 min-w-0 flex-col gap-0.5">
      <span className="flex flex-wrap items-center gap-x-2 gap-y-1">
        <span className="text-sm font-semibold text-slate-900 dark:text-slate-100">
          {chip.title}
        </span>
        <ChipStage stage={chip.stage} />
        <ChipBadge chip={chip} />
      </span>
      <span className={`text-[13px] ${MUTED}`}>{chip.description}</span>
    </span>
    <HiChevronRight
      className={`flex-none text-base ${MUTED} transition-transform duration-200 group-hover:translate-x-0.5`}
    />
  </ChipAnchor>
);

const ChipTile = ({ chip }: { chip: RenderChip }) => {
  const tone = TONES[chip.tone];
  return (
    <ChipAnchor
      chip={chip}
      title={chip.description}
      className={`relative flex flex-wrap items-center gap-x-2.5 gap-y-2 px-3 py-2.5 rounded-[14px] no-underline transition-all duration-200 hover:-translate-y-0.5 hover:shadow-md ${SURFACE} ${tone.hoverBorder} ${tone.hoverShadow}`}
    >
      <ToneIcon chip={chip} size="w-[34px] h-[34px] rounded-[9px]" />
      <span className="min-w-0 flex-1 text-[13px] font-semibold text-slate-900 dark:text-slate-100">
        {chip.title}
      </span>
      {chip.badge && (
        <span className="basis-full min-w-0">
          <ChipBadge chip={chip} />
        </span>
      )}
      <ChipStage stage={chip.stage} edge="right-2.5" />
    </ChipAnchor>
  );
};

const ScrollButton = ({ back, onClick }: { back: boolean; onClick: () => void }) => (
  <button
    type="button"
    onClick={onClick}
    aria-label={back ? 'Scroll left' : 'Scroll right'}
    className={`absolute top-1/2 z-10 hidden h-9 w-9 -translate-y-1/2 items-center justify-center rounded-full shadow-md sm:flex ${
      back ? '-left-3' : '-right-3'
    } ${SURFACE} text-slate-700 hover:text-slate-900 dark:text-slate-200 dark:hover:text-white`}
  >
    {back ? <HiChevronLeft className="text-lg" /> : <HiChevronRight className="text-lg" />}
  </button>
);

const ChipCarousel = ({ group, half }: { group: RenderGroup; half: boolean }) => {
  const scroller = useRef<HTMLDivElement>(null);
  const [edges, setEdges] = useState({ start: true, end: true });

  useEffect(() => {
    const element = scroller.current;
    if (!element) return;
    const measure = () => {
      const { scrollLeft, scrollWidth, clientWidth } = element;
      setEdges({ start: scrollLeft <= 1, end: scrollLeft + clientWidth >= scrollWidth - 1 });
    };
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(element);
    element.addEventListener('scroll', measure, { passive: true });
    return () => {
      observer.disconnect();
      element.removeEventListener('scroll', measure);
    };
  }, [group.chips.length]);

  const scrollBy = (direction: 1 | -1) => {
    const element = scroller.current;
    if (!element) return;
    const still = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    element.scrollBy({
      left: direction * element.clientWidth,
      behavior: still ? 'auto' : 'smooth',
    });
  };

  const gap = half ? '0.75rem' : '1rem';
  return (
    <div className="relative">
      <div
        ref={scroller}
        className={`-my-2 grid grid-flow-col snap-x snap-mandatory overflow-x-auto overscroll-x-contain py-2 [scrollbar-width:none] [&::-webkit-scrollbar]:hidden ${
          CAROUSEL_COLS[half ? Math.min(group.columns, 2) : group.columns] ?? CAROUSEL_COLS[1]
        }`}
        style={{
          gap,
          gridAutoColumns: `calc((100% - (var(--across) - 1) * ${gap}) / var(--across))`,
        }}
      >
        {group.chips.map((chip) => (
          <div key={`${chip.source}:${chip.id}`} className="grid snap-start">
            <ChipCard chip={chip} size={half ? 'small' : 'large'} />
          </div>
        ))}
      </div>
      {!edges.start && <ScrollButton back onClick={() => scrollBy(-1)} />}
      {!edges.end && <ScrollButton back={false} onClick={() => scrollBy(1)} />}
    </div>
  );
};

const GroupSection = ({ group, half }: { group: RenderGroup; half: boolean }) => (
  <section className="flex min-w-0 flex-col gap-4">
    <div className="flex flex-col gap-1.5">
      <div className="flex items-center gap-3">
        <h2 className="flex-none text-xl font-bold tracking-tight text-slate-900 dark:text-slate-100">
          {group.title}
        </h2>
        <span aria-hidden="true" className="h-px min-w-6 flex-1 bg-slate-300 dark:bg-slate-700" />
        {group.footerLink && (
          <ChipAnchor
            chip={group.footerLink.chip}
            className="inline-flex flex-none items-center gap-1.5 text-sm font-medium text-indigo-700 dark:text-indigo-300 hover:text-indigo-900 dark:hover:text-indigo-200 no-underline"
          >
            {group.footerLink.text}
            <HiArrowRight />
          </ChipAnchor>
        )}
      </div>
      {group.description && <p className={`m-0 text-[15px] ${MUTED}`}>{group.description}</p>}
    </div>

    {group.layout === 'cards' && (
      <div
        className={`grid grid-cols-1 ${half ? 'gap-3' : 'gap-4'} ${
          (half ? CARD_COLS[Math.min(group.columns, 2)] : CARD_COLS[group.columns]) ?? ''
        }`}
      >
        {group.chips.map((chip) => (
          <ChipCard
            key={`${chip.source}:${chip.id}`}
            chip={chip}
            size={!half ? 'large' : group.columns === 1 ? 'wide' : 'small'}
          />
        ))}
      </div>
    )}
    {group.layout === 'carousel' && <ChipCarousel group={group} half={half} />}
    {group.layout === 'rows' && (
      <div
        className={`flex flex-col overflow-hidden rounded-[14px] divide-y divide-slate-200 dark:divide-slate-800 ${SURFACE}`}
      >
        {group.chips.map((chip) => (
          <ChipRow key={`${chip.source}:${chip.id}`} chip={chip} />
        ))}
      </div>
    )}
    {group.layout === 'tiles' && (
      <div
        className={`grid gap-2.5 ${TILE_COLS[half ? group.columns : Math.min(group.columns * 2, 4)] ?? 'grid-cols-2'}`}
      >
        {group.chips.map((chip) => (
          <ChipTile key={`${chip.source}:${chip.id}`} chip={chip} />
        ))}
      </div>
    )}
  </section>
);

// Admin-only: the loader and validator report everything they skipped or
// coerced here, because the person who just shipped a broken chip is looking
// at the page, not at Loki.
const DiagnosticsPanel = ({ model }: { model: RenderModel }) => {
  if (model.diagnostics.length === 0) return null;
  return (
    <div className="bg-amber-50 dark:bg-amber-950/30 border border-amber-200 dark:border-amber-900/50 rounded-2xl p-4">
      <div className="flex items-center gap-2 mb-2 text-amber-700 dark:text-amber-400">
        <HiOutlineExclamation className="text-base flex-shrink-0" />
        <span className="text-xs font-semibold uppercase tracking-[0.18em]">
          {model.diagnostics.length} catalog{' '}
          {model.diagnostics.length === 1
            ? 'entry reported a problem'
            : 'entries reported problems'}
        </span>
      </div>
      <ul className="space-y-1">
        {model.diagnostics.map((diagnostic, index) => (
          <li key={index} className="text-xs text-amber-800 dark:text-amber-300 font-light">
            <span className="font-medium">
              {diagnostic.source}
              {diagnostic.subject ? ` · ${diagnostic.subject}` : ''}
            </span>
            {': '}
            {diagnostic.message}
          </li>
        ))}
      </ul>
    </div>
  );
};

// Renders one error boundary per group, so a renderer bug costs a single
// section — and says so in place, rather than leaving a silent gap. With
// validation upstream this should never trigger; it exists for the day it
// does.
class SectionBoundary extends React.Component<
  { title: string; children: React.ReactNode },
  { failed: boolean }
> {
  constructor(props: { title: string; children: React.ReactNode }) {
    super(props);
    this.state = { failed: false };
  }

  static getDerivedStateFromError() {
    return { failed: true };
  }

  componentDidCatch(error: unknown) {
    console.error('[catalog] section failed to render', error);
  }

  render() {
    if (this.state.failed) {
      return (
        <div className={`rounded-2xl p-8 text-center ${SURFACE}`}>
          <p className={`text-sm ${MUTED}`}>
            The “{this.props.title}” section failed to render. Details are in the browser console
            and the launchpad logs.
          </p>
        </div>
      );
    }
    return this.props.children;
  }
}

export default function CatalogSections({ model }: { model: RenderModel }) {
  if (model.rows.length === 0) {
    return (
      <div className="space-y-6">
        <div className={`rounded-2xl p-8 text-center ${SURFACE}`}>
          <p className={`text-sm ${MUTED}`}>No services are registered on this launchpad yet.</p>
        </div>
        <DiagnosticsPanel model={model} />
      </div>
    );
  }

  return (
    <div className="flex flex-col gap-8 tall:gap-11">
      {model.rows.map((row) =>
        row.groups.length === 2 ? (
          <div
            key={row.groups[0].id}
            className="grid gap-8 md:grid-cols-2 tall:gap-11 tall:md:gap-10"
          >
            {row.groups.map((group) => (
              <SectionBoundary key={group.id} title={group.title}>
                <GroupSection group={group} half />
              </SectionBoundary>
            ))}
          </div>
        ) : (
          <SectionBoundary key={row.groups[0].id} title={row.groups[0].title}>
            <GroupSection group={row.groups[0]} half={false} />
          </SectionBoundary>
        ),
      )}
      <DiagnosticsPanel model={model} />
    </div>
  );
}
