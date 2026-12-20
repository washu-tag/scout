// routeTesting goes first: Next.js picks its AsyncLocalStorage at module load.
import { inNextRequestScope } from '@/lib/routeTesting';
import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { isValidElement, type ReactElement } from 'react';
import { NextRequest } from 'next/server';
import ShellClient from '@/components/shell/ShellClient';
import ShellLayout from './layout';

describe('ShellLayout', () => {
  it('passes the sign-out hosts and the end address to the shell', async () => {
    const saved = {
      end: process.env.OAUTH2_PROXY_SIGN_OUT_URL,
      secret: process.env.NEXTAUTH_SECRET,
    };
    process.env.NEXTAUTH_SECRET = 'layout-test-secret-layout-test-secret';
    try {
      const render = (headers: Record<string, string>) =>
        inNextRequestScope(new NextRequest('https://launchpad.test/', { headers }), () =>
          ShellLayout({ children: null }),
        );
      delete process.env.OAUTH2_PROXY_SIGN_OUT_URL;
      const unset = (await render({ host: 'scout.test' })) as ReactElement<{
        endAddress: string;
        signOutHosts: unknown[];
      }>;
      assert.ok(isValidElement(unset));
      assert.equal(unset.type, ShellClient);
      assert.equal(unset.props.endAddress, '');
      assert.ok(Array.isArray(unset.props.signOutHosts));
      process.env.OAUTH2_PROXY_SIGN_OUT_URL = 'https://auth.scout.test/oauth2/sign_out';
      const set = (await render({ host: 'scout.test' })) as ReactElement<{ endAddress: string }>;
      assert.equal(set.props.endAddress, 'https://auth.scout.test/oauth2/sign_out');
    } finally {
      for (const [key, value] of [
        ['OAUTH2_PROXY_SIGN_OUT_URL', saved.end],
        ['NEXTAUTH_SECRET', saved.secret],
      ] as const) {
        if (value === undefined) delete process.env[key];
        else process.env[key] = value;
      }
    }
  });
});
