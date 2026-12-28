/* Links out of Data Explorer: other Scout pages through the launchpad, XNAT's legacy view, and
 XNAT Workstation. */
import type { MouseEvent, ReactNode } from 'react';
import type { Ctx } from './ctx';
import { xnatProject } from './inactive';
import type { Scan, Session } from './types';
import { Icon, Modal, copy, type MenuAction } from './ui';

/** Follows a link as the user's click would: a file to save, a new tab or the top window. */
export function clickLink(
  href: string,
  attrs: Partial<Pick<HTMLAnchorElement, 'download' | 'target' | 'rel'>> = {},
) {
  const a = Object.assign(document.createElement('a'), { href }, attrs);
  document.body.appendChild(a);
  a.click();
  a.remove();
}

const LAUNCHPAD_ACK_MS = 500;

const newTab = (href: string) => clickLink(href, { target: '_blank', rel: 'noopener' });

// Opens another Scout page inside the launchpad when framed. The launchpad answers `scout:opened`
// for a page one of its tiles owns and stays silent otherwise; then the page opens in a new tab.
function openOut(ctx: Ctx, href: string) {
  if (!ctx.api.xnatUrl()) {
    ctx.toast('Opens the legacy view inside the launchpad.');
    return;
  }
  const launchpad = ctx.me.launchpadUrl ? new URL(ctx.me.launchpadUrl).origin : '';
  if (window.parent === window || !launchpad) {
    newTab(href);
    return;
  }
  const done = (opened: boolean) => {
    window.clearTimeout(timer);
    window.removeEventListener('message', onMessage);
    if (!opened) newTab(href);
  };
  const onMessage = (event: MessageEvent) => {
    if (
      event.origin === launchpad &&
      event.data?.type === 'scout:opened' &&
      event.data.href === href
    )
      done(true);
  };
  const timer = window.setTimeout(() => done(false), LAUNCHPAD_ACK_MS);
  window.addEventListener('message', onMessage);
  window.parent.postMessage({ type: 'scout:open', href }, launchpad);
}

const xnatHref = (ctx: Ctx, path: string) => (ctx.api.xnatUrl() || '') + path;
const legacyXnat = (ctx: Ctx) => !!ctx.me.legacyXnat;

/** A link to `path` among XNAT's own pages, shown only to holders of the legacy-xnat role. */
export function LegacyLink({
  ctx,
  path,
  children,
  cls,
}: {
  ctx: Ctx;
  path: string;
  children?: ReactNode;
  cls?: string;
}) {
  if (!legacyXnat(ctx)) return null;
  const href = xnatHref(ctx, path);
  const click = (ev: MouseEvent) => {
    if (!ctx.api.xnatUrl() || (window.parent !== window && ctx.me.launchpadUrl)) {
      ev.preventDefault();
      openOut(ctx, href);
    }
  };
  return (
    <a className={cls || 'btn'} href={href} target="_blank" rel="noopener" onClick={click}>
      {children}
    </a>
  );
}

/** Menu items that open XNAT's own pages at their `path`, none without the legacy-xnat role. */
export const legacyItems = (
  ctx: Ctx,
  items: (Omit<MenuAction, 'onSelect'> & { path: string })[],
): MenuAction[] =>
  legacyXnat(ctx)
    ? items.map(({ path, ...item }) => ({
        ...item,
        onSelect: () => openOut(ctx, xnatHref(ctx, path)),
      }))
    : [];

const WORKSTATION_RELEASES = 'https://github.com/NrgXnat/xnat-workstation/releases/latest';

// Opens XNAT Workstation at a session, in versions that handle xnat-workstation:// links.
export const workstationHref = (ctx: Ctx, s: Session, scan?: Scan) =>
  'xnat-workstation://open?' +
  new URLSearchParams({
    server: ctx.api.xnatUrl(),
    project: xnatProject(s),
    session: s.id,
    ...(scan ? { scan: scan.id } : {}),
  });

// How long the desktop app has to take focus before the page explains what to open by hand.
export const WORKSTATION_FOCUS_MS = 1500;

// Within the click, so the browser lets the page hand the link to the desktop app. In the
// top window: inside the launchpad, its frame-src blocks this frame from opening the link.
export function openWorkstation(ctx: Ctx, s: Session, scan: Scan | undefined, show: () => void) {
  if (!ctx.api.xnatUrl()) {
    show();
    return;
  }
  let opened = false;
  const onBlur = () => {
    opened = true;
  };
  window.addEventListener('blur', onBlur, { once: true });
  clickLink(workstationHref(ctx, s, scan), { target: '_top' });
  window.setTimeout(() => {
    window.removeEventListener('blur', onBlur);
    if (!opened) show();
  }, WORKSTATION_FOCUS_MS);
}

// What to open by hand when the link opened nothing: the XNAT to sign in to and the session.
export function WorkstationModal({
  ctx,
  session,
  scan,
  onClose,
}: {
  ctx: Ctx;
  session: Session;
  scan?: Scan;
  onClose: () => void;
}) {
  const server = ctx.api.xnatUrl();
  const where = `${session.project} › ${session.subjectLabel} › ${session.label}`;
  return (
    <Modal
      title="Open in XNAT Workstation"
      onClose={onClose}
      foot={
        <>
          <a
            className="btn ghost"
            href={WORKSTATION_RELEASES}
            target="_blank"
            rel="noopener noreferrer"
          >
            <Icon name="download" />
            Get XNAT Workstation
          </a>
          <span className="actions">
            {server && (
              <a className="btn" href={workstationHref(ctx, session, scan)} target="_top">
                Open again
              </a>
            )}
            <button className="btn primary" onClick={onClose}>
              Done
            </button>
          </span>
        </>
      }
    >
      <p className="muted" style={{ margin: 0 }}>
        If XNAT Workstation doesn't open this {scan ? 'scan' : 'session'}, open it yourself, then:
      </p>
      <ol className="ws-steps">
        {server && (
          <li>
            <span>Sign in to</span>
            <span className="apipath">
              <span className="trunc">{server}</span>
              <button
                className="btn ghost sm icon"
                style={{ marginLeft: 'auto', width: '28px' }}
                aria-label="Copy the XNAT address"
                onClick={() => copy(server, ctx.toast)}
              >
                <Icon name="copy" />
              </button>
            </span>
          </li>
        )}
        <li>
          <span>{scan ? 'Go to this session, then scan ' + scan.id : 'Go to this session'}</span>
          <span className="apipath">
            <span className="trunc">{where}</span>
            <button
              className="btn ghost sm icon"
              style={{ marginLeft: 'auto', width: '28px' }}
              aria-label="Copy the session label"
              onClick={() => copy(session.label, ctx.toast)}
            >
              <Icon name="copy" />
            </button>
          </span>
        </li>
      </ol>
    </Modal>
  );
}
