import { act, fireEvent, render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { ViewState } from './cornerstone';
import type { Ctx } from './ctx';
import type { ImageSource, Scan, Session } from './types';
import { ImageViewer } from './viewer';

const calls = vi.hoisted(() => ({
  at: [] as number[],
  preset: [] as number[][],
  source: [] as unknown[],
  options: [] as unknown[],
}));
let report: (s: ViewState) => void = () => {};
vi.mock('./cornerstone', () => ({
  open: async (
    _el: HTMLElement,
    source: unknown,
    onState: (s: ViewState) => void,
    options: unknown,
  ) => {
    calls.source.push(source);
    calls.options.push(options);
    report = onState;
    onState({ index: 4, count: 10, loaded: 3, loading: true, width: 1500, center: -600, zoom: 1 });
    // Moves as Cornerstone would, without reporting the new image, as when keys repeat fast.
    let at = 4;
    const go = (i: number) => calls.at.push((at = Math.max(0, Math.min(9, i))));
    return {
      go,
      step: (d: number) => go(at + d),
      windowBy: () => {},
      preset: (w: number, c: number) => calls.preset.push([w, c]),
      zoomBy: () => {},
      panBy: () => {},
      reset: () => {},
      destroy: () => {},
    };
  },
}));

const session = { id: 'E1', label: 'S1_CT1', modality: 'CT' } as Session;
const scan = (over: Partial<Scan> = {}): Scan =>
  ({ id: '2', desc: 'AXIAL CHEST', type: 'CHEST', modality: 'CT', frames: 10, ...over }) as Scan;
const ctxWith = (
  images: (s: string, sc: Scan) => Promise<ImageSource | null>,
  snapshot: (s: string, sc: Scan) => string | null = () => null,
) => ({ api: { images, snapshot } }) as unknown as Ctx;
const ten = Array.from({ length: 10 }, (_, i) => `/a/${i}.dcm`);

describe('the image viewer', () => {
  beforeEach(() => {
    calls.at.length = 0;
    calls.preset.length = 0;
    calls.source.length = 0;
    calls.options.length = 0;
  });

  it("shows a scan's DICOM with its slice, window and zoom, and loads the rest", async () => {
    const ctx = ctxWith(async () => ({ urls: ['/api/download/a/1.dcm'] }));
    render(<ImageViewer ctx={ctx} session={session} scan={scan()} />);
    expect(await screen.findByText('5 / 10')).toBeInTheDocument();
    expect(screen.getByText('W 1500 · L -600 · 1.0×')).toBeInTheDocument();
    expect(screen.getByText('Loading 3 / 10')).toBeInTheDocument();
    expect(calls.source).toEqual([{ urls: ['/api/download/a/1.dcm'] }]);
    expect(screen.getByRole('button', { name: 'Lung' })).toHaveAttribute('aria-pressed', 'true');
    act(() =>
      report({ index: 4, count: 10, loaded: 6, loading: false, width: 400, center: 40, zoom: 2 }),
    );
    expect(screen.queryByText(/^Loading/)).not.toBeInTheDocument();
    expect(screen.getByText('W 400 · L 40 · 2.0×')).toBeInTheDocument();
  });

  it('preloads images only where it is told to, and asks for a snapshot only where it does not', async () => {
    const snapshot = vi.fn<(s: string, sc: Scan) => string | null>(() => null);
    const ctx = ctxWith(async () => ({ urls: ['/a.dcm'] }), snapshot);
    render(<ImageViewer ctx={ctx} session={session} scan={scan()} />);
    render(<ImageViewer ctx={ctx} session={session} scan={scan({ id: '3' })} preload />);
    await screen.findByLabelText('Image 5 of 10, scan 3');
    expect(calls.options).toEqual([{ preload: undefined }, { preload: true }]);
    expect(snapshot.mock.calls.map(([, s]) => s.id)).toEqual(['2']);
  });

  it("shows XNAT's snapshot of a scan until someone moves, then loads its images", async () => {
    const { container } = render(
      <ImageViewer
        ctx={ctxWith(
          async () => ({ urls: ten }),
          () => '/snap.gif',
        )}
        session={session}
        scan={scan()}
      />,
    );
    const snap = container.querySelector('img.stage-snap')!;
    expect(snap).toHaveAttribute('src', '/snap.gif');
    fireEvent.load(snap);
    const stage = await screen.findByLabelText('Image 6 of 10, scan 2');
    expect(screen.getByText('6 / 10')).toBeInTheDocument();
    expect(screen.queryByText(/^W /)).not.toBeInTheDocument();
    expect(calls.source).toEqual([]);
    fireEvent.keyDown(stage, { key: 'ArrowDown' });
    expect(await screen.findByText('W 1500 · L -600 · 1.0×')).toBeInTheDocument();
    expect(calls.source).toEqual([{ urls: ten }]);
    expect(calls.at).toEqual([5]);
    expect(container.querySelector('img.stage-snap')).toBeNull();
  });

  it('loads the images when someone picks a window on the snapshot, and applies it', async () => {
    const { container } = render(
      <ImageViewer
        ctx={ctxWith(
          async () => ({ urls: ten }),
          () => '/snap.gif',
        )}
        session={session}
        scan={scan()}
      />,
    );
    fireEvent.load(container.querySelector('img.stage-snap')!);
    fireEvent.click(await screen.findByRole('button', { name: 'Bone' }));
    expect(await screen.findByText('W 1500 · L -600 · 1.0×')).toBeInTheDocument();
    expect(calls.preset).toEqual([[1800, 400]]);
    expect(calls.at).toEqual([]);
  });

  it('loads the images straight away where XNAT has no snapshot', async () => {
    const { container } = render(
      <ImageViewer
        ctx={ctxWith(
          async () => ({ urls: ten }),
          () => '/snap.gif',
        )}
        session={session}
        scan={scan()}
      />,
    );
    fireEvent.error(container.querySelector('img.stage-snap')!);
    expect(await screen.findByText('5 / 10')).toBeInTheDocument();
    expect(calls.source).toEqual([{ urls: ten }]);
  });

  it('leaves the wheel to the page over the snapshot, and loads the images on a click', async () => {
    const { container } = render(
      <ImageViewer
        ctx={ctxWith(
          async () => ({ urls: ten }),
          () => '/snap.gif',
        )}
        session={session}
        scan={scan()}
      />,
    );
    fireEvent.load(container.querySelector('img.stage-snap')!);
    const stage = await screen.findByLabelText('Image 6 of 10, scan 2');
    expect(screen.getByText('Click to scroll images')).toBeInTheDocument();
    expect(fireEvent.wheel(stage, { deltaY: 40 })).toBe(true);
    expect(calls.source).toEqual([]);
    fireEvent.pointerDown(stage);
    expect(await screen.findByText('W 1500 · L -600 · 1.0×')).toBeInTheDocument();
    expect(calls.at).toEqual([]);
    expect(screen.queryByText('Click to scroll images')).not.toBeInTheDocument();
    expect(fireEvent.wheel(stage, { deltaY: 40 })).toBe(false);
    expect(calls.at).toEqual([5]);
  });

  it('goes to the last image from the snapshot of a single file, which it counts only once open', async () => {
    const { container } = render(
      <ImageViewer
        ctx={ctxWith(
          async () => ({ urls: ['/a.dcm'] }),
          () => '/snap.gif',
        )}
        session={session}
        scan={scan()}
      />,
    );
    fireEvent.load(container.querySelector('img.stage-snap')!);
    await screen.findByText('Click to scroll images');
    await act(async () => {});
    expect(screen.queryByText(/ \/ /)).not.toBeInTheDocument();
    fireEvent.keyDown(screen.getByLabelText('Scan 2'), { key: 'End' });
    expect(await screen.findByText('W 1500 · L -600 · 1.0×')).toBeInTheDocument();
    expect(calls.at).toEqual([9]);
  });

  it('moves through the slices with the keys and the wheel, and applies a window', async () => {
    const ctx = ctxWith(async () => ({ urls: ['/a.dcm'] }));
    render(<ImageViewer ctx={ctx} session={session} scan={scan()} />);
    const stage = await screen.findByLabelText('Image 5 of 10, scan 2');
    fireEvent.keyDown(stage, { key: 'ArrowDown' });
    fireEvent.keyDown(stage, { key: 'PageUp' });
    fireEvent.keyDown(stage, { key: 'End' });
    fireEvent.wheel(stage.firstElementChild!, { deltaY: -40 });
    expect(calls.at).toEqual([5, 0, 9, 8]);
    fireEvent.click(screen.getByRole('button', { name: 'Bone' }));
    expect(calls.preset).toEqual([[1800, 400]]);
  });

  it('keeps every step of a fast key repeat', async () => {
    render(
      <ImageViewer
        ctx={ctxWith(async () => ({ urls: ['/a.dcm'] }))}
        session={session}
        scan={scan()}
      />,
    );
    const stage = await screen.findByLabelText('Image 5 of 10, scan 2');
    for (let i = 0; i < 3; i++) fireEvent.keyDown(stage, { key: 'ArrowDown' });
    fireEvent.wheel(stage.firstElementChild!, { deltaY: 40 });
    expect(calls.at.at(-1)).toBe(8);
  });

  it('says so when a scan has no images, without asking for any', async () => {
    const images = vi.fn(async () => null);
    render(
      <ImageViewer
        ctx={ctxWith(images)}
        session={session}
        scan={scan({ modality: 'SEG', type: 'SEG' })}
      />,
    );
    expect(screen.getByText('No images to show.')).toBeInTheDocument();
    expect(images).not.toHaveBeenCalled();
  });

  it("says when a scan's images couldn't be read", async () => {
    const ctx = ctxWith(async () => {
      throw new Error('403');
    });
    render(<ImageViewer ctx={ctx} session={session} scan={scan()} />);
    expect(await screen.findByText("Couldn't load the images.")).toBeInTheDocument();
  });
});
