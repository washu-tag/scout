import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { Ctx } from './ctx';
import { ScanView, SessionDetail } from './explorer';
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
const t1 = scan({});
const seg = scan({
  id: '3003',
  desc: 'Liver',
  type: 'SEG',
  frames: 0,
  modality: 'SEG',
  xsiType: 'xnat:segScanData',
});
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
  mode: 'live',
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
  dicomHeader: async () => [],
  thumb: () => null,
  images: async () => null,
  xnatUrl: () => 'https://xnat.example.org',
};
const ctx = (on?: string) =>
  ({
    api,
    me: { username: 'me', showDownloads: false, canLaunch: false },
    projects: [],
    route: { view: 'project', project: 'P1', subject: 'SUB1', session: 'E1', scan: on, k: 0 },
    nav: vi.fn(),
    toast: vi.fn(),
    quality: {},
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
