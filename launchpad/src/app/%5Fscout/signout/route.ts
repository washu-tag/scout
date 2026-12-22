import { launchpadHost, signoutPageHeaders, signoutPageHtml } from '@/lib/signout/page';

// /_scout/signout: the sign-out page. On-prem an IngressRoute sends this path on every app
// host here; outside the proxy matcher, so no login check and no launchpad page policy.
export async function GET() {
  const host = launchpadHost();
  return new Response(signoutPageHtml(host), { headers: signoutPageHeaders(host) });
}
