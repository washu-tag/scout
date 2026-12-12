/* Synthetic slices for sample mode: procedurally drawn CT and MR anatomy, windowed like a
 viewer would, so the design shows images without any real data. Live mode never uses this;
 it shows XNAT's own thumbnails and montages. */
import type { Scan } from './types';

type Features = ReturnType<typeof features>;
type Seq = Record<string, number>;

/** A seeded random number generator, so sample data is the same every time. */
export function mulberry(a: number) {
  return function () {
    a |= 0;
    a = (a + 0x6d2b79f5) | 0;
    let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}
const e = (x: number, y: number, cx: number, cy: number, rx: number, ry: number) =>
  ((x - cx) / rx) ** 2 + ((y - cy) / ry) ** 2;

export const WINDOWS = {
  ct: [
    { id: 'soft', label: 'Soft tissue', w: 400, l: 40 },
    { id: 'lung', label: 'Lung', w: 1500, l: -600 },
    { id: 'bone', label: 'Bone', w: 1800, l: 400 },
  ],
  mr: [
    { id: 'auto', label: 'Auto', w: 1, l: 0.5 },
    { id: 'bright', label: 'Bright', w: 0.7, l: 0.38 },
  ],
};
// Sample kinds drawn with MR windows: every MR kind, and the head localizer.
const mrWindows = (kind: string | undefined) => /^(?:mr|loc-head$)/.test(kind || '');
export const windowsFor = (scan: Scan) => (mrWindows(scan.kind) ? WINDOWS.mr : WINDOWS.ct);
export const defaultWindow = (scan: Scan) =>
  scan.kind === 'ct-chest' && !/MIP/.test(scan.desc)
    ? 'lung'
    : mrWindows(scan.kind)
      ? 'auto'
      : 'soft';

function features(seed: number) {
  const r = mulberry(seed);
  const lesions = [];
  for (let i = 0; i < 2 + Math.floor(r() * 3); i++)
    lesions.push({
      x: -0.55 + r() * 0.4,
      y: -0.25 + r() * 0.35,
      r: 0.03 + r() * 0.06,
      t: 0.3 + r() * 0.4,
    });
  const vessels = [];
  for (let i = 0; i < 90; i++)
    vessels.push({
      s: r() < 0.5 ? -1 : 1,
      x: r(),
      y: r(),
      r: 0.002 + r() * 0.005 * (1 - Math.abs(r() - 0.5)),
    });
  return {
    lesions,
    vessels,
    nodule: {
      x: -0.3 - r() * 0.15,
      y: -0.2 + r() * 0.3,
      r: 0.025 + r() * 0.02,
      t: 0.35 + r() * 0.3,
    },
    wmh: [0, 1, 2, 3, 4].map(() => ({
      x: (r() - 0.5) * 0.5,
      y: (r() - 0.5) * 0.6,
      r: 0.015 + r() * 0.02,
    })),
  };
}

// CT value in Hounsfield-like units at (x, y) for slice position t in [0, 1].
function ct(kind: string, x: number, y: number, t: number, f: Features) {
  if (y > 0.8 && y < 0.84 && Math.abs(x) < 0.9) return 300;
  const abd = kind.startsWith('ct-abd');
  const body = abd ? e(x, y, 0, 0.06, 0.9, 0.66) : e(x, y, 0, 0.05, 0.86, 0.62);
  if (body > 1) return -1000;
  const inner = abd ? e(x, y, 0, 0.06, 0.8, 0.56) : e(x, y, 0, 0.05, 0.78, 0.54);
  if (inner > 1) {
    const ang = Math.atan2(y - 0.05, x);
    if (!abd && Math.abs(Math.sin(ang * 7)) > 0.93 && inner < 1.12) return 650;
    return -100;
  }
  if (e(x, y, 0, abd ? 0.45 : 0.42, 0.1, 0.09) < 1)
    return e(x, y, 0, abd ? 0.45 : 0.42, 0.075, 0.068) < 1 ? 260 : 900;
  if (e(x, y, 0, abd ? 0.57 : 0.55, 0.035, 0.035) < 1) return 20;
  const art = kind === 'ct-abd-art';
  if (!abd) {
    const s = Math.sqrt(Math.sin(Math.PI * t)) || 0.05;
    for (const side of [-1, 1]) {
      if (e(x, y, side * 0.37, -0.02, 0.28 * s + 0.02, 0.42 * s + 0.02) < 1) {
        for (const v of f.vessels)
          if (
            v.s === side &&
            e(x, y, side * (0.14 + v.x * 0.36), -0.36 + v.y * 0.7, v.r * 2, v.r * 2) < 1
          )
            return -350;
        if (
          side < 0 &&
          Math.abs(t - f.nodule.t) < 0.08 &&
          e(x, y, f.nodule.x, f.nodule.y, f.nodule.r, f.nodule.r) < 1
        )
          return 45;
        return -860;
      }
    }
    const h = Math.max(0, Math.sin(Math.PI * Math.min(1, Math.max(0, (t - 0.25) / 0.7))));
    if (h > 0.1 && e(x, y, 0.1, 0.12, 0.24 * h, 0.21 * h) < 1) return 42;
    if (e(x, y, -0.04, 0.26, 0.06, 0.06) < 1) return 48;
    return 35;
  }
  if (e(x, y, 0.06, 0.3, 0.05, 0.05) < 1) return art ? 320 : 170;
  if (e(x, y, -0.12, 0.27, 0.055, 0.05) < 1) return art ? 70 : 130;
  for (const side of [-1, 1])
    if (t > 0.45 && e(x, y, side * 0.33, 0.28, 0.12, 0.09) < 1) return art ? 210 : 160;
  if (t < 0.75 && e(x, y, -0.33, -0.06, 0.42, 0.36 * (1.1 - t * 0.6)) < 1) {
    for (const L of f.lesions)
      if (Math.abs(t - L.t) < L.r * 3 && e(x, y, L.x, L.y, L.r, L.r) < 1) return art ? 95 : 45;
    return art ? 70 : 105;
  }
  if (t < 0.6 && e(x, y, 0.52, -0.05, 0.16, 0.22) < 1) return art ? 120 : 112;
  if (e(x, y, 0.22, -0.12 + t * 0.2, 0.05, 0.04) < 1 || e(x, y, 0.3, 0.05, 0.035, 0.03) < 1)
    return -900;
  if (e(x, y, 0.2, -0.1 + t * 0.2, 0.18, 0.12) < 1) return 25;
  return 30;
}

// MR signal 0..1.
function mr(kind: string, x: number, y: number, t: number, f: Features): number {
  if (kind.startsWith('mr-brain')) {
    const seq = kind.slice(9);
    const s = 0.55 + 0.45 * Math.sin(Math.PI * t);
    const head = e(x, y, 0, 0, 0.7 * s + 0.1, 0.86 * s + 0.08);
    if (head > 1) return 0.02;
    if (head > 0.86) return seq === 't1' ? 0.75 : 0.5;
    if (head > 0.76) return 0.05;
    const csf = ({ t1: 0.12, t2: 0.95, flair: 0.08, dwi: 0.15, swi: 0.5 } as Seq)[seq];
    const wm = ({ t1: 0.72, t2: 0.32, flair: 0.42, dwi: 0.4, swi: 0.55 } as Seq)[seq];
    const gm = ({ t1: 0.5, t2: 0.55, flair: 0.55, dwi: 0.5, swi: 0.45 } as Seq)[seq];
    const v = Math.sin(Math.PI * Math.min(1, Math.max(0, (t - 0.25) / 0.5)));
    for (const side of [-1, 1])
      if (v > 0.05 && e(x, y, side * 0.1, -0.05, 0.06 * v + 0.01, 0.22 * v + 0.01) < 1) return csf;
    if (seq === 'flair') for (const w of f.wmh) if (e(x, y, w.x, w.y, w.r, w.r) < 1) return 0.85;
    if (seq === 'swi')
      for (const vv of f.vessels.slice(0, 18))
        if (e(x, y, (vv.x - 0.5) * 1.1, (vv.y - 0.5) * 1.3, 0.008, 0.008) < 1) return 0.05;
    const inner = e(x, y, 0, 0, 0.5 * s, 0.66 * s);
    const fold = Math.sin(Math.atan2(y, x) * 18 + t * 6) * 0.06;
    return inner + fold < 0.85 ? wm : head > 0.72 + fold ? csf : gm;
  }
  const seq = kind.slice(7);
  const body = e(x, y, 0, 0.06, 0.88, 0.64);
  if (body > 1) return seq === 'dwi' ? 0.03 : 0.01;
  const fat = ({ t2: 0.7, t1: 0.85, t1c: 0.8, hbp: 0.8, dwi: 0.12, adc: 0.25 } as Seq)[seq];
  if (e(x, y, 0, 0.06, 0.79, 0.55) > 1) return fat;
  if (e(x, y, 0, 0.45, 0.1, 0.09) < 1) return 0.2;
  if (e(x, y, 0.06, 0.3, 0.05, 0.05) < 1)
    return ({ t2: 0.05, t1: 0.2, t1c: 0.95, hbp: 0.55, dwi: 0.05, adc: 0.6 } as Seq)[seq];
  if (t < 0.75 && e(x, y, -0.33, -0.06, 0.42, 0.36 * (1.1 - t * 0.6)) < 1) {
    for (const L of f.lesions)
      if (Math.abs(t - L.t) < L.r * 3 && e(x, y, L.x, L.y, L.r, L.r) < 1)
        return ({ t2: 0.8, t1: 0.25, t1c: 0.7, hbp: 0.15, dwi: 0.85, adc: 0.2 } as Seq)[seq];
    return ({ t2: 0.28, t1: 0.55, t1c: 0.6, hbp: 0.78, dwi: 0.3, adc: 0.55 } as Seq)[seq];
  }
  if (t < 0.6 && e(x, y, 0.52, -0.05, 0.16, 0.22) < 1)
    return ({ t2: 0.6, t1: 0.4, t1c: 0.7, hbp: 0.45, dwi: 0.6, adc: 0.45 } as Seq)[seq];
  return ({ t2: 0.4, t1: 0.45, t1c: 0.5, hbp: 0.45, dwi: 0.2, adc: 0.5 } as Seq)[seq];
}

function localizer(head: boolean, x: number, y: number) {
  if (head) {
    const h = e(x, y, 0.05, -0.1, 0.62, 0.72);
    if (h < 1) return h > 0.85 ? 0.75 : e(x, y, 0.1, -0.15, 0.48, 0.55) < 1 ? 0.55 : 0.35;
    return Math.abs(x + 0.05) < 0.18 && y > 0.5 ? 0.45 : 0.02;
  }
  const torso = Math.abs(x) < 0.5 - Math.max(0, y - 0.6) * 0.3 && y > -0.85;
  if (!torso) return Math.abs(x) < 0.12 && y < -0.85 ? 0.5 : 0.02;
  if (Math.abs(x) < 0.05) return 0.9;
  for (const side of [-1, 1]) if (e(x, y, side * 0.24, -0.35, 0.18, 0.38) < 1) return 0.12;
  return 0.55;
}

export const drawSlice = function (
  canvas: HTMLCanvasElement,
  scan: Scan,
  t: number,
  opts?: { size?: number; win?: string; seg?: boolean },
) {
  const size = (opts && opts.size) || 192;
  if (canvas.width !== size) {
    canvas.width = size;
    canvas.height = size;
  }
  const ctx = canvas.getContext('2d')!;
  const kind = scan.kind || 'ct-chest';
  if (kind === 'dose' || kind === 'stub') {
    ctx.fillStyle = '#0b0f19';
    ctx.fillRect(0, 0, size, size);
    ctx.fillStyle = '#cbd5e1';
    ctx.font = `${Math.round(size / 14)}px ui-monospace, monospace`;
    ctx.textAlign = 'center';
    if (kind === 'stub') {
      ctx.fillText('No image data', size / 2, size / 2);
      return;
    }
    ctx.fillText('Dose report', size / 2, size * 0.3);
    ctx.fillStyle = '#64748b';
    for (let i = 0; i < 5; i++)
      ctx.fillRect(
        size * 0.18,
        size * (0.42 + i * 0.09),
        size * (0.64 - (i % 2) * 0.2),
        size * 0.03,
      );
    return;
  }
  const f = features(scan.seed || 7);
  const win = (opts && opts.win) || defaultWindow(scan);
  const isMr = /^(?:mr|loc)/.test(kind);
  const w =
    (isMr ? WINDOWS.mr : WINDOWS.ct).find((x) => x.id === win) ||
    (isMr ? WINDOWS.mr[0] : WINDOWS.ct[0]);
  const img = ctx.createImageData(size, size);
  const noise = mulberry((scan.seed || 7) + Math.round(t * 997));
  const segOn = opts && opts.seg;
  for (let py = 0; py < size; py++) {
    for (let px = 0; px < size; px++) {
      const x = (px / size) * 2 - 1,
        y = (py / size) * 2 - 1;
      let v,
        lesion = false;
      if (kind.startsWith('loc')) v = localizer(kind === 'loc-head', x, y) + (noise() - 0.5) * 0.04;
      else if (isMr)
        v = mr(kind, x, y, t, f) + (noise() - 0.5) * (kind.endsWith('dwi') ? 0.12 : 0.04);
      else {
        const hu = ct(kind, x, y, t, f) + (noise() - 0.5) * 30;
        v = (hu - (w.l - w.w / 2)) / w.w;
        if (segOn && kind.startsWith('ct-abd'))
          for (const L of f.lesions)
            if (
              Math.abs(t - L.t) < L.r * 3 &&
              e(x, y, L.x, L.y, L.r, L.r) < 1 &&
              e(x, y, -0.33, -0.06, 0.42, 0.36 * (1.1 - t * 0.6)) < 1
            )
              lesion = true;
      }
      if (isMr) v = (v - (w.l - w.w / 2)) / w.w;
      const g = Math.max(0, Math.min(255, Math.round(v * 255)));
      const i = (py * size + px) * 4;
      if (lesion) {
        img.data[i] = Math.min(255, 120 + g * 0.6);
        img.data[i + 1] = g * 0.45;
        img.data[i + 2] = g * 0.5;
      } else {
        img.data[i] = g;
        img.data[i + 1] = g;
        img.data[i + 2] = g;
      }
      img.data[i + 3] = 255;
    }
  }
  ctx.putImageData(img, 0, 0);
};

// One tile of an XNAT montage (rows x cols of evenly spaced slices) drawn to fill the canvas.
export const drawTile = function (
  canvas: HTMLCanvasElement,
  image: HTMLImageElement,
  index: number,
  grid: number,
) {
  const size = 512;
  if (canvas.width !== size) {
    canvas.width = size;
    canvas.height = size;
  }
  const ctx = canvas.getContext('2d')!;
  const tw = image.naturalWidth / grid,
    th = image.naturalHeight / grid;
  ctx.fillStyle = '#000';
  ctx.fillRect(0, 0, size, size);
  ctx.imageSmoothingQuality = 'high';
  ctx.drawImage(
    image,
    (index % grid) * tw,
    Math.floor(index / grid) * th,
    tw,
    th,
    0,
    0,
    size,
    size,
  );
};

/** How many of a montage's tiles hold an image. XNAT fills the tiles in order, one per slice, and
    leaves the rest black, so a series with fewer slices than tiles ends in empty ones. */
export function filledTiles(rgba: ArrayLike<number>, width: number, height: number, grid: number) {
  const tw = Math.floor(width / grid),
    th = Math.floor(height / grid);
  for (let t = grid * grid - 1; t > 0; t--) {
    const x0 = (t % grid) * tw,
      y0 = Math.floor(t / grid) * th;
    for (let y = y0; y < y0 + th; y++)
      for (let x = x0; x < x0 + tw; x++) {
        const k = (y * width + x) * 4;
        if (rgba[k] || rgba[k + 1] || rgba[k + 2]) return t + 1;
      }
  }
  return 1;
}

export function montageTiles(image: HTMLImageElement, grid: number) {
  const c = document.createElement('canvas');
  c.width = image.naturalWidth;
  c.height = image.naturalHeight;
  const ctx = c.getContext('2d', { willReadFrequently: true });
  if (!ctx) return grid * grid;
  ctx.drawImage(image, 0, 0);
  try {
    return filledTiles(ctx.getImageData(0, 0, c.width, c.height).data, c.width, c.height, grid);
  } catch {
    return grid * grid;
  }
}
