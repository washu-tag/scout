import { useEffect, useRef, useState, type PointerEvent } from 'react';
import type { Viewer, ViewState } from './cornerstone';
import type { Ctx } from './ctx';
import { presetsFor, viewable } from './dicom';
import type { Scan, Session } from './types';
import { Icon } from './ui';

type Status = 'loading' | 'ready' | 'none' | 'failed';

/**
 * A scan's images: scroll through the slices, window/level, zoom and pan. It loads the image it
 * opens on, then the rest of the series, or of a long one the images near the one shown: with
 * `preload` straight away, and otherwise once someone moves.
 */
export function ImageViewer(props: {
  ctx: Ctx;
  session: Session;
  scan: Scan;
  onScanPage?: () => void;
  preload?: boolean;
}) {
  return <Stage key={`${props.session.id}/${props.scan.id}`} {...props} />;
}

function Stage({
  ctx,
  session,
  scan,
  onScanPage,
  preload,
}: {
  ctx: Ctx;
  session: Session;
  scan: Scan;
  onScanPage?: () => void;
  preload?: boolean;
}) {
  const host = useRef<HTMLDivElement>(null);
  const viewer = useRef<Viewer | null>(null);
  const drag = useRef<{ x: number; y: number; mode: 'wl' | 'pan' | 'zoom' } | null>(null);
  const [view, setView] = useState<ViewState | null>(null);
  const [status, setStatus] = useState<Status>(viewable(scan) ? 'loading' : 'none');
  const index = view ? view.index : 0;
  const count = view ? view.count : 0;

  useEffect(() => {
    const el = host.current;
    if (!el || !viewable(scan)) return undefined;
    let gone = false;
    let opened: Viewer | null = null;
    (async () => {
      const source = await ctx.api.images(session.id, scan);
      if (gone) return;
      if (!source) return setStatus('none');
      const cs = await import('./cornerstone');
      if (gone) return;
      opened = await cs.open(
        el,
        source,
        (s) => {
          if (!gone) setView(s);
        },
        { preload },
      );
      if (gone) return opened.destroy();
      viewer.current = opened;
      setStatus('ready');
    })().catch(() => {
      if (!gone) setStatus('failed');
    });
    return () => {
      gone = true;
      viewer.current = null;
      if (opened) opened.destroy();
    };
  }, [ctx.api, session.id, scan, preload]);

  const go = (i: number) => viewer.current && viewer.current.go(i);
  useEffect(() => {
    const el = host.current;
    if (!el) return undefined;
    const wheel = (ev: WheelEvent) => {
      if (!viewer.current) return;
      ev.preventDefault();
      viewer.current.step(ev.deltaY > 0 ? 1 : -1);
    };
    el.addEventListener('wheel', wheel, { passive: false });
    return () => el.removeEventListener('wheel', wheel);
  });

  const down = (ev: PointerEvent<HTMLDivElement>) => {
    if (!viewer.current) return;
    drag.current = {
      x: ev.clientX,
      y: ev.clientY,
      mode:
        ev.button === 1 || ev.shiftKey
          ? 'pan'
          : ev.button === 2 || ev.ctrlKey || ev.metaKey
            ? 'zoom'
            : 'wl',
    };
    ev.currentTarget.setPointerCapture(ev.pointerId);
  };
  const move = (ev: PointerEvent<HTMLDivElement>) => {
    const d = drag.current;
    const v = viewer.current;
    if (!d || !v) return;
    const dx = ev.clientX - d.x;
    const dy = ev.clientY - d.y;
    d.x = ev.clientX;
    d.y = ev.clientY;
    if (d.mode === 'pan') v.panBy(dx, dy);
    else if (d.mode === 'zoom') v.zoomBy(Math.exp(-dy / 200));
    else v.windowBy(dx, dy);
  };

  const presets = presetsFor(scan.modality || session.modality);
  return (
    <div className="viewer">
      <div
        className="stage"
        tabIndex={0}
        aria-label={
          status === 'ready' ? `Image ${index + 1} of ${count}, scan ${scan.id}` : `Scan ${scan.id}`
        }
        onPointerDown={down}
        onPointerMove={move}
        onPointerUp={() => {
          drag.current = null;
        }}
        onContextMenu={(ev) => ev.preventDefault()}
        onKeyDown={(ev) => {
          const v = viewer.current;
          if (!v) return;
          const keys: Record<string, () => void> = {
            ArrowDown: () => v.step(1),
            ArrowRight: () => v.step(1),
            ArrowUp: () => v.step(-1),
            ArrowLeft: () => v.step(-1),
            PageDown: () => v.step(10),
            PageUp: () => v.step(-10),
            Home: () => go(0),
            End: () => go(count - 1),
            '+': () => v.zoomBy(1.25),
            '=': () => v.zoomBy(1.25),
            '-': () => v.zoomBy(0.8),
          };
          const act = keys[ev.key];
          if (!act) return;
          ev.preventDefault();
          act();
        }}
      >
        <div className="stage-img" ref={host} />
        {status === 'loading' && <span className="ov tl">Loading…</span>}
        {status === 'none' && <span className="ov tl">No images to show.</span>}
        {status === 'failed' && <span className="ov tl">Couldn't load the images.</span>}
        {status === 'ready' && view && (
          <>
            <span className="ov tl">
              {session.label}
              <br />
              {scan.id}
              {' · '}
              {scan.desc}
            </span>
            <span className="ov tr num">
              {index + 1}
              {' / '}
              {count}
            </span>
            {view.loading && (
              <span className="ov bl num">
                {'Loading '}
                {view.loaded}
                {' / '}
                {count}
              </span>
            )}
            <span className="ov br">{scan.modality || session.modality}</span>
          </>
        )}
      </div>
      {status === 'ready' && view && count > 1 && (
        <div className="scrub">
          <label className="sr" htmlFor={`slice-${scan.id}`}>
            Image
          </label>
          <input
            id={`slice-${scan.id}`}
            type="range"
            min="0"
            max={count - 1}
            value={index}
            onChange={(ev) => go(+ev.target.value)}
          />
        </div>
      )}
      {status === 'ready' && view && (
        <div className="v-bar">
          <span className="num v-read">
            {`W ${view.width} · L ${view.center} · ${view.zoom.toFixed(1)}×`}
          </span>
          {presets.length > 0 && (
            <span className="chips" role="group" aria-label="Window">
              {presets.map((p) => (
                <button
                  key={p.id}
                  className={`chip sm${view.width === p.width && view.center === p.center ? ' on' : ''}`}
                  aria-pressed={view.width === p.width && view.center === p.center}
                  onClick={() => viewer.current && viewer.current.preset(p.width, p.center)}
                >
                  {p.label}
                </button>
              ))}
            </span>
          )}
          <span className="v-tools">
            <button
              className="btn ghost sm icon"
              aria-label="Zoom out"
              title="Zoom out"
              onClick={() => viewer.current && viewer.current.zoomBy(0.8)}
            >
              <Icon name="minus" />
            </button>
            <button
              className="btn ghost sm icon"
              aria-label="Zoom in"
              title="Zoom in"
              onClick={() => viewer.current && viewer.current.zoomBy(1.25)}
            >
              <Icon name="plus" />
            </button>
            <button
              className="btn ghost sm"
              onClick={() => viewer.current && viewer.current.reset()}
            >
              Reset
            </button>
            {onScanPage && (
              <button className="btn sm" onClick={onScanPage}>
                Scan page
              </button>
            )}
          </span>
        </div>
      )}
    </div>
  );
}
