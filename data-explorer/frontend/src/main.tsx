import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { createApi } from './api';
import App from './App';
import { Failed } from './ui';
import '@fontsource/geist/400.css';
import '@fontsource/geist/500.css';
import '@fontsource/geist/600.css';
import '@fontsource/geist/700.css';
import '@fontsource/geist-mono/400.css';
import '@fontsource/geist-mono/500.css';
import './style.css';

async function boot() {
  const root = createRoot(document.getElementById('root')!);
  let api;
  try {
    api = await createApi();
  } catch (e) {
    root.render(
      <div className="wrap">
        <Failed error={e} />
      </div>,
    );
    return;
  }
  if (!api) return;
  const me = await api.me();
  // The download tab runs on its own, outside the launchpad's frame.
  if (
    api.mode === 'live' &&
    window.parent === window &&
    me.launchpadUrl &&
    !(me.showDownloads && location.pathname.startsWith('/downloads/'))
  ) {
    location.replace(
      `${me.launchpadUrl}/open/${location.host}${location.pathname}${location.search}`,
    );
    return;
  }
  root.render(
    <StrictMode>
      <App api={api} me={me} />
    </StrictMode>,
  );
}

boot();
