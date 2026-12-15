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

// A minimal DICOM Part 10 writer for sample mode's synthetic images: explicit VR little endian,
// one 16-bit monochrome frame.
type Element = [group: number, element: number, vr: string, value: string | Uint8Array];

const LONG_VRS = new Set(['OB', 'OW', 'SQ', 'UN', 'UT']);

function encodeValue(vr: string, value: string | Uint8Array) {
  if (value instanceof Uint8Array)
    return value.length % 2 ? concat([value, new Uint8Array(1)]) : value;
  if (vr === 'US') {
    const b = new Uint8Array(2);
    new DataView(b.buffer).setUint16(0, +value, true);
    return b;
  }
  if (vr === 'UL') {
    const b = new Uint8Array(4);
    new DataView(b.buffer).setUint32(0, +value, true);
    return b;
  }
  const text = value.length % 2 ? value + (vr === 'UI' ? '\0' : ' ') : value;
  return new TextEncoder().encode(text);
}

function encodeElement([group, element, vr, value]: Element) {
  const body = encodeValue(vr, value);
  const long = LONG_VRS.has(vr);
  const head = new Uint8Array(long ? 12 : 8);
  const view = new DataView(head.buffer);
  view.setUint16(0, group, true);
  view.setUint16(2, element, true);
  head[4] = vr.charCodeAt(0);
  head[5] = vr.charCodeAt(1);
  if (long) view.setUint32(8, body.length, true);
  else view.setUint16(6, body.length, true);
  return concat([head, body]);
}

function concat(parts: Uint8Array[]) {
  const out = new Uint8Array(parts.reduce((a, p) => a + p.length, 0));
  let at = 0;
  for (const p of parts) {
    out.set(p, at);
    at += p.length;
  }
  return out;
}

export interface SyntheticImage {
  studyUid: string;
  seriesUid: string;
  instanceUid: string;
  modality: string;
  instance: number;
  rows: number;
  columns: number;
  spacing: number;
  /** Position of the slice along the patient's head-foot axis, in mm. */
  z: number;
  center: number;
  width: number;
  pixels: Int16Array;
}

const CT_IMAGE_STORAGE = '1.2.840.10008.5.1.4.1.1.2';
const MR_IMAGE_STORAGE = '1.2.840.10008.5.1.4.1.1.4';
const EXPLICIT_LITTLE = '1.2.840.10008.1.2.1';

export function writeDicom(im: SyntheticImage): ArrayBuffer {
  const sopClass = im.modality === 'MR' ? MR_IMAGE_STORAGE : CT_IMAGE_STORAGE;
  const pixels = new Uint8Array(im.pixels.buffer, im.pixels.byteOffset, im.pixels.byteLength);
  const meta = concat(
    (
      [
        [0x0002, 0x0001, 'OB', new Uint8Array([0, 1])],
        [0x0002, 0x0002, 'UI', sopClass],
        [0x0002, 0x0003, 'UI', im.instanceUid],
        [0x0002, 0x0010, 'UI', EXPLICIT_LITTLE],
        [0x0002, 0x0012, 'UI', '1.2.826.0.1.3680043.10.543.1'],
      ] as Element[]
    ).map(encodeElement),
  );
  const data: Element[] = [
    [0x0008, 0x0016, 'UI', sopClass],
    [0x0008, 0x0018, 'UI', im.instanceUid],
    [0x0008, 0x0060, 'CS', im.modality],
    [0x0018, 0x0050, 'DS', String(im.spacing)],
    [0x0020, 0x000d, 'UI', im.studyUid],
    [0x0020, 0x000e, 'UI', im.seriesUid],
    [0x0020, 0x0013, 'IS', String(im.instance)],
    [
      0x0020,
      0x0032,
      'DS',
      `${(-im.columns * im.spacing) / 2}\\${(-im.rows * im.spacing) / 2}\\${im.z}`,
    ],
    [0x0020, 0x0037, 'DS', '1\\0\\0\\0\\1\\0'],
    [0x0028, 0x0002, 'US', '1'],
    [0x0028, 0x0004, 'CS', 'MONOCHROME2'],
    [0x0028, 0x0010, 'US', String(im.rows)],
    [0x0028, 0x0011, 'US', String(im.columns)],
    [0x0028, 0x0030, 'DS', `${im.spacing}\\${im.spacing}`],
    [0x0028, 0x0100, 'US', '16'],
    [0x0028, 0x0101, 'US', '16'],
    [0x0028, 0x0102, 'US', '15'],
    [0x0028, 0x0103, 'US', '1'],
    [0x0028, 0x1050, 'DS', String(im.center)],
    [0x0028, 0x1051, 'DS', String(im.width)],
    [0x0028, 0x1052, 'DS', '0'],
    [0x0028, 0x1053, 'DS', '1'],
    [0x7fe0, 0x0010, 'OW', pixels],
  ];
  return concat([
    new Uint8Array(128),
    new TextEncoder().encode('DICM'),
    encodeElement([0x0002, 0x0000, 'UL', String(meta.length)]),
    meta,
    ...data.map(encodeElement),
  ]).buffer;
}
