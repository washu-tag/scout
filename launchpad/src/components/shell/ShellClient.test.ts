import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { createElement, type ComponentProps, type ReactNode } from 'react';
import { renderToString } from 'react-dom/server';
import { SessionProvider } from 'next-auth/react';
import { AppRouterContext } from 'next/dist/shared/lib/app-router-context.shared-runtime';
import { PathnameContext } from 'next/dist/shared/lib/hooks-client-context.shared-runtime';
import { recipeFor } from '@/lib/signout/recipes';
import ShellClient from './ShellClient';

type ShellProps = ComponentProps<typeof ShellClient>;

// The server render of the shell for a signed-in viewer at /. Effects and event handlers do
// not run in a server render; driver.test.ts tests the sign-out code they call.
function serverRender(props: Omit<ShellProps, 'children'>, page: ReactNode) {
  const router = { push() {}, replace() {}, refresh() {}, back() {}, forward() {}, prefetch() {} };
  const session = { user: { name: 'viewer' }, expires: '2999-01-01T00:00:00.000Z' };
  const shell = createElement(ShellClient, props as ShellProps, page);
  return renderToString(
    createElement(
      PathnameContext.Provider,
      { value: '/' },
      createElement(
        AppRouterContext.Provider,
        { value: router as never },
        createElement(
          SessionProvider,
          { session } as ComponentProps<typeof SessionProvider>,
          shell,
        ),
      ),
    ),
  );
}

describe('ShellClient', () => {
  it('renders the shell with the sign-out props and no overlay before Sign out', () => {
    const html = serverRender(
      {
        sections: [],
        origin: { protocol: 'https', host: 'scout.test' },
        unframed: [],
        siteName: 'Scout',
        docsUrl: '',
        notices: false,
        signOutHosts: [
          {
            host: 'grafana.scout.test',
            signOut: 'grafana',
            recipe: recipeFor('grafana', 'on-prem'),
          },
        ],
        endAddress: 'https://auth.scout.test/oauth2/sign_out',
      },
      createElement('p', null, 'home page'),
    );
    assert.match(html, /home page/);
    assert.doesNotMatch(html, /Signing out/);
    assert.doesNotMatch(html, /_scout\/signout/);
  });
});
