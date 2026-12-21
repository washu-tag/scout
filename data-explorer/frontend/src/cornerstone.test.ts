import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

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
  return { vp, init: vi.fn(), plane, load: vi.fn<(id: string) => Promise<null>>(async () => null) };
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
  imageLoader: { registerImageLoader: () => {}, loadAndCacheImage: (id: string) => cs.load(id) },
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
const file = (id: string) => Number(/(\d+)\.dcm$/.exec(id)![1]);
const loaded = () => new Promise((ok) => setTimeout(ok, 10));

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

  describe('loading a series', () => {
    const series = (n: number) => Array.from({ length: n }, (_, i) => `/a/${i}.dcm`);
    const range = (from: number, to: number) =>
      Array.from({ length: to - from + 1 }, (_, i) => from + i);
    const fetched = () => cs.load.mock.calls.map(([id]) => file(id));
    const byPlace = () => fetched().sort((a, b) => a - b);
    beforeEach(() => cs.load.mockClear());

    it('loads only the image it opens on until someone moves', async () => {
      const loading: boolean[] = [];
      await open(document.createElement('div'), { urls: series(101) }, (s) =>
        loading.push(s.loading),
      );
      await loaded();
      expect(fetched()).toEqual([50]);
      expect(loading).not.toContain(true);
    });

    it('preloads a whole series of up to 1,000 images when asked to, counting them as they load', async () => {
      const states: { loaded: number; loading: boolean }[] = [];
      await open(document.createElement('div'), { urls: series(1000) }, (s) => states.push(s), {
        preload: true,
      });
      await loaded();
      expect(fetched().slice(0, 3)).toEqual([500, 501, 499]);
      expect(byPlace()).toEqual(range(0, 999));
      expect(states.map((s) => s.loaded)).toContain(500);
      expect(states.at(-1)).toMatchObject({ loaded: 1000, loading: false });
    });

    it('preloads only the images near the one it opens on in a longer series, fewer the longer it is', async () => {
      await open(document.createElement('div'), { urls: series(1201) }, () => {}, {
        preload: true,
      });
      await loaded();
      expect(byPlace()).toEqual(range(184, 1016));
      cs.load.mockClear();
      await open(document.createElement('div'), { urls: series(10000) }, () => {}, {
        preload: true,
      });
      await loaded();
      expect(byPlace()).toEqual(range(4950, 5050));
    });

    it('loads a whole series of up to 1,000 images once someone moves, nearest first', async () => {
      const loading: boolean[] = [];
      const v = await open(document.createElement('div'), { urls: series(1000) }, (s) =>
        loading.push(s.loading),
      );
      v.go(600);
      expect(loading.at(-1)).toBe(true);
      await loaded();
      expect(fetched().slice(0, 4)).toEqual([500, 600, 601, 599]);
      expect(byPlace()).toEqual(range(0, 999));
      expect(loading.at(-1)).toBe(false);
    });

    it('loads only the images near the one shown in a longer series, and follows a move', async () => {
      const v = await open(document.createElement('div'), { urls: series(1001) }, () => {});
      v.go(900);
      await loaded();
      expect(byPlace()).toEqual(range(401, 1000));
      cs.load.mockClear();
      v.go(100);
      await loaded();
      expect(byPlace()).toEqual(range(0, 400));
    });
  });

  describe('once every image has loaded', () => {
    // Opens the series and moves through it, so every image loads.
    const browse = async () =>
      (await open(document.createElement('div'), { urls }, () => {})).go(0);
    afterEach(() => {
      cs.plane.at = null;
      cs.vp.stacks = [];
    });

    it('keeps the order the series loaded in when it already runs along the slice normal', async () => {
      for (const at of [(id: string) => 10 - file(id), file]) {
        cs.plane.at = at;
        cs.vp.stacks = [];
        await browse();
        await loaded();
        expect(cs.vp.stacks).toHaveLength(1);
      }
    });

    it('puts slices that loaded out of place in order, running the way the series loaded', async () => {
      const at = [10, 9, 7, 8, 6, 5, 4, 3, 2, 1, 0];
      cs.plane.at = (id) => at[file(id)];
      await browse();
      await loaded();
      expect(cs.vp.stacks.at(-1)).toEqual(
        [0, 1, 3, 2, 4, 5, 6, 7, 8, 9, 10].map((i) => `wadouri:/a/${i}.dcm`),
      );
    });

    it('puts a series it preloaded whole in order without anyone moving', async () => {
      const at = [10, 9, 7, 8, 6, 5, 4, 3, 2, 1, 0];
      cs.plane.at = (id) => at[file(id)];
      await open(document.createElement('div'), { urls }, () => {}, { preload: true });
      await loaded();
      expect(cs.vp.stacks.at(-1)).toEqual(
        [0, 1, 3, 2, 4, 5, 6, 7, 8, 9, 10].map((i) => `wadouri:/a/${i}.dcm`),
      );
    });

    it('keeps the loading order of a series with more than one image at a position', async () => {
      const at = [5, 4, 3, 2, 1, 0, 5, 4, 3, 2, 1];
      cs.plane.at = (id) => at[file(id)];
      await browse();
      await loaded();
      expect(cs.vp.stacks).toHaveLength(1);
    });

    it('takes the direction from most of the series, not a stray image at one end', async () => {
      const at = [10, 0, 1, 2, 3, 4, 5, 6, 7, 8, 9];
      cs.plane.at = (id) => at[file(id)];
      await browse();
      await loaded();
      expect(cs.vp.stacks.at(-1)).toEqual(
        [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 0].map((i) => `wadouri:/a/${i}.dcm`),
      );
    });
  });
});
