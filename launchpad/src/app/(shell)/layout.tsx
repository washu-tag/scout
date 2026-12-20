import ShellClient from '@/components/shell/ShellClient';
import { loadCatalog } from '@/lib/catalog/load';
import { requestModel, requestOrigin, unframedHosts } from '@/lib/catalog/request';
import { shellSections } from '@/lib/catalog/shell';
import { getDocsUrl } from '@/lib/docsUrl';
import { notificationsEnabled } from '@/lib/notifications/settings';
import { shellSignOutHosts } from '@/lib/signout/hosts';
import { siteName } from '@/lib/site';

export const dynamic = 'force-dynamic';

export default async function ShellLayout({ children }: { children: React.ReactNode }) {
  const [origin, catalog, model] = await Promise.all([
    requestOrigin(),
    loadCatalog(),
    requestModel(),
  ]);
  return (
    <ShellClient
      sections={shellSections(model)}
      origin={origin}
      unframed={unframedHosts()}
      siteName={siteName()}
      docsUrl={getDocsUrl()}
      notices={notificationsEnabled()}
      // Every enabled chip with a signOut value, whatever the viewer may see.
      signOutHosts={shellSignOutHosts(catalog, origin.host)}
      endAddress={process.env.OAUTH2_PROXY_SIGN_OUT_URL ?? ''}
    >
      {children}
    </ShellClient>
  );
}
