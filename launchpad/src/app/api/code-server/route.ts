import type { NextRequest } from 'next/server';
import { getServer } from '@/lib/codeServer/service';

export const dynamic = 'force-dynamic';

export function GET(req: NextRequest) {
  return getServer(req);
}
