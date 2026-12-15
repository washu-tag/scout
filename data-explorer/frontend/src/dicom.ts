import { fmt } from './format';
import { isNonImage } from './scans';
import type { DicomTag, FileGroup, Scan } from './types';

export type AnnotationKind = 'SEG' | 'RTSTRUCT' | 'SR';

export interface Annotation {
  scan: Scan;
  kind: AnnotationKind;
  /** The scan it was drawn on, when its ID says so. */
  source: string | null;
}

// XNAT Workstation saves SEG as xnat:segScanData, RTSTRUCT as xnat:rtImageScanData and SR as
// xnat:srScanData, numbering each <prefix><source scan, two digits>: 30-99 for SEG, 40-99 for
// RTSTRUCT, 50-99 for SR (NrgXnat/xnat-workstation src/main/xnat/xnatClient.ts).
const FIRST_PREFIX: Record<AnnotationKind, number> = { SEG: 30, RTSTRUCT: 40, SR: 50 };
const DERIVED_ID = /^(\d{2})(\d{2,})$/;

const norm = (s: string | undefined) => (s || '').trim().toLowerCase();

// A scanner's dose report is an SR scan too, so an SR counts only as Workstation saves one.
export function annotationKind(scan: Scan): AnnotationKind | null {
  const type = norm(scan.type);
  const modality = norm(scan.modality);
  const xsi = norm(scan.xsiType);
  if (type === 'seg' || modality === 'seg' || xsi === 'xnat:segscandata') return 'SEG';
  if (type === 'rtstruct' || type === 'rt structure set' || modality === 'rtstruct')
    return 'RTSTRUCT';
  const m = scan.id.match(DERIVED_ID);
  if (type === 'sr' || (xsi === 'xnat:srscandata' && m && +m[1] >= FIRST_PREFIX.SR)) return 'SR';
  return null;
}

/** The scan an annotation was drawn on, from Workstation's scan ID, if that scan is here. */
export function annotationSource(id: string, kind: AnnotationKind, ids: Set<string>) {
  const m = id.match(DERIVED_ID);
  if (!m || +m[1] < FIRST_PREFIX[kind]) return null;
  const source = String(+m[2]);
  return source !== '0' && ids.has(source) ? source : null;
}

/** The series a header refers to: each Series Instance UID inside its sequences, as a SEG's
    Referenced Series Sequence holds the series it was drawn on. */
export function referencedSeries(tags: DicomTag[]) {
  const out = new Set<string>();
  const walk = (list: DicomTag[], nested: boolean) => {
    for (const t of list) {
      if (nested && t.tag.toUpperCase() === '(0020,000E)' && t.value.trim())
        out.add(t.value.trim());
      for (const item of t.items || []) walk(item, true);
    }
  };
  walk(tags, false);
  return out;
}

/** A session's SEG, RTSTRUCT and SR scans, each with the scan it was drawn on. */
export function annotations(scans: Scan[]): Annotation[] {
  const ids = new Set(scans.map((s) => s.id));
  const out: Annotation[] = [];
  for (const scan of scans) {
    const kind = annotationKind(scan);
    if (kind) out.push({ scan, kind, source: annotationSource(scan.id, kind, ids) });
  }
  return out;
}

export const ANNOTATION_NAME: Record<AnnotationKind, string> = {
  SEG: 'Segmentation',
  RTSTRUCT: 'RT structure set',
  SR: 'Structured report',
};

/** What a scan holds, in words: an annotation's kind and its file count where known, else the
    images XNAT counted, or nothing where it counted none. */
export function contents(scan: Scan, files?: number | null) {
  const kind = annotationKind(scan);
  if (!kind) return scan.frames ? fmt.plural(scan.frames, 'image') : '';
  return [ANNOTATION_NAME[kind], files != null ? fmt.plural(files, 'file') : '']
    .filter(Boolean)
    .join(' · ');
}

/** How many DICOM files a scan has in a session's file listing. */
export const dicomFiles = (groups: FileGroup[], scan: string) =>
  groups
    .filter((g) => g.kind === 'scan' && g.owner === scan)
    .reduce((n, g) => n + orderFiles(g.files.map((f) => f.name)).length, 0);

/** Whether a scan holds images the viewer can show. */
export const viewable = (scan: Scan) => !annotationKind(scan) && !isNonImage(scan);

const collator = new Intl.Collator('en', { numeric: true });

/** A series' DICOM files in a first order to show them, before their headers are read. */
export const orderFiles = (names: string[]) =>
  names.filter((n) => !/\.(?:xml|txt|json|gif|png|jpe?g)$/i.test(n)).sort(collator.compare);

export interface Preset {
  id: string;
  label: string;
  width: number;
  center: number;
}

export const CT_PRESETS: Preset[] = [
  { id: 'lung', label: 'Lung', width: 1500, center: -600 },
  { id: 'soft', label: 'Soft tissue', width: 400, center: 40 },
  { id: 'bone', label: 'Bone', width: 1800, center: 400 },
  { id: 'brain', label: 'Brain', width: 80, center: 40 },
];

export const presetsFor = (modality: string) => (/^(CT|PT)$/i.test(modality) ? CT_PRESETS : []);
