// @vitest-environment node

import { describe, expect, it, vi } from 'vitest';
import config from '../vite.config';

describe('server-side API proxy authentication', () => {
  it('injects the installation token on proxied API requests', () => {
    const token = process.env.SENTINEL_API_TOKEN;
    process.env.SENTINEL_API_TOKEN = 'server-only-canary';
    const listeners = new Map<string, (...args: unknown[]) => void>();
    const proxy = config.server?.proxy?.['/api'];

    try {
      if (!proxy || typeof proxy === 'string' || !proxy.configure) {
        throw new Error('API proxy is not configured');
      }
      proxy.configure(
        {
          on(event: string, listener: (...args: unknown[]) => void) {
            listeners.set(event, listener);
            return this;
          },
        } as never,
        proxy,
      );
      const request = { setHeader: vi.fn() };
      listeners.get('proxyReq')?.(request, {}, {});
      expect(request.setHeader).toHaveBeenCalledExactlyOnceWith(
        'Authorization',
        'Bearer server-only-canary',
      );
    } finally {
      if (token === undefined) delete process.env.SENTINEL_API_TOKEN;
      else process.env.SENTINEL_API_TOKEN = token;
    }
  });
});
