import { afterEach, describe, expect, it, vi } from 'vitest';

vi.unmock('./cornerstone');

// A stack viewport that shows each image at its own window, as Cornerstone does.
const cs = vi.hoisted(() => {
  const own = (i: number) => ({ lower: 0, upper: i === 5 ? 86 : 141 });
  const vp = {
    index: 0,
    stacks: [] as string[][],
    props: { voiRange: { lower: 0, upper: 0 } },
    setStack: async (ids: string[], i: number) => {
      vp.stacks.push(ids);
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
  // Where each image sits along the slice normal, or nothing to leave images unplaced.
  const plane = { at: null as null | ((id: string) => number) };
  return { vp, init: vi.fn(), plane };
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
  metaData: {
    get: (type: string, id: string) =>
      type === 'imagePlaneModule' && cs.plane.at
        ? {
            imagePositionPatient: [0, 0, cs.plane.at(id)],
            rowCosines: [1, 0, 0],
            columnCosines: [0, 1, 0],
          }
        : undefined,
  },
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

  describe('once every image has loaded', () => {
    const file = (id: string) => Number(/(\d+)\.dcm$/.exec(id)![1]);
    const loaded = () => new Promise((ok) => setTimeout(ok, 10));
    afterEach(() => {
      cs.plane.at = null;
      cs.vp.stacks = [];
    });

    it('keeps the order the series loaded in when it already runs along the slice normal', async () => {
      for (const at of [(id: string) => 10 - file(id), file]) {
        cs.plane.at = at;
        cs.vp.stacks = [];
        await open(document.createElement('div'), { urls }, () => {});
        await loaded();
        expect(cs.vp.stacks).toHaveLength(1);
      }
    });

    it('puts slices that loaded out of place in order, running the way the series loaded', async () => {
      const at = [10, 9, 7, 8, 6, 5, 4, 3, 2, 1, 0];
      cs.plane.at = (id) => at[file(id)];
      await open(document.createElement('div'), { urls }, () => {});
      await loaded();
      expect(cs.vp.stacks.at(-1)).toEqual(
        [0, 1, 3, 2, 4, 5, 6, 7, 8, 9, 10].map((i) => `wadouri:/a/${i}.dcm`),
      );
    });

    it('keeps the loading order of a series with more than one image at a position', async () => {
      const at = [5, 4, 3, 2, 1, 0, 5, 4, 3, 2, 1];
      cs.plane.at = (id) => at[file(id)];
      await open(document.createElement('div'), { urls }, () => {});
      await loaded();
      expect(cs.vp.stacks).toHaveLength(1);
    });

    it('takes the direction from most of the series, not a stray image at one end', async () => {
      const at = [10, 0, 1, 2, 3, 4, 5, 6, 7, 8, 9];
      cs.plane.at = (id) => at[file(id)];
      await open(document.createElement('div'), { urls }, () => {});
      await loaded();
      expect(cs.vp.stacks.at(-1)).toEqual(
        [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 0].map((i) => `wadouri:/a/${i}.dcm`),
      );
    });
  });
});
