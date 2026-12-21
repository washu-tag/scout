/* What kind of scan or session this is: from XNAT's own fields where it has them, and from the
   scan's name only where nothing else says. */

import type { FileGroup, Scan, Session } from './types';

// Scans that hold no images: structured reports, key-object selections, presentation states.
const NON_IMAGE_MODALITIES = new Set(['SR', 'KO', 'PR', 'DOC']);

// Nothing XNAT lists marks a localizer (DICOM ImageType does, inside each file), so these go by
// the names vendors give them. A boundary is any non-letter, so "AAHead_Scout" and "3-Plane Loc"
// match and "Local" or "Block" don't.
const LOCALIZER =
  /(?<![a-z])(?:locali[sz]er|scouts?|survey|surview|topogram|scanogram|tri-?pilot|3[- ]?pl(?:ane)?[- ]?loc|loc)(?![a-z])/i;
// Dose reports and protocol pages that some scanners save as images. Not bare "dose": "LOW DOSE"
// names a real series.
const PAGES =
  /(?<![a-z])(?:dose (?:report|info)|radiation dose|patient protocol|screen ?saves?)(?![a-z])/i;

/** A scan's modality codes: XNAT can list several, as in "PT\CT". */
export const modalities = (modality: string | null | undefined) =>
  (modality || '')
    .toUpperCase()
    .split(/[^A-Z]+/)
    .filter(Boolean);

export const isNonImage = (scan: Pick<Scan, 'modality'>) =>
  modalities(scan.modality).some((m) => NON_IMAGE_MODALITIES.has(m));

/** A scan most downloads leave out: a localizer, a dose or protocol page, or no images at all. */
export const isRoutine = (scan: Pick<Scan, 'type' | 'desc' | 'modality'>) => {
  if (isNonImage(scan)) return true;
  const names = `${scan.type} ${scan.desc}`;
  return LOCALIZER.test(names) || PAGES.test(names);
};

/** An MR session, PET/MR included, by its XNAT type; by its modality only where XNAT gave none. */
export const isMr = (session: Pick<Session, 'xsiType' | 'modality'>) =>
  session.xsiType
    ? /^xnat:(?:mr|petmr)SessionData$/.test(session.xsiType)
    : modalities(session.modality).includes('MR');

export interface FileBlock {
  key: string;
  kind: string;
  owner: string;
  groups: FileGroup[];
  size: number;
  count: number;
}

/** A session's file groups by the scan, assessor or session they belong to, in listing order. */
export function bySeries(groups: FileGroup[]): FileBlock[] {
  const blocks = new Map<string, FileBlock>();
  for (const g of groups) {
    const key = `${g.kind}:${g.owner}`;
    if (!blocks.has(key))
      blocks.set(key, { key, kind: g.kind, owner: g.owner, groups: [], size: 0, count: 0 });
    const b = blocks.get(key)!;
    b.groups.push(g);
    b.size += g.size;
    b.count += g.files.length;
  }
  return [...blocks.values()];
}
