import { createHttpClient } from './httpClient';
import type { MockTool } from './mock/actions';
import { createMockClient } from './mock/mockClient';

const MOCK_TOOLS = ['slack', 'google_calendar', 'teams'] as const;
import { loadSession } from '../session';
import type { AssistantClient } from './types';

export * from './types';

/**
 * The one place that decides which adapter the interface talks to.
 *
 * The mock is the default, so the interface runs with nothing else
 * installed; the HTTP adapter is used when VITE_API_MODE=http (`npm run
 * dev:http`). The page labels itself whenever the mock is in use.
 */
export function createClient(env: ImportMetaEnv = import.meta.env): AssistantClient {
  // The mock has no memory between page loads; a session kept by the
  // browser stands in for it, so a reload does not sign the user out.
  if (env.VITE_API_MODE !== 'http') {
    return createMockClient({
      signedIn: loadSession() !== null,
      // Jira alone, as on the live server, unless more are named: "slack,google_calendar,teams".
      tools: (env.VITE_MOCK_TOOLS ?? '')
        .split(',')
        .map((name: string) => name.trim())
        .filter((name: string): name is MockTool => (MOCK_TOOLS as readonly string[]).includes(name)),
      store: typeof window === 'undefined' ? undefined : window.sessionStorage,
    });
  }

  const timeout = Number(env.VITE_API_TIMEOUT_MS);

  return createHttpClient({
    baseUrl: env.VITE_API_BASE_URL || undefined,
    // Read on every request, so signing in or out takes effect at once.
    getToken: () => loadSession()?.token ?? null,
    timeoutMs: Number.isFinite(timeout) && timeout > 0 ? timeout : undefined,
  });
}
