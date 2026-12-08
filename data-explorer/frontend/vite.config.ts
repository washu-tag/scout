import { defineConfig } from 'vitest/config';
import react from '@vitejs/plugin-react';

export default defineConfig({
  plugins: [react()],
  build: { outDir: '../backend/data_explorer_app/static', emptyOutDir: true },
  server: { proxy: { '/api': 'http://127.0.0.1:8001' } },
  test: { environment: 'jsdom', setupFiles: ['./src/test-setup.ts'] },
});
