/* What kind of scan or session this is: from XNAT's own fields where it has them, and from the
   scan's name only where nothing else says. */

import type { Scan, Session } from './types';

// Scans that hold no images: structured reports, key-object selections, presentation states.
const NON_IMAGE_MODALITIES = new Set(['SR', 'KO', 'PR', 'DOC']);

// Nothing XNAT lists marks a localizer (DICOM ImageType does, inside each file), so these go by
// the names vendors give them. A boundary is any non-letter, so "AAHead_Scout" and "3-Plane Loc"
// match and "Local" or "Block" don't.
const word = (alternatives: string) => new RegExp(`(?<![a-z])(?:${alternatives})(?![a-z])`, 'i');
const LOCALIZER = word(
  'locali[sz]er|scouts?|survey|surview|topogram|scanogram|tri-?pilot|3[- ]?pl(?:ane)?[- ]?loc|loc',
);
// Dose reports and protocol pages that some scanners save as images. Not bare "dose": "LOW DOSE"
// names a real series.
const PAGES = word('dose (?:report|info)|radiation dose|patient protocol|screen ?saves?');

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
