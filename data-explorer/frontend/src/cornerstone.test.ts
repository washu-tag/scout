import { describe, expect, it, vi } from 'vitest';

vi.unmock('./cornerstone');

// A stack viewport that shows each image at its own window, as Cornerstone does.
const cs = vi.hoisted(() => {
  const own = (i: number) => ({ lower: 0, upper: i === 5 ? 86 : 141 });
  const vp = {
    index: 0,
    props: { voiRange: { lower: 0, upper: 0 } },
    setStack: async (_ids: string[], i: number) => {
      vp.index = i;
      vp.props.voiRange = own(i);
    },
    setImageIdIndex: async (i: number) => {
      await Promise.resolve();
      vp.index = i;
    },
    getCurrentImageIdIndex: () => vp.index,
    getProperties: () => vp.props,
    setProperties: (p: object) => Object.assign(vp.props, p),
    resetProperties: () => (vp.props.voiRange = own(vp.index)),
    resetCamera: () => {},
    getCamera: () => ({}),
    setCamera: () => {},
    getZoom: () => 1,
    render: () => {},
  };
  return { vp, init: vi.fn() };
});
vi.mock('@cornerstonejs/core', () => ({
  init: cs.init,
  Enums: {
    ViewportType: { STACK: 'stack' },
    Events: { STACK_NEW_IMAGE: 'new', VOI_MODIFIED: 'voi', CAMERA_MODIFIED: 'camera' },
  },
  RenderingEngine: class {
    enableElement() {}
    disableElement() {}
    resize() {}
    getViewport() {
      return cs.vp;
    }
  },
  imageLoader: { registerImageLoader: () => {}, loadAndCacheImage: async () => null },
  metaData: { get: () => undefined },
  utilities: {
    windowLevel: {
      toWindowLevel: (lower: number, upper: number) => ({
        windowWidth: upper - lower,
        windowCenter: (upper + lower) / 2,
      }),
      toLowHighRange: (w: number, c: number) => ({ lower: c - w / 2, upper: c + w / 2 }),
    },
  },
}));
vi.mock('@cornerstonejs/dicom-image-loader', () => ({ init: () => {}, wadouri: {} }));
vi.mock('@cornerstonejs/metadata', () => ({ utilities: {} }));
globalThis.ResizeObserver ??= class {
  observe() {}
  disconnect() {}
} as unknown as typeof ResizeObserver;

const urls = Array.from({ length: 11 }, (_, i) => `/a/${i}.dcm`);

describe('the Cornerstone viewer', async () => {
  const { open } = await import('./cornerstone');

  it("leaves Cornerstone's fidelity indicator off, as its inline style breaks the page's CSP", async () => {
    await open(document.createElement('div'), { urls }, () => {});
    expect(cs.init).toHaveBeenCalledWith(
      expect.objectContaining({ dangerouslyDisableFidelityIndicator: true }),
    );
  });

  it('resets to the window it opened with, not the window of the image shown', async () => {
    const v = await open(document.createElement('div'), { urls }, () => {});
    expect(cs.vp.props.voiRange).toEqual({ lower: 0, upper: 86 });
    v.go(9);
    await Promise.resolve();
    v.windowBy(40, 10);
    v.reset();
    expect(cs.vp.props.voiRange).toEqual({ lower: 0, upper: 86 });
  });

  it('steps from the image it last went to, before Cornerstone shows it', async () => {
    const v = await open(document.createElement('div'), { urls }, () => {});
    v.step(1);
    v.step(1);
    v.step(1);
    await new Promise((ok) => setTimeout(ok));
    expect(cs.vp.index).toBe(8);
  });
});
