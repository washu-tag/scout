import UsersClient from './UsersClient';
import { siteName } from '@/lib/site';

// Read auth/session per request; never statically prerender this admin view.
export const dynamic = 'force-dynamic';

export function generateMetadata() {
  return { title: `User Approval · ${siteName()}` };
}

export default function ApprovalsPage() {
  return <UsersClient siteName={siteName()} />;
}
