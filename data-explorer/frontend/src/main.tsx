import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { createApi } from './api';
import App from './App';
import { Broken, ErrorBoundary } from './ui';
import '@fontsource/geist/400.css';
import '@fontsource/geist/500.css';
import '@fontsource/geist/600.css';
import '@fontsource/geist/700.css';
import '@fontsource/geist-mono/400.css';
import '@fontsource/geist-mono/500.css';
import '../ui/base.css';
import './style.css';

async function boot() {
  const root = createRoot(document.getElementById('root')!);
  let api, me;
  try {
    api = await createApi();
    if (!api) return;
    me = await api.me();
  } catch (e) {
    root.render(<Broken error={e} />);
    return;
  }
  // The download tab runs on its own, outside the launchpad's frame.
  if (
    api.routed &&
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
      <ErrorBoundary>
        <App api={api} me={me} />
      </ErrorBoundary>
    </StrictMode>,
  );
}

boot();
