import { defineConfig } from 'vitest/config';
import react from '@vitejs/plugin-react';

export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    strictPort: true,
    proxy: {
      '/health': process.env.SENTINEL_API_PROXY ?? 'http://127.0.0.1:8000',
      '/api': {
        target: process.env.SENTINEL_API_PROXY ?? 'http://127.0.0.1:8000',
        configure(proxy) {
          proxy.on('proxyReq', (request) => {
            const token = process.env.SENTINEL_API_TOKEN;
            if (token) request.setHeader('Authorization', `Bearer ${token}`);
          });
        },
      },
    },
  },
  test: {
    environment: 'jsdom',
    setupFiles: ['./tests/setup.ts'],
  },
});
