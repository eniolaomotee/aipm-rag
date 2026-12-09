/**
 * How the page reaches the backend in development (`vite`) and when the
 * built page is previewed (`vite preview`).
 *
 * The page calls /api/... on its own origin and the server forwards it to
 * the backend with the prefix removed, so no CORS setup is needed:
 *
 *     /api/ask     ->  <target>/ask
 *     /api/health  ->  <target>/health
 *     /api/ready   ->  <target>/ready
 */

import type { ProxyOptions } from 'vite';

export const DEFAULT_PROXY_TARGET = 'http://127.0.0.1:8000';

/** Only paths under /api/ are forwarded; /apiary or /api-docs are not. */
export const API_PROXY_PATTERN = '^/api/';

export function rewriteApiPath(path: string): string {
  return path.replace(/^\/api(?=\/)/, '');
}

/** What the page is told when nothing listens at the backend's address. */
export const BACKEND_UNREACHABLE_BODY = {
  error: {
    code: 'backend_unreachable',
    message: 'The development server could not reach the backend.',
    request_id: '',
  },
};

interface ProxyResponse {
  headersSent?: boolean;
  writeHead?: (status: number, headers: Record<string, string>) => unknown;
  end: (body?: string) => unknown;
}

/**
 * Vite answers a bare 500 when it cannot connect to the target. This runs
 * first and says so in the backend's own error shape instead, so the page
 * can tell "the backend is not running" from a failure inside it.
 */
export function answerUnreachable(_error: unknown, _request: unknown, response: ProxyResponse | undefined): void {
  // A WebSocket upgrade passes a bare socket; there is no response to write.
  if (!response || typeof response.writeHead !== 'function' || response.headersSent) return;

  response.writeHead(502, { 'Content-Type': 'application/json' });
  response.end(JSON.stringify(BACKEND_UNREACHABLE_BODY));
}

export function apiProxy(target: string | undefined): Record<string, ProxyOptions> {
  return {
    [API_PROXY_PATTERN]: {
      target: target || DEFAULT_PROXY_TARGET,
      changeOrigin: true,
      rewrite: rewriteApiPath,
      // A question can take minutes; never give up before the page does.
      timeout: 0,
      proxyTimeout: 0,
      configure: (proxy) => {
        proxy.on('error', (error, request, response) =>
          answerUnreachable(error, request, response as unknown as ProxyResponse),
        );
      },
    },
  };
}
