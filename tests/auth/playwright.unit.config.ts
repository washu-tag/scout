import { defineConfig } from '@playwright/test';

// Tests of the helpers' own logic: no browser, no Scout, no global setup.
export default defineConfig({
  testDir: './unit',
  forbidOnly: !!process.env.CI,
  reporter: 'list',
});
