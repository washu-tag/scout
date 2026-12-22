import { render, screen, waitFor } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { Ctx } from './ctx';
import { ScanView, SessionDetail } from './session';
import type { Scan, Session } from './types';

const scan = (over: Partial<Scan>): Scan => ({
  id: '3',
  desc: 'T1 MPRAGE',
  type: 'T1',
  quality: '',
  frames: 176,
  modality: 'MR',
  note: '',
  uid: '',
  xsiType: 'xnat:mrScanData',
  ...over,
});
const t1 = scan({ uid: '1.2.840.3' });
const seg = scan({
  id: '3003',
  desc: 'Liver',
  type: 'SEG',
  frames: 0,
  modality: 'SEG',
  xsiType: 'xnat:segScanData',
});
const header = (series: string) => [
  { tag: '(0020,000E)', vr: 'UI', name: 'SeriesInstanceUID', value: '1.2.840.99' },
  {
    tag: '(0008,1115)',
    vr: 'SQ',
    name: 'ReferencedSeriesSequence',
    value: '',
    items: [[{ tag: '(0020,000E)', vr: 'UI', name: 'SeriesInstanceUID', value: series }]],
  },
];
const session = {
  id: 'E1',
  project: 'P1',
  label: 'S1_MR1',
  subjectId: 'SUB1',
  subjectLabel: 'S1',
  date: '2026-01-01',
  modality: 'MR',
} as Session;
const api = {
  routed: true,
  scans: async () => [t1, seg],
  files: async () => [
    {
      key: 'seg',
      kind: 'scan',
      owner: '3003',
      label: 'secondary',
      base: '/seg',
      size: 2000,
      files: [
        { name: 'seg.dcm', path: '/seg/files/seg.dcm', size: 1900 },
        { name: 'catalog.xml', path: '/seg/files/catalog.xml', size: 100 },
      ],
    },
  ],
  extras: async () => ({ assessors: [], resources: [] }),
  scanResources: async () => [{ label: 'secondary', format: 'DICOM', count: 1, size: 1900 }],
  dicomHeader: async () => header(t1.uid),
  thumb: () => null,
  snapshot: () => null,
  images: async () => null,
  xnatUrl: () => 'https://xnat.example.org',
};
const ctx = (on?: string) =>
  ({
    api,
    me: { username: 'me', showDownloads: false },
    projects: [],
    route: { view: 'project', project: 'P1', subject: 'SUB1', session: 'E1', scan: on, k: 0 },
    nav: vi.fn(),
    toast: vi.fn(),
    quality: {},
    savingQuality: new Set(),
    setQuality: vi.fn(),
  }) as unknown as Ctx;

describe('an annotation scan', () => {
  it('lists as its kind and files on the session page, never as images', async () => {
    render(<SessionDetail ctx={ctx()} session={session} />);
    expect(await screen.findByText(/^Segmentation · 1 file/)).toBeInTheDocument();
    expect(screen.getByText(/176 images/)).toBeInTheDocument();
    expect(screen.queryByText(/0 images/)).not.toBeInTheDocument();
  });

  it('opens a scan page naming the scan it was drawn on, not an empty viewer', async () => {
    render(<ScanView ctx={ctx('3003')} session={session} />);
    expect(await screen.findByText('Segmentation of scan 3 · T1 MPRAGE')).toBeInTheDocument();
    expect(await screen.findByText('Segmentation · 1 file')).toBeInTheDocument();
    expect(screen.queryByText('No images to show.')).not.toBeInTheDocument();
    expect(screen.getAllByRole('button', { name: /Open in XNAT Workstation/ })).toHaveLength(2);
  });
});

describe("the scan an annotation was drawn on, from the annotation's own references", () => {
  const scout = scan({ id: '1', desc: 'Scout', uid: '1.2.840.1' });
  const ct = scan({ id: '3', desc: 'Chest', uid: '1.2.840.3' });
  const imported = scan({
    id: '32001',
    desc: 'Lesions',
    type: 'SEG',
    frames: null,
    modality: 'SEG',
    xsiType: 'xnat:segScanData',
  });
  const withHeader = (read: () => Promise<unknown>) =>
    ({
      ...ctx(),
      api: { ...api, scans: async () => [scout, ct, imported], dicomHeader: vi.fn(read) },
    }) as unknown as Ctx;

  it('marks the scan whose series it refers to, not the one its ID numbers', async () => {
    const c = withHeader(async () => header(ct.uid));
    render(<SessionDetail ctx={c} session={session} />);
    const chest = await screen.findByRole('button', { name: 'Show scan 3, Chest' });
    await waitFor(() => expect(chest).toHaveTextContent('SEG'));
    expect(screen.getByRole('button', { name: 'Show scan 1, Scout' })).not.toHaveTextContent('SEG');
    expect(c.api.dicomHeader).toHaveBeenCalledTimes(1);
    expect(c.api.dicomHeader).toHaveBeenCalledWith(session, imported);
  });

  it("names it on the annotation's own page", async () => {
    render(
      <ScanView
        ctx={{ ...withHeader(async () => header(ct.uid)), route: { scan: '32001' } } as Ctx}
        session={session}
      />,
    );
    expect(await screen.findByText('Segmentation of scan 3 · Chest')).toBeInTheDocument();
  });

  it.each([
    ["can't be read", async () => Promise.reject(new Error('403'))],
    ['names no series', async () => header('').slice(0, 1)],
  ])('marks none, not the one its ID numbers, when its header %s', async (_, read) => {
    const c = withHeader(read);
    render(<SessionDetail ctx={c} session={session} />);
    const scoutRow = await screen.findByRole('button', { name: 'Show scan 1, Scout' });
    await waitFor(() => expect(c.api.dicomHeader).toHaveBeenCalled());
    await new Promise((r) => setTimeout(r, 20));
    expect(scoutRow).not.toHaveTextContent('SEG');
    expect(screen.getByRole('button', { name: 'Show scan 3, Chest' })).not.toHaveTextContent('SEG');
  });
});
