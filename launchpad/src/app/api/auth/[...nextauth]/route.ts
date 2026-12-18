import NextAuth from 'next-auth';
import { authOptions } from '@/lib/auth';
import { withBrowserSessionCookie } from '@/lib/sessionCookie';

const handler = withBrowserSessionCookie(NextAuth(authOptions), authOptions);

export { handler as GET, handler as POST };
