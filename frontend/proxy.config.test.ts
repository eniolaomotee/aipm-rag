// @vitest-environment node
import { describe, expect, it, vi } from 'vitest';
import {
  answerUnreachable,
  API_PROXY_PATTERN,
  apiProxy,
  BACKEND_UNREACHABLE_BODY,
  DEFAULT_PROXY_TARGET,
  rewriteApiPath,
} from './proxy.config';
import viteConfig from './vite.config';

describe('the /api proxy', () => {
  it.each([
    ['/api/ask', '/ask'],
    ['/api/ready', '/ready'],
    ['/api/health', '/health'],
    ['/api/ask?debug=1', '/ask?debug=1'],
  ])('forwards %s to the backend as %s', (from, to) => {
    expect(new RegExp(API_PROXY_PATTERN).test(from)).toBe(true);
    expect(rewriteApiPath(from)).toBe(to);
  });

  it.each(['/apiary', '/api-docs', '/api', '/', '/src/main.tsx', '/x/api/ask'])('leaves %s alone', (path) => {
    expect(new RegExp(API_PROXY_PATTERN).test(path)).toBe(false);
  });

  it('targets the backend’s default address unless told otherwise, and never times out', () => {
    const rule = apiProxy(undefined)[API_PROXY_PATTERN];
    expect(rule.target).toBe(DEFAULT_PROXY_TARGET);
    expect(DEFAULT_PROXY_TARGET).toBe('http://127.0.0.1:8000');
    // A question can take minutes.
    expect(rule.timeout).toBe(0);
    expect(rule.proxyTimeout).toBe(0);

    expect(apiProxy('http://10.0.0.5:9000')[API_PROXY_PATTERN].target).toBe('http://10.0.0.5:9000');
  });

  it('is used by both the development server and the preview server', async () => {
    const config = await (viteConfig as (env: { mode: string; command: string }) => unknown)({
      mode: 'test',
      command: 'serve',
    });
    const { server, preview } = config as { server: { proxy: object }; preview: { proxy: object } };

    expect(Object.keys(server.proxy)).toEqual([API_PROXY_PATTERN]);
    expect(Object.keys(preview.proxy)).toEqual([API_PROXY_PATTERN]);
  });

  it('answers in the backend’s error shape when the backend is not running', () => {
    const response = { headersSent: false, writeHead: vi.fn(), end: vi.fn() };

    answerUnreachable(new Error('connect ECONNREFUSED'), {}, response);

    expect(response.writeHead).toHaveBeenCalledWith(502, { 'Content-Type': 'application/json' });
    expect(JSON.parse(response.end.mock.calls[0][0] as string)).toEqual(BACKEND_UNREACHABLE_BODY);
    expect(BACKEND_UNREACHABLE_BODY.error.code).toBe('backend_unreachable');
  });

  it('writes nothing when a reply has already started, or there is none to write to', () => {
    const started = { headersSent: true, writeHead: vi.fn(), end: vi.fn() };
    answerUnreachable(new Error('socket hang up'), {}, started);
    expect(started.writeHead).not.toHaveBeenCalled();

    // A WebSocket upgrade passes a socket, which has no writeHead.
    const socket = { end: vi.fn() };
    expect(() => answerUnreachable(new Error('x'), {}, socket)).not.toThrow();
    expect(() => answerUnreachable(new Error('x'), {}, undefined)).not.toThrow();
    expect(socket.end).not.toHaveBeenCalled();
  });
});
