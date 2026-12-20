import { signoutScript } from '@/lib/signout/page';

// /_scout/signout.js: the script of the sign-out page, loaded from the launchpad's host.
export async function GET() {
  return new Response(signoutScript(), {
    headers: { 'Content-Type': 'text/javascript; charset=utf-8', 'Cache-Control': 'no-store' },
  });
}
