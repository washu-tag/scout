import '@testing-library/jest-dom/vitest';
import { cleanup } from '@testing-library/react';
import { afterEach, vi } from 'vitest';

afterEach(() => cleanup());

// jsdom draws nothing; a 2D context that takes every call lets sample scan images render in tests.
const image = (w = 1, h = 1) => ({ width: w, height: h, data: new Uint8ClampedArray(w * h * 4) });
const context = new Proxy(
  {},
  {
    get: (_, key) => (key === 'createImageData' || key === 'getImageData' ? image : () => {}),
    set: () => true,
  },
);
HTMLCanvasElement.prototype.getContext = (() => context) as never;
HTMLCanvasElement.prototype.toDataURL = () => 'data:image/png;base64,';

// jsdom lays nothing out, so it has no scrolling to do.
Element.prototype.scrollIntoView = () => {};

// jsdom has no WebGL, so tests never load Cornerstone; viewer.test.tsx stands in for it.
vi.mock('./cornerstone', () => ({
  open: async () => {
    throw new Error('No WebGL in tests.');
  },
}));
