import { describe, expect, it } from 'vitest';
import { filledTiles } from './slices';

// A 4x4 montage of 2x2-pixel tiles with the given tiles lit.
function montage(lit: number[]) {
  const w = 8,
    px = new Uint8ClampedArray(w * w * 4);
  for (const t of lit) {
    const x = (t % 4) * 2 + 1,
      y = Math.floor(t / 4) * 2 + 1;
    px.set([90, 90, 90, 255], (y * w + x) * 4);
  }
  for (let k = 3; k < px.length; k += 4) px[k] = 255;
  return px;
}

describe("XNAT's montage", () => {
  it('counts the tiles up to the last one with an image', () => {
    expect(filledTiles(montage([0]), 8, 8, 4)).toBe(1);
    expect(filledTiles(montage([0, 1]), 8, 8, 4)).toBe(2);
    expect(filledTiles(montage([...Array(16).keys()]), 8, 8, 4)).toBe(16);
  });

  it('keeps a black tile that comes before one with an image', () => {
    expect(filledTiles(montage([0, 5]), 8, 8, 4)).toBe(6);
  });
});
