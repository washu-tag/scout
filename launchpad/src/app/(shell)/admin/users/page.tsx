import UsersClient from './UsersClient';
import { productName } from '@/lib/site';

// Read auth/session per request; never statically prerender this admin view.
export const dynamic = 'force-dynamic';

export function generateMetadata() {
  return { title: `User Approval · ${productName()}` };
}

export default function ApprovalsPage() {
  return <UsersClient productName={productName()} />;
}
