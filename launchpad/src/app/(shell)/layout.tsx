import ShellClient from '@/components/shell/ShellClient';
import { requestModel, requestOrigin, unframedHosts } from '@/lib/catalog/request';
import { clearsAppLogins } from '@/lib/clearMarker';
import { shellSections } from '@/lib/catalog/shell';
import { getDocsUrl } from '@/lib/docsUrl';
import { notificationsEnabled } from '@/lib/notifications/settings';
import { siteName } from '@/lib/site';

export const dynamic = 'force-dynamic';

export default async function ShellLayout({ children }: { children: React.ReactNode }) {
  return (
    <ShellClient
      sections={shellSections(await requestModel())}
      origin={await requestOrigin()}
      unframed={unframedHosts()}
      siteName={siteName()}
      docsUrl={getDocsUrl()}
      notices={notificationsEnabled()}
      clearsAppLogins={clearsAppLogins()}
    >
      {children}
    </ShellClient>
  );
}
