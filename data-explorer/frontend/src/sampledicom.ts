/* A minimal DICOM Part 10 writer for sample mode's synthetic images: explicit VR little endian,
   one 16-bit monochrome frame. */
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
