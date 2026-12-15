import dicomParser from 'dicom-parser';
import { describe, expect, it } from 'vitest';
import { annotations, orderFiles, presetsFor, viewable } from './dicom';
import { writeDicom } from './sampledicom';
import { bySeries } from './scans';
import { sliceValues } from './slices';
import type { FileGroup, Scan } from './types';

const scan = (id: string, over: Partial<Scan> = {}): Scan =>
  ({ id, desc: `Scan ${id}`, type: '', modality: 'CT', frames: 10, ...over }) as Scan;

describe("XNAT Workstation's annotations", () => {
  it('finds SEG, RTSTRUCT and SR scans as Workstation saves them, never guessing their source by ID', () => {
    const found = annotations([
      scan('4'),
      scan('12'),
      scan('3004', { type: 'SEG', modality: 'SEG', xsiType: 'xnat:segScanData' }),
      scan('3104', { type: 'SEG', xsiType: 'xnat:segScanData' }),
      scan('4012', { type: 'RTSTRUCT', modality: 'RTSTRUCT', xsiType: 'xnat:rtImageScanData' }),
      scan('5004', { type: 'SR', modality: 'SR', xsiType: 'xnat:srScanData' }),
      scan('3099', { type: 'SEG', xsiType: 'xnat:segScanData' }),
    ]);
    expect(found.map((a) => [a.scan.id, a.kind, a.source])).toEqual([
      ['3004', 'SEG', null],
      ['3104', 'SEG', null],
      ['4012', 'RTSTRUCT', null],
      ['5004', 'SR', null],
      ['3099', 'SEG', null],
    ]);
  });

  it("leaves out a scanner's dose report and an RT image", () => {
    expect(
      annotations([
        scan('997', { type: 'Dose Report', modality: 'SR', xsiType: 'xnat:srScanData' }),
        scan('5', { type: 'PORTAL', modality: 'RTIMAGE', xsiType: 'xnat:rtImageScanData' }),
      ]),
    ).toEqual([]);
  });

  it('shows images only for scans that hold them', () => {
    expect(viewable(scan('2'))).toBe(true);
    expect(viewable(scan('3004', { type: 'SEG', modality: 'SEG' }))).toBe(false);
    expect(viewable(scan('99', { modality: 'SR' }))).toBe(false);
  });
});

describe('a series of DICOM files', () => {
  it('orders file names by their numbers and leaves out what is not DICOM', () => {
    expect(
      orderFiles(['1.2.3-2-10-x.dcm', '1.2.3-2-9-y.dcm', 'catalog.xml', '1.2.3-2-1-z.dcm']),
    ).toEqual(['1.2.3-2-1-z.dcm', '1.2.3-2-9-y.dcm', '1.2.3-2-10-x.dcm']);
  });

  it('offers window presets for CT only', () => {
    expect(presetsFor('CT').map((p) => p.label)).toEqual(['Lung', 'Soft tissue', 'Bone', 'Brain']);
    expect(presetsFor('MR')).toEqual([]);
  });
});

describe("sample mode's synthetic DICOM", () => {
  it('writes a Part 10 file a DICOM reader reads back', () => {
    const v = sliceValues({ ...scan('2'), kind: 'ct-chest', seed: 3 }, 0.5, 16);
    const bytes = new Uint8Array(
      writeDicom({
        studyUid: '1.2.3',
        seriesUid: '1.2.3.4',
        instanceUid: '1.2.3.4.7',
        modality: v.modality,
        instance: 7,
        rows: 16,
        columns: 16,
        spacing: 1.5,
        z: -9,
        center: v.center,
        width: v.width,
        pixels: v.values,
      }),
    );
    const ds = dicomParser.parseDicom(bytes);
    expect(ds.string('x00020010')).toBe('1.2.840.10008.1.2.1');
    expect(ds.string('x00080060')).toBe('CT');
    expect(ds.string('x0020000e')).toBe('1.2.3.4');
    expect(ds.intString('x00200013')).toBe(7);
    expect(ds.uint16('x00280010')).toBe(16);
    expect(ds.uint16('x00280103')).toBe(1);
    expect(ds.string('x00200032')).toBe('-12\\-12\\-9');
    expect(ds.elements.x7fe00010.length).toBe(16 * 16 * 2);
    expect(ds.int16('x7fe00010', 0)).toBe(v.values[0]);
  });
});

describe('the files of a session', () => {
  const group = (kind: string, owner: string, label: string, n: number): FileGroup => ({
    key: `${kind}/${owner}/${label}`,
    kind,
    owner,
    label,
    base: '',
    size: n * 10,
    files: Array.from({ length: n }, (_, i) => ({ name: `${i}`, size: 10, path: '' })),
  });

  it("groups each scan's resources under that scan, in listing order", () => {
    const blocks = bySeries([
      group('scan', '2', 'DICOM', 3),
      group('scan', '2', 'SNAPSHOTS', 2),
      group('scan', '3', 'DICOM', 1),
      group('session', '', 'NOTES', 1),
    ]);
    expect(blocks.map((b) => [b.key, b.groups.map((g) => g.label), b.count, b.size])).toEqual([
      ['scan:2', ['DICOM', 'SNAPSHOTS'], 5, 50],
      ['scan:3', ['DICOM'], 1, 10],
      ['session:', ['NOTES'], 1, 10],
    ]);
  });
});
