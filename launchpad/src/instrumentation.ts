// Runs once as the server starts: refuses settings it cannot clear app logins with (ADR 0051),
// and brings the notifications schema up to date (ADR 0043) when the launchpad has a database.
export async function register() {
  if (process.env.NEXT_RUNTIME !== 'nodejs') return;
  const { exitOnBadClearSetting } = await import('@/lib/clearSettings');
  exitOnBadClearSetting(process.env);
  const { startNotifications } = await import('@/lib/notifications/db');
  startNotifications();
}
