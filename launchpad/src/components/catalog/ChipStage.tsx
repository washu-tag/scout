import type { ChipStage as Stage } from '@/lib/catalog/types';

const LABELS: Record<Stage, string> = { 'early-access': 'Early access', beta: 'Beta' };

const PILL =
  'whitespace-nowrap rounded-full bg-violet-600 text-[10.5px] font-bold leading-[14px] tracking-[0.01em] text-white';

// A card or tile carries the pill on its top edge, so it changes neither the chip's height nor
// its title; `edge` places it from the right. A row's list clips its edges, so there the pill
// follows the title.
export function ChipStage({ stage, edge }: { stage?: Stage; edge?: string }) {
  if (!stage) return null;
  return (
    <span
      className={`${PILL} ${
        edge
          ? `absolute -top-1.5 ${edge} px-2 py-0.5 ring-2 ring-slate-50 dark:ring-slate-950`
          : 'flex-none px-[7px] py-px'
      }`}
    >
      {LABELS[stage]}
    </span>
  );
}
