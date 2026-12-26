import react from '@vitejs/plugin-react';
import { defineConfig } from 'vite';

// Built into the app's static folder, which serves it at /static/gui/ (the
// Dockerfile's stage `gui`; app/surfaces/web.py `gui`). `npm run dev` serves the
// page from its sources and passes every other address to a running node:
// LOUISE_NODE, http://127.0.0.1:8000 where it is not set.
const node = process.env.LOUISE_NODE ?? 'http://127.0.0.1:8000';

export default defineConfig({
  base: '/static/gui/',
  plugins: [react()],
  build: { outDir: '../app/static/gui', emptyOutDir: true },
  server: {
    fs: { allow: ['..'] },
    proxy: { '^/(api|v1|version|login|logout|static/(?!gui/))': { target: node } },
  },
});
