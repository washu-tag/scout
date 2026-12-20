import ShellClient from '@/components/shell/ShellClient';
import { loadCatalog, logDiagnostic } from '@/lib/catalog/load';
import { requestModel, requestOrigin, unframedHosts } from '@/lib/catalog/request';
import { shellSections } from '@/lib/catalog/shell';
import { getDocsUrl } from '@/lib/docsUrl';
import { notificationsEnabled } from '@/lib/notifications/settings';
import { signOutEdge, signOutHostList } from '@/lib/signout/hosts';
import { siteName } from '@/lib/site';

export const dynamic = 'force-dynamic';

// SCOUT_SIGNOUT_HOSTS never changes in a running process: its problems are logged once.
let settingChecked = false;

export default async function ShellLayout({ children }: { children: React.ReactNode }) {
  const [origin, catalog, model] = await Promise.all([
    requestOrigin(),
    loadCatalog(),
    requestModel(),
  ]);
  // Every enabled chip with a signOut value, whatever the viewer may see.
  const signOut = signOutHostList(
    catalog,
    process.env.SCOUT_SIGNOUT_HOSTS,
    signOutEdge(),
    origin.host,
  );
  if (!settingChecked) {
    settingChecked = true;
    signOut.diagnostics.forEach(logDiagnostic);
  }
  return (
    <ShellClient
      sections={shellSections(model)}
      origin={origin}
      unframed={unframedHosts()}
      siteName={siteName()}
      docsUrl={getDocsUrl()}
      notices={notificationsEnabled()}
      signOutHosts={signOut.hosts}
      endAddress={process.env.OAUTH2_PROXY_SIGN_OUT_URL ?? ''}
    >
      {children}
    </ShellClient>
  );
}
