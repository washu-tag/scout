/* The user's downloads: each one started from the download dialog, as the server logged it and
 as an open download tab reports it, with a way back to the ones still going. */
import { useEffect, useMemo, useState } from 'react';
import type { CSSProperties } from 'react';
import type { Ctx } from './ctx';
import {
  FINAL,
  RECENT,
  downloadArchive,
  going,
  here,
  isLive,
  leftText,
  openDownloadTab,
  planOf,
  useDownloadFeed,
  type Feed,
  type FeedMessage,
} from './downloads';
import { fmt } from './format';
import { errorText } from './http';
import type { DownloadMode, DownloadRecord, DownloadStatus, Tone } from './types';
import { Failed, Icon, Loading, Pill, Tile, useLoad } from './ui';

const MODES: Record<DownloadMode, [string, string, Tone]> = {
  folder: ['To a folder', 'folder', 'indigo'],
  parts: ['Zip parts', 'download', 'cyan'],
  zip: ['One zip', 'download', 'cyan'],
  part: ['Zip part', 'download', 'cyan'],
};
const STATES: Record<DownloadStatus, [string, Tone]> = {
  started: ['Started', 'slate'],
  listing: ['Listing files', 'indigo'],
  ready: ['Waiting to start', 'amber'],
  running: ['Downloading', 'indigo'],
  paused: ['Paused', 'amber'],
  done: ['Finished', 'emerald'],
  cancelled: ['Cancelled', 'slate'],
  failed: ['Failed', 'rose'],
};
type Row = DownloadRecord & Partial<FeedMessage> & { live?: boolean };

const isZip = (d: DownloadRecord) => d.mode === 'zip' || d.mode === 'part';
// What is known of a download: a zip is the browser's once handed over, and a folder or parts
// download with no page open has stopped, whatever it last reported.
export function rowStatus(d: DownloadRecord, live: boolean): [string, Tone] {
  if (isZip(d)) return ['Sent to your browser', 'slate'];
  const s = d.status || 'started';
  if (!live && (s === 'running' || s === 'listing')) return ['Stopped', 'amber'];
  if (!live && (s === 'started' || s === 'ready')) return ['Not started', 'slate'];
  return STATES[s] || STATES.started;
}
export const reopenLabel = (d: DownloadRecord) =>
  d.status === 'done'
    ? 'Open'
    : d.status === 'cancelled'
      ? 'Start again'
      : d.filesDone || d.bytesDone
        ? 'Resume'
        : 'Start';
// A finished or cancelled download is never live, even while its page is still open, and shows
// as ended once its page has said so.
export function withFeed(d: DownloadRecord, feed: Feed, now = Date.now()): Row {
  const m = feed.messages.get(d.id);
  if (!(m && FINAL.has(m.status)) && !isLive(feed, d.id, now)) return d;
  const r: Row = { ...d, ...m };
  return { ...r, live: !FINAL.has(r.status || 'started') };
}
// Downloads of the same sessions and choices, numbered oldest first, for those made more than once.
export function attempts(list: DownloadRecord[]) {
  const groups = new Map<string, DownloadRecord[]>();
  for (const d of list) {
    const k = JSON.stringify([
      isZip(d) ? 'zip' : d.mode,
      [...d.sessions].sort(),
      [...d.scanTypes].sort(),
      [...d.formats].sort(),
      d.layout,
      d.simplified,
    ]);
    groups.set(k, [...(groups.get(k) || []), d]);
  }
  const out = new Map<string, [number, number]>();
  for (const g of groups.values())
    if (g.length > 1)
      [...g]
        .sort((a, b) => String(a.created).localeCompare(String(b.created)))
        .forEach((d, i) => out.set(d.id, [i + 1, g.length]));
  return out;
}

export function DownloadsPage({ ctx }: { ctx: Ctx }) {
  const feed = useDownloadFeed();
  const [rev, setRev] = useState(0);
  // Loaded again whenever a download starts or stops, for what its tab saved.
  const list = useLoad(() => ctx.api.listDownloads(), [], { refresh: `${rev} ${going(feed)}` });
  useEffect(() => {
    const t = setInterval(() => setRev((n) => n + 1), 15000);
    return () => clearInterval(t);
  }, []);
  const again = async (d: Row) => {
    const name = `data-explorer-${d.sessions.length}-sessions.zip`;
    try {
      const { href } = await downloadArchive(ctx, planOf(d), name);
      ctx.toast(href ? 'The zip is downloading.' : 'Sample data has no files.');
      setRev((n) => n + 1);
    } catch (e) {
      ctx.toast(errorText(e));
    }
  };
  const rows = (list.data || []).map((d) => withFeed(d, feed));
  const tries = attempts(list.data || []);
  return (
    <div className="wrap dm-list">
      {list.loading && !list.data && <Loading what="your downloads" />}
      {list.error && <Failed error={list.error} />}
      {list.data &&
        (rows.length ? (
          <div className="panel dlr-list">
            {rows.map((d) => {
              const [modeLabel, icon, tone] = MODES[d.mode] || MODES.zip;
              const [label, stTone] = rowStatus(d, !!d.live);
              const pct =
                d.bytesTotal && d.status !== 'done'
                  ? Math.min(100, Math.floor((100 * (d.bytesDone || 0)) / d.bytesTotal))
                  : null;
              const left = d.live && d.status === 'running' ? leftText(d.left) : '';
              const n = (d.sessions || []).length;
              const attempt = tries.get(d.id);
              const meta = [
                modeLabel,
                fmt.rel(d.created),
                d.size ? fmt.bytes(d.size) : d.bytesTotal ? fmt.bytes(d.bytesTotal) : '',
                attempt ? `attempt ${attempt[0]} of ${attempt[1]}` : '',
                d.live && !here.has(d.id)
                  ? d.status === 'running' || d.status === 'listing'
                    ? 'running in another tab'
                    : 'open in another tab'
                  : '',
              ];
              return (
                <div key={d.id} className="dlr">
                  <Tile tone={tone} icon={icon} />
                  <span className="row-main">
                    <span className="dlr-title">
                      {fmt.plural(n, 'session')}
                      <span className="muted">
                        {' · '}
                        {(d.formats || []).join(', ')}
                        {' · '}
                        {(d.scanTypes || []).length > 2
                          ? fmt.plural(d.scanTypes.length, 'scan type')
                          : (d.scanTypes || []).join(', ')}
                      </span>
                    </span>
                    <span className="row-l2">{meta.filter(Boolean).join(' · ')}</span>
                  </span>
                  <span className="dlr-state">
                    <span className="dlr-line">
                      <Pill tone={stTone} dot>
                        {label}
                        {d.live && d.status === 'listing'
                          ? ` ${d.filesDone || 0} of ${d.filesTotal || 0}`
                          : ''}
                      </Pill>
                      {pct != null && (
                        <span className="muted num trunc">
                          {left ? `${pct}% · ${left}` : `${pct}%`}
                        </span>
                      )}
                    </span>
                    {pct != null && (
                      <span className="progress dlr-bar">
                        <i style={{ width: pct + '%' }} />
                      </span>
                    )}
                  </span>
                  <span className="actions dlr-actions">
                    {d.mode === 'folder' || d.mode === 'parts' ? (
                      here.has(d.id) ? (
                        <button
                          className="btn sm"
                          onClick={() => ctx.nav({ view: 'download', download: d.id })}
                        >
                          Show
                        </button>
                      ) : d.live ? null : (
                        <button className="btn sm" onClick={() => openDownloadTab(ctx, d.id)}>
                          {reopenLabel(d)}
                        </button>
                      )
                    ) : (
                      <button className="btn sm" onClick={() => again(d)}>
                        Download again
                      </button>
                    )}
                    <button
                      className="btn sm ghost"
                      title="Select these sessions"
                      onClick={() => {
                        ctx.toggleSel(d.sessions, true);
                        ctx.toast(`Selected ${fmt.plural(n, 'session')}.`);
                      }}
                    >
                      Select
                    </button>
                  </span>
                </div>
              );
            })}
          </div>
        ) : (
          <div className="panel empty">
            <Tile tone="slate" icon="download" />
            <span>
              No downloads yet. Select sessions anywhere in Data Explorer and choose Download.
            </span>
          </div>
        ))}
    </div>
  );
}

// Each download's last running report, kept until it ends or goes quiet for RECENT. A page that
// can't see the download tab's lock loses the download between reports, and a pause or retry
// reports without progress; neither should flip the top bar back to "Downloads".
type Kept = Map<string, { m: FeedMessage; at: number }>;
const keepRunning = (prev: Kept, feed: Feed): Kept => {
  const next = new Map(prev);
  for (const m of feed.messages.values()) {
    const k = next.get(m.id);
    if (FINAL.has(m.status)) next.delete(m.id);
    else if (m.status === 'running' && m.bytesTotal) next.set(m.id, { m, at: m.heard });
    else if (k) next.set(m.id, { m: k.m, at: m.heard });
  }
  return next;
};
function useSteadyRunning(feed: Feed) {
  const [seen, setSeen] = useState(feed);
  const [kept, setKept] = useState<Kept>(() => keepRunning(new Map(), feed));
  if (seen !== feed) {
    setSeen(feed);
    setKept(keepRunning(kept, feed));
  }
  useEffect(() => {
    if (!kept.size) return undefined;
    const due = Math.min(...[...kept.values()].map((k) => k.at)) + RECENT - Date.now();
    const t = setTimeout(
      () => {
        const now = Date.now();
        setKept((cur) => {
          const next = new Map([...cur].filter(([, k]) => now - k.at < RECENT));
          return next.size === cur.size ? cur : next;
        });
      },
      Math.max(0, due) + 1,
    );
    return () => clearTimeout(t);
  }, [kept]);
  return useMemo(() => [...kept.values()].map((k) => k.m), [kept]);
}

// In the top bar: shows progress while a download runs in another tab, and opens the list.
export function DownloadsButton({ ctx }: { ctx: Ctx }) {
  const feed = useDownloadFeed();
  const active = [...feed.messages.values()].filter(
    (m) => isLive(feed, m.id) && !FINAL.has(m.status),
  );
  const running = useSteadyRunning(feed);
  const pct = running.length
    ? Math.floor(
        (100 * running.reduce((a, m) => a + (m.bytesDone || 0), 0)) /
          running.reduce((a, m) => a + (m.bytesTotal || 0), 0),
      )
    : null;
  return (
    <button
      className={`btn dlbtn${active.length || running.length ? ' on' : ''}`}
      onClick={() => ctx.nav({ view: 'downloads' })}
      aria-label={pct != null ? `Downloads, ${pct}% done` : 'Downloads'}
      title="Downloads"
    >
      {pct != null ? (
        <>
          <span className="dl-ring" style={{ '--p': pct } as CSSProperties} aria-hidden="true" />
          <span className="num">{pct}%</span>
        </>
      ) : (
        <>
          <Icon name="download" />
          <span className="tl">Downloads</span>
        </>
      )}
    </button>
  );
}
