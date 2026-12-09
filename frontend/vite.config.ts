import react from '@vitejs/plugin-react';
import { loadEnv } from 'vite';
import { defineConfig } from 'vitest/config';
import { apiProxy } from './proxy.config';

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, '.', '');
  // /api/ask -> <backend>/ask, and so on. See proxy.config.ts.
  const proxy = apiProxy(env.VITE_DEV_PROXY_TARGET);

  return {
    plugins: [react()],
    server: { proxy },
    // `vite preview` serves the built page; it needs the same forwarding.
    preview: { proxy },
    test: {
      environment: 'jsdom',
      globals: true,
      setupFiles: ['./src/test/setup.ts'],
      css: false,
    },
  };
});
