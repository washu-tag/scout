import { expect, Frame, Page } from '@playwright/test';
import { KeycloakAdmin } from './keycloak-admin';
import { openInFrame } from './scout-auth';

/** The fields that name the user, over all apps. */
interface Answer {
  result?: { username?: string };
  login?: string;
  name?: string;
  username?: string;
  email?: string;
  accessToken?: string;
}

interface App {
  /** The page of the app that the tests load. */
  path: string;
  /** What the signed-in app is asked, from inside its frame: an API path or a localStorage key. */
  source: { api: string; plainText?: boolean } | { storage: string };
  /** The username in that source's JSON; plain text arrives as `name`. */
  username: (
    answer: Answer,
    page: Page,
    app: string,
  ) => string | undefined | Promise<string | undefined>;
  /** The button on the app's login page, for an app that does not start its sign-in itself. */
  signInButton?: RegExp;
}

export const TEMPORAL_LOGIN = 'AuthUser';

const APPS: Record<string, App> = {
  superset: {
    path: '/',
    source: { api: '/api/v1/me/' },
    username: (me) => me.result?.username,
  },
  // Open WebUI knows no username, only the email of the Keycloak user.
  chat: {
    path: '/',
    source: { api: '/api/v1/auths/' },
    username: (user) => user.email && new KeycloakAdmin().getUsernameByEmail(user.email),
  },
  // The console's session names no user; its refresh token carries the Keycloak user ID.
  minio: {
    path: '/',
    source: { api: '/api/v1/session' },
    username: async (_session, page, app) => {
      const cookies = await page.context().cookies(appUrl(app));
      const token = cookies.find((cookie) => cookie.name === 'idp-refresh-token')?.value;
      return token && new KeycloakAdmin().getUsername(claims(token).sub);
    },
    signInButton: /SSO/,
  },
  // The Hub's home page stays on the Hub's host when the user's notebook server runs.
  jupyter: { path: '/hub/home', source: { api: '/hub/api/user' }, username: (user) => user.name },
  grafana: { path: '/', source: { api: '/api/user' }, username: (user) => user.login },
  // /auth/sso signs the Keycloak user in, so this read shows that Temporal opens for that user,
  // not that an earlier login was cleared.
  temporal: {
    path: '/auth/sso',
    source: { storage: TEMPORAL_LOGIN },
    username: ({ accessToken }) => accessToken && claims(accessToken).preferred_username,
  },
  // Answers the XNAT login, in which the openid plugin replaces some characters of the username.
  // A visitor without a login gets the login page, with status 200.
  xnat: {
    path: '/',
    source: { api: '/xapi/users/username', plainText: true },
    username: ({ name }) => name?.trim().match(/^[\w'.-]+$/)?.[0],
  },
  'data-explorer': {
    path: '/',
    source: { api: '/api/me' },
    username: (me) => me.username,
  },
};
export const appNames = Object.keys(APPS);

export const hostname = () => process.env.SCOUT_HOSTNAME!;
export const home = () => `https://${hostname()}/`;
export const appHost = (app: string) => `${app}.${hostname()}`;
const appUrl = (app: string, path = '/') => `https://${appHost(app)}${path}`;

function claims(jwt: string): { sub: string; preferred_username?: string } {
  return JSON.parse(Buffer.from(jwt.split('.')[1], 'base64url').toString());
}

function appNamed(app: string): App {
  if (!APPS[app]) throw new Error(`no app-user entry for ${app}`);
  return APPS[app];
}

/** The frame that shows the app's own host. */
export function appFrame(page: Page, app: string): Frame | undefined {
  const { host } = new URL(appUrl(app));
  return page.frames().find((frame) => new URL(frame.url() || 'about:blank').host === host);
}

/** Load the app in a frame on the launchpad's home page. */
export async function openApp(page: Page, app: string): Promise<void> {
  await openInFrame(page, appUrl(app, appNamed(app).path));
}

/** The username that the open app shows; waits until the app has signed its user in. */
export async function appUser(page: Page, app: string): Promise<string> {
  let user = '';
  await expect
    .poll(
      async () => {
        const read = await readUser(page, app);
        if ('nobody' in read) return read.nobody;
        user = read.user;
        return 'signed in';
      },
      { timeout: 60_000, message: `${app} names its signed-in user` },
    )
    .toBe('signed in');
  return user;
}

/** One look at the open app: its username, or why the app names nobody yet. */
export async function readUser(
  page: Page,
  app: string,
): Promise<{ user: string } | { nobody: string }> {
  const { source, username, signInButton } = appNamed(app);
  const frame = appFrame(page, app);
  if (!frame) return { nobody: 'no frame' };
  if ('api' in source && new URL(frame.url()).pathname.startsWith('/login')) {
    if (signInButton) {
      await frame
        .getByRole('button', { name: signInButton })
        .click({ timeout: 5_000 })
        .catch(() => undefined);
    }
    return { nobody: 'on the login page' };
  }
  const answer = await frame
    .evaluate(async (source): Promise<{ text: string } | { nobody: string }> => {
      if ('storage' in source) {
        const item = localStorage.getItem(source.storage);
        return item === null
          ? { nobody: `no ${source.storage} in the browser storage` }
          : { text: item };
      }
      // JupyterHub refuses a cookie login without this header.
      const xsrf = document.cookie.match(/(?:^|; )_xsrf=([^;]+)/)?.[1];
      const response = await fetch(source.api, { headers: xsrf ? { 'X-XSRFToken': xsrf } : {} });
      return response.ok
        ? { text: await response.text() }
        : { nobody: `HTTP ${response.status} from ${source.api}` };
    }, source)
    // A sign-in redirect replaces the frame's page and cuts the evaluation off.
    .catch((error: Error) => ({ nobody: `cut off: ${error.message}` }));
  if ('nobody' in answer) return answer;
  const plainText = 'api' in source && source.plainText;
  const user = await username(
    plainText ? { name: answer.text } : JSON.parse(answer.text),
    page,
    app,
  );
  return user ? { user } : { nobody: 'the answer names no user' };
}

/** Open the app as a person does: in the launchpad's own frame, after the launchpad has cleared it. */
export async function openInLaunchpad(page: Page, app: string): Promise<void> {
  const { path } = appNamed(app);
  await page.goto(`${home()}open/${appHost(app)}${path}`);
}
