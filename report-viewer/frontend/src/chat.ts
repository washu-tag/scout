import { filterClauses, type FilterState } from './api/client';

let _chatOrigin = '';

export function setChatOrigin(origin: string): void {
  _chatOrigin = origin;
}

export function chatOrigin(): string {
  return _chatOrigin;
}

export function chatUrl(chatId: string): string {
  return `${_chatOrigin}/c/${encodeURIComponent(chatId)}`;
}

// `input:prompt` not `:submit`: OWUI's auto-submit requires real
// same-origin between iframe and chat, which Scout's dedicated
// subdomain doesn't satisfy. Filling the composer avoids the
// per-click confirmation dialog.
export function submitChatPrompt(text: string): void {
  if (window.parent === window || !_chatOrigin) return;
  // An enlarged viewer hides the composer this fills.
  if (document.fullscreenElement) void document.exitFullscreen();
  if (_filled) void requestViewerFill(false);
  window.parent.postMessage({ type: 'input:prompt', text }, _chatOrigin);
}

// Chat's page script (open-webui files/viewer-fill.js) answers whether this
// viewer now covers chat's page; no answer means it can't.
const FILL_ANSWER_MS = 300;
let _filled = false;
const _fillListeners = new Set<(filled: boolean) => void>();

export function isViewerFilled(): boolean {
  return _filled;
}

export function onViewerFillChange(listener: (filled: boolean) => void): () => void {
  _fillListeners.add(listener);
  return () => {
    _fillListeners.delete(listener);
  };
}

export function requestViewerFill(fill: boolean): Promise<boolean> {
  const origin = _chatOrigin;
  if (window.parent === window || !origin) return Promise.resolve(false);
  return new Promise((resolve) => {
    const done = (filled: boolean) => {
      clearTimeout(timer);
      window.removeEventListener('message', onMessage);
      _filled = filled;
      _fillListeners.forEach((l) => l(filled));
      resolve(filled);
    };
    const onMessage = (e: MessageEvent) => {
      if (e.source !== window.parent || e.origin !== origin) return;
      if (e.data?.type === 'scout:viewer-fill') done(e.data.fill === true);
    };
    const timer = setTimeout(() => done(false), FILL_ANSWER_MS);
    window.addEventListener('message', onMessage);
    window.parent.postMessage({ type: 'scout:viewer-fill', fill }, origin);
  });
}

export function buildFilterPrompt(searchId: string, filters: FilterState): string | null {
  const clauses = filterClauses(filters);
  if (clauses.length === 0) return null;
  return `Refine search ${searchId}. Filter rows where ${clauses.join(', ')}.`;
}

export function buildDiscussPrompt(sourceFile: string): string {
  return `Read the report at \`${sourceFile}\`. Walk me through the findings, impression, and key diagnoses.`;
}

export function buildDiscussPlotPrompt(chartId: string): string {
  return `Discuss the chart \`${chartId}\`. Pull its data and give me your read: patterns, outliers, anything worth flagging.`;
}
