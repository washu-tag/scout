import type { NextRequest } from 'next/server';
import { stopServer } from '@/lib/codeServer/service';

export const dynamic = 'force-dynamic';

export function POST(req: NextRequest) {
  return stopServer(req);
}
