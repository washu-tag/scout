import { filterClauses, type FilterState } from './api/client';

let _chatOrigin = '';

export function setChatOrigin(origin: string): void {
  _chatOrigin = origin;
  startViewerFill();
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
  if (_fill.filled) void requestViewerFill(false);
  window.parent.postMessage({ type: 'input:prompt', text }, _chatOrigin);
}

// Chat's page script (open-webui files/viewer-fill.js) can cover chat's page
// with this viewer. Asked once on load whether it can; its answers, and its
// word when another viewer takes over, set the state here.
export type ViewerFill = { canFill: boolean; filled: boolean; pending: boolean };
let _fill: ViewerFill = { canFill: false, filled: false, pending: false };
let _nextFillId = 0;
const _fillAnswers = new Map<number, (filled: boolean) => void>();
const _fillListeners = new Set<(fill: ViewerFill) => void>();

function updateFill(next: Partial<ViewerFill>): void {
  _fill = { ..._fill, ...next };
  _fillListeners.forEach((l) => l(_fill));
}

function onFillMessage(e: MessageEvent): void {
  if (e.source !== window.parent || e.origin !== _chatOrigin) return;
  const data = e.data;
  if (data?.type !== 'scout:viewer-fill') return;
  const answer = _fillAnswers.get(data.id);
  _fillAnswers.delete(data.id);
  updateFill({
    filled: data.fill === true,
    ...(typeof data.canFill === 'boolean' ? { canFill: data.canFill } : {}),
    pending: _fillAnswers.size > 0,
  });
  answer?.(data.fill === true);
}

function askChatToFill(fill?: boolean): Promise<boolean> {
  const id = ++_nextFillId;
  return new Promise((resolve) => {
    _fillAnswers.set(id, resolve);
    window.parent.postMessage({ type: 'scout:viewer-fill', id, fill }, _chatOrigin);
  });
}

function startViewerFill(): void {
  if (window.parent === window || !_chatOrigin) return;
  window.addEventListener('message', onFillMessage);
  void askChatToFill();
}

export function viewerFill(): ViewerFill {
  return _fill;
}

export function onViewerFillChange(listener: (fill: ViewerFill) => void): () => void {
  _fillListeners.add(listener);
  return () => {
    _fillListeners.delete(listener);
  };
}

// Resolves with whether the viewer now covers chat's page.
export function requestViewerFill(fill: boolean): Promise<boolean> {
  if (!_fill.canFill) return Promise.resolve(false);
  updateFill({ pending: true });
  return askChatToFill(fill);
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
