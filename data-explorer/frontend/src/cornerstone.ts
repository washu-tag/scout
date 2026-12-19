/* Cornerstone3D behind the image viewer. Loaded only when a viewer first shows, so pages without
   one don't download it. Every viewer shares one rendering engine and so one WebGL context. */
import {
  Enums,
  RenderingEngine,
  imageLoader,
  init as initCore,
  metaData,
  utilities,
  type Types,
} from '@cornerstonejs/core';
import { init as initLoader, wadouri } from '@cornerstonejs/dicom-image-loader';
import { utilities as metadata } from '@cornerstonejs/metadata';
import type { ImageSource } from './types';

export interface ViewState {
  index: number;
  count: number;
  loaded: number;
  width: number;
  center: number;
  zoom: number;
}

export interface Viewer {
  go(index: number): void;
  /** Moves by ``delta`` images from the one it last went to, shown yet or not. */
  step(delta: number): void;
  windowBy(dx: number, dy: number): void;
  preset(width: number, center: number): void;
  zoomBy(factor: number): void;
  panBy(dx: number, dy: number): void;
  reset(): void;
  destroy(): void;
}

const SAMPLE = 'sample';
const PREFETCH = 6;
// Millimetres along the slice normal.
const SAME_POSITION = 0.01;
const samples = new Map<string, (i: number) => ArrayBuffer>();
let engine: RenderingEngine | null = null;
let made = 0;

function start() {
  if (engine) return engine;
  // Its fidelity indicator adds a <style> element, which the page's CSP refuses.
  initCore({ dangerouslyDisableFidelityIndicator: true, debug: {} });
  initLoader({ maxWebWorkers: Math.max(1, Math.min(4, (navigator.hardwareConcurrency || 2) / 2)) });
  imageLoader.registerImageLoader(SAMPLE, (imageId: string) => ({
    promise: (async () => {
      const [key, i] = imageId.slice(SAMPLE.length + 1).split('#');
      const make = samples.get(key);
      if (!make) throw new Error('This sample series is no longer open.');
      await metadata.addDicomPart10Instance(imageId, make(+i));
      return wadouri.loadImageFromNaturalizedMetadata(imageId).promise;
    })(),
  }));
  engine = new RenderingEngine('data-explorer');
  return engine;
}

const along = (id: string) => {
  const plane = metaData.get('imagePlaneModule', id) as
    | { imagePositionPatient?: number[]; rowCosines?: number[]; columnCosines?: number[] }
    | undefined;
  const p = plane?.imagePositionPatient;
  const r = plane?.rowCosines;
  const c = plane?.columnCosines;
  if (p && r && c) {
    const n = [r[1] * c[2] - r[2] * c[1], r[2] * c[0] - r[0] * c[2], r[0] * c[1] - r[1] * c[0]];
    return p[0] * n[0] + p[1] * n[1] + p[2] * n[2];
  }
  const general = metaData.get('generalImageModule', id) as { instanceNumber?: number } | undefined;
  return general?.instanceNumber ?? null;
};

/**
 * Images in slice order once their headers are read, running the way most of them ran as they
 * loaded, and smallest first when they don't lean either way; null when some can't be placed,
 * or when the series holds more than one image at a position, as repeated acquisitions and
 * multi-echo or diffusion series do, so it keeps the order it loaded in.
 */
function sorted(ids: string[]) {
  const keyed = ids.map((id) => [id, along(id)] as const);
  if (keyed.some(([, k]) => k == null)) return null;
  const at = keyed.map(([, k]) => k!).sort((a, b) => a - b);
  if (at.some((k, i) => i > 0 && k - at[i - 1] < SAME_POSITION)) return null;
  const trend = keyed.slice(1).reduce((s, [, k], i) => s + Math.sign(k! - keyed[i][1]!), 0);
  const dir = trend < 0 ? -1 : 1;
  return [...keyed].sort((a, b) => dir * (a[1]! - b[1]!)).map(([id]) => id);
}

export async function open(
  element: HTMLDivElement,
  source: ImageSource,
  onState: (s: ViewState) => void,
): Promise<Viewer> {
  const re = start();
  const viewportId = `viewer-${++made}`;
  let key = '';
  let ids: string[];
  if ('urls' in source) ids = source.urls.map((u) => `wadouri:${u}`);
  else {
    key = viewportId;
    samples.set(key, source.image);
    ids = Array.from({ length: source.count }, (_, i) => `${SAMPLE}:${key}#${i}`);
  }
  re.enableElement({
    viewportId,
    type: Enums.ViewportType.STACK,
    element,
    defaultOptions: { background: [0, 0, 0] as Types.Point3 },
  });
  const vp = re.getViewport(viewportId) as Types.IStackViewport;
  let closed = false;
  let loaded = 0;
  const report = () => {
    if (closed) return;
    const range = vp.getProperties().voiRange;
    const wl = range
      ? utilities.windowLevel.toWindowLevel(range.lower, range.upper)
      : { windowWidth: 0, windowCenter: 0 };
    onState({
      index: vp.getCurrentImageIdIndex(),
      count: ids.length,
      loaded,
      width: Math.round(wl.windowWidth),
      center: Math.round(wl.windowCenter),
      zoom: vp.getZoom(),
    });
  };
  for (const e of [
    Enums.Events.STACK_NEW_IMAGE,
    Enums.Events.VOI_MODIFIED,
    Enums.Events.CAMERA_MODIFIED,
  ])
    element.addEventListener(e, report);
  const resize = new ResizeObserver(() => re.resize(true, true));
  resize.observe(element);
  const cleanup = () => {
    closed = true;
    resize.disconnect();
    for (const e of [
      Enums.Events.STACK_NEW_IMAGE,
      Enums.Events.VOI_MODIFIED,
      Enums.Events.CAMERA_MODIFIED,
    ])
      element.removeEventListener(e, report);
    re.disableElement(viewportId);
    if (key) samples.delete(key);
  };

  try {
    // The stack shows a black image for one it can't load, so the first is loaded here, to fail.
    await imageLoader.loadAndCacheImage(ids[Math.floor(ids.length / 2)]);
    await vp.setStack(ids, Math.floor(ids.length / 2));
    const frames = Number(
      (metaData.get('generalImageModule', ids[0]) as { numberOfFrames?: number } | undefined)
        ?.numberOfFrames,
    );
    if (ids.length === 1 && frames > 1) {
      ids = Array.from({ length: frames }, (_, i) => `${ids[0]}?frame=${i + 1}`);
      await vp.setStack(ids, Math.floor(frames / 2));
    }
  } catch (error) {
    cleanup();
    throw error;
  }
  vp.render();
  loaded = 1;
  report();
  const opening = vp.getProperties().voiRange;
  let target = vp.getCurrentImageIdIndex();
  const go = (index: number) => {
    if (closed) return;
    target = Math.max(0, Math.min(ids.length - 1, index));
    void vp.setImageIdIndex(target);
  };

  // The rest of the series outward from the middle, then into slice order.
  void (async () => {
    const mid = vp.getCurrentImageIdIndex();
    const queue = ids
      .map((id, i) => [id, Math.abs(i - mid)] as const)
      .sort((a, b) => a[1] - b[1])
      .map(([id]) => id)
      .slice(1);
    const next = async (): Promise<void> => {
      const id = queue.shift();
      if (!id || closed) return;
      await imageLoader.loadAndCacheImage(id).catch(() => null);
      loaded++;
      report();
      return next();
    };
    await Promise.all(Array.from({ length: PREFETCH }, next));
    if (closed) return;
    const order = sorted(ids);
    if (order && order.some((id, i) => id !== ids[i])) {
      target = order.indexOf(ids[target]);
      const { voiRange } = vp.getProperties();
      const camera = vp.getCamera();
      ids = order;
      await vp.setStack(ids, target);
      if (voiRange) vp.setProperties({ voiRange });
      vp.setCamera(camera);
      vp.render();
      report();
    }
  })();

  return {
    go,
    step: (delta) => go(target + delta),
    windowBy: (dx, dy) => {
      const range = vp.getProperties().voiRange;
      if (!range) return;
      const { windowWidth, windowCenter } = utilities.windowLevel.toWindowLevel(
        range.lower,
        range.upper,
      );
      const k = Math.max(0.5, windowWidth / 256);
      vp.setProperties({
        voiRange: utilities.windowLevel.toLowHighRange(
          Math.max(1, windowWidth + dx * k),
          windowCenter + dy * k,
        ),
      });
      vp.render();
    },
    preset: (width, center) => {
      vp.setProperties({ voiRange: utilities.windowLevel.toLowHighRange(width, center) });
      vp.render();
    },
    zoomBy: (factor) => {
      vp.setZoom(Math.max(0.25, Math.min(16, vp.getZoom() * factor)));
      vp.render();
    },
    panBy: (dx, dy) => {
      const a = vp.canvasToWorld([0, 0]);
      const b = vp.canvasToWorld([dx, dy]);
      const { focalPoint, position } = vp.getCamera();
      if (!focalPoint || !position) return;
      const d = [a[0] - b[0], a[1] - b[1], a[2] - b[2]];
      vp.setCamera({
        focalPoint: focalPoint.map((v, i) => v + d[i]) as Types.Point3,
        position: position.map((v, i) => v + d[i]) as Types.Point3,
      });
      vp.render();
    },
    reset: () => {
      vp.resetCamera();
      vp.resetProperties();
      if (opening) vp.setProperties({ voiRange: opening });
      vp.render();
    },
    destroy: cleanup,
  };
}
