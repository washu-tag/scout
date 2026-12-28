import { useEffect, useRef, useState, type PointerEvent } from 'react';
import type { Viewer, ViewState } from './cornerstone';
import type { Ctx } from './ctx';
import { presetsFor, viewable } from './dicom';
import type { ImageSource, Scan, Session } from './types';
import { Icon } from './ui';

type Status = 'loading' | 'ready' | 'none' | 'failed';

/**
 * A scan's images: scroll through the slices, window/level, zoom and pan. With `preload` it loads
 * the image it opens on, then the rest of the series, or of a long one the images near the one
 * shown. Without it, it shows XNAT's snapshot of the scan, leaving the wheel to the page, until
 * someone clicks it, presses a key or uses its controls; then it loads the image shown, and the
 * rest once someone moves.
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
  const stage = useRef<HTMLDivElement>(null);
  const host = useRef<HTMLDivElement>(null);
  const viewer = useRef<Viewer | null>(null);
  const waiting = useRef<((v: Viewer) => void) | null>(null);
  const drag = useRef<{ x: number; y: number; mode: 'wl' | 'pan' | 'zoom' } | null>(null);
  const [snapshot, setSnapshot] = useState(() =>
    preload || !viewable(scan) ? null : ctx.api.snapshot(session.id, scan),
  );
  const [shown, setShown] = useState(false);
  const [started, setStarted] = useState(!snapshot);
  const [source, setSource] = useState<ImageSource | null>(null);
  const [view, setView] = useState<ViewState | null>(null);
  const [status, setStatus] = useState<Status>(viewable(scan) ? 'loading' : 'none');
  const listed = !source ? 0 : 'urls' in source ? source.urls.length : source.count;
  // A single file may hold many frames, which only the viewer counts.
  const count = view ? view.count : listed > 1 ? listed : 0;
  const index = view ? view.index : Math.floor(count / 2);
  const preview = status === 'loading' && !!snapshot && shown;
  const shows = (status === 'ready' && !!view) || preview;

  useEffect(() => {
    if (!viewable(scan)) return undefined;
    let gone = false;
    ctx.api.images(session.id, scan).then(
      (found) => {
        if (gone) return;
        if (found) setSource(found);
        else setStatus('none');
      },
      () => {
        if (!gone) setStatus('failed');
      },
    );
    return () => {
      gone = true;
    };
  }, [ctx.api, session.id, scan]);

  useEffect(() => {
    const el = host.current;
    if (!el || !source || !started) return undefined;
    let gone = false;
    let opened: Viewer | null = null;
    (async () => {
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
      const then = waiting.current;
      waiting.current = null;
      if (then) then(opened);
    })().catch(() => {
      if (!gone) setStatus('failed');
    });
    return () => {
      gone = true;
      viewer.current = null;
      if (opened) opened.destroy();
    };
  }, [source, started, preload]);

  // Until the images have loaded, the last thing someone asks for waits for them.
  const act = (f: (v: Viewer) => void) => {
    if (viewer.current) return f(viewer.current);
    if (status !== 'loading') return;
    waiting.current = f;
    setStarted(true);
  };
  const go = (i: number) => act((v) => v.go(i));
  useEffect(() => {
    const el = stage.current;
    if (!el) return undefined;
    const wheel = (ev: WheelEvent) => {
      if (!viewer.current && (!started || status !== 'loading')) return;
      ev.preventDefault();
      const by = ev.deltaY > 0 ? 1 : -1;
      act((v) => v.step(by));
    };
    el.addEventListener('wheel', wheel, { passive: false });
    return () => el.removeEventListener('wheel', wheel);
  });

  const down = (ev: PointerEvent<HTMLDivElement>) => {
    if (!viewer.current) return act(() => {});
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
        ref={stage}
        tabIndex={0}
        aria-label={
          shows && count ? `Image ${index + 1} of ${count}, scan ${scan.id}` : `Scan ${scan.id}`
        }
        onPointerDown={down}
        onPointerMove={move}
        onPointerUp={() => {
          drag.current = null;
        }}
        onContextMenu={(ev) => ev.preventDefault()}
        onKeyDown={(ev) => {
          const keys: Record<string, (v: Viewer) => void> = {
            ArrowDown: (v) => v.step(1),
            ArrowRight: (v) => v.step(1),
            ArrowUp: (v) => v.step(-1),
            ArrowLeft: (v) => v.step(-1),
            PageDown: (v) => v.step(10),
            PageUp: (v) => v.step(-10),
            Home: (v) => v.go(0),
            End: (v) => v.go(Infinity),
            '+': (v) => v.zoomBy(1.25),
            '=': (v) => v.zoomBy(1.25),
            '-': (v) => v.zoomBy(0.8),
          };
          const f = keys[ev.key];
          if (!f || (!viewer.current && status !== 'loading')) return;
          ev.preventDefault();
          act(f);
        }}
      >
        <div className="stage-img" ref={host} />
        {snapshot && status === 'loading' && (
          <img
            className="stage-snap"
            src={snapshot}
            alt=""
            draggable={false}
            onLoad={() => setShown(true)}
            onError={() => {
              setSnapshot(null);
              setStarted(true);
            }}
          />
        )}
        {status === 'loading' && !preview && <span className="ov tl">Loading…</span>}
        {status === 'none' && <span className="ov tl">No images to show.</span>}
        {status === 'failed' && <span className="ov tl">Couldn't load the images.</span>}
        {shows && (
          <>
            <span className="ov tl">
              {session.label}
              <br />
              {scan.id}
              {' · '}
              {scan.desc}
            </span>
            {count > 0 && (
              <span className="ov tr num">
                {index + 1}
                {' / '}
                {count}
              </span>
            )}
            {view ? (
              view.loading && (
                <span className="ov bl num">
                  {'Loading '}
                  {view.loaded}
                  {' / '}
                  {count}
                </span>
              )
            ) : (
              <span className="ov bl">{started ? 'Loading…' : 'Click to scroll images'}</span>
            )}
            <span className="ov br">{scan.modality || session.modality}</span>
          </>
        )}
      </div>
      {shows && count > 1 && (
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
      {shows && (
        <div className="v-bar">
          {view && (
            <span className="num v-read">
              {`W ${view.width} · L ${view.center} · ${view.zoom.toFixed(1)}×`}
            </span>
          )}
          {presets.length > 0 && (
            <span className="chips" role="group" aria-label="Window">
              {presets.map((p) => {
                const on = !!view && view.width === p.width && view.center === p.center;
                return (
                  <button
                    key={p.id}
                    className={`chip sm${on ? ' on' : ''}`}
                    aria-pressed={on}
                    onClick={() => act((v) => v.preset(p.width, p.center))}
                  >
                    {p.label}
                  </button>
                );
              })}
            </span>
          )}
          <span className="v-tools">
            <button
              className="btn ghost sm icon"
              aria-label="Zoom out"
              title="Zoom out"
              onClick={() => act((v) => v.zoomBy(0.8))}
            >
              <Icon name="minus" />
            </button>
            <button
              className="btn ghost sm icon"
              aria-label="Zoom in"
              title="Zoom in"
              onClick={() => act((v) => v.zoomBy(1.25))}
            >
              <Icon name="plus" />
            </button>
            <button className="btn ghost sm" onClick={() => act((v) => v.reset())}>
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
