// The sign-out timings, counted from the click on Sign out (docs/internal/authentication.md).
// Every frame sends "ready" within READY_MS; every frame but the Notebooks hub's answers
// within ANSWER_MS. The hub gets its start message once every user-server frame answered,
// at SERVERS_MS at the latest, and answers within HUB_ANSWER_MS of that message (JupyterHub
// stops the user's servers first). The shell then waits SERVER_ANSWER_MS for
// POST /api/signout, whose own Keycloak call gives up after KEYCLOAK_LOGOUT_MS.
// So location.replace runs at most 2 + 3 = 5 s after the click, or 2 + 12 + 3 = 17 s with
// Notebooks.
export const READY_MS = 2_000;
export const ANSWER_MS = 2_000;
export const SERVERS_MS = 2_000;
export const HUB_ANSWER_MS = 12_000;
export const SERVER_ANSWER_MS = 3_000;
export const KEYCLOAK_LOGOUT_MS = 1_500;
