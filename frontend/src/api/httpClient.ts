import { parseAnswer } from './parse';
import {
  AssistantApiError,
  type ApiErrorCode,
  type AskOptions,
  type AssistantAnswer,
  type AssistantClient,
  type HealthProblem,
  type HealthReport,
} from './types';

/**
 * The adapter for the real backend.
 *
 * The routes, error codes and readiness reasons below follow the backend's
 * `docs/api.md` and `src/aipm_rag/api.py`. Everything that would change if
 * that contract does is in this file.
 */

/** Relative to the base URL. */
export const ROUTES = {
  ask: '/ask',
  /** The process is up. Touches neither the database nor the model. */
  health: '/health',
  /** A question can be answered now. Loads the model, so it can be slow. */
  ready: '/ready',
};

/**
 * In the browser the API is reached under /api on the page's own origin; the
 * development server (and whatever serves the built page) forwards that to
 * the backend with the prefix removed. The backend allows no other origin
 * unless AIPM_API_CORS_ORIGINS is set.
 */
export const DEFAULT_BASE_URL = '/api';

export interface HttpClientOptions {
  /** Default: DEFAULT_BASE_URL. */
  baseUrl?: string;
  timeoutMs?: number;
  /** How long to wait for `GET /health`. Default: DEFAULT_HEALTH_TIMEOUT_MS. */
  healthTimeoutMs?: number;
  /** How long to wait for `GET /ready`. Default: DEFAULT_READY_TIMEOUT_MS. */
  readyTimeoutMs?: number;
  fetch?: typeof fetch;
}

// Three model calls of up to 180 s each is the backend's documented worst case.
export const DEFAULT_TIMEOUT_MS = 600_000;
/**
 * `GET /ready` loads the language model if it is not in memory and answers
 * only when it is. That takes milliseconds for a loaded model, about 13 s
 * for a cold one on the development laptop, and at most the backend's
 * AIPM_GEN_REQUEST_TIMEOUT_S (180 s), after which it reports that the model
 * did not load in time. The browser waits a little longer than that, so the
 * backend's own verdict arrives before this limit does.
 */
export const DEFAULT_READY_TIMEOUT_MS = 190_000;
/** `GET /health` does no work, so a backend that is up answers at once. */
export const DEFAULT_HEALTH_TIMEOUT_MS = 5_000;

/**
 * How long to wait after "busy" when the backend's `Retry-After` header is
 * missing or unreadable. The backend currently sends 10.
 */
export const BUSY_RETRY_FALLBACK_S = 10;
/** A larger `Retry-After` is not believed; the wait shown stops here. */
const BUSY_RETRY_MAX_S = 120;

/** Seconds to wait, from a `Retry-After` header: a number or an HTTP date. */
export function retryAfterSeconds(header: string | null, now: number = Date.now()): number {
  const value = header?.trim() ?? '';
  let seconds = Number.NaN;

  if (/^\d+$/.test(value)) {
    seconds = Number(value);
  } else if (/[a-z]/i.test(value)) {
    // An HTTP date. Anything else ("-5", "1.5") is not a valid header.
    const date = Date.parse(value);
    if (!Number.isNaN(date)) seconds = Math.ceil((date - now) / 1000);
  }

  if (!Number.isFinite(seconds)) return BUSY_RETRY_FALLBACK_S;
  return Math.min(Math.max(seconds, 1), BUSY_RETRY_MAX_S);
}

/** The backend's error codes, and what the interface makes of each. */
const BACKEND_CODES: Record<string, ApiErrorCode> = {
  invalid_question: 'invalid_input',
  // The request itself was malformed. The page builds the request, so this
  // is the page's fault and not something the asker can correct.
  invalid_request: 'invalid_request',
  busy: 'busy',
  retrieval_unavailable: 'retrieval_failed',
  model_unavailable: 'model_unavailable',
  invalid_citation: 'generation_failed',
  invalid_model_output: 'generation_failed',
  generation_failed: 'generation_failed',
  configuration_error: 'configuration_error',
  internal_error: 'internal_error',
  // Not a backend code: written by the development proxy (vite.config.ts)
  // when nothing answers at the backend's address.
  backend_unreachable: 'network_error',
};

/** The reasons `GET /ready` gives, word for word, in docs/api.md. */
const READY_REASONS: Record<string, HealthProblem> = {
  'the database cannot be read': 'database',
  'no approved document is searchable': 'no_documents',
  'the model server cannot be reached': 'model_unreachable',
  'the model is not installed': 'model_not_installed',
  'the model server could not load the model': 'model_cannot_load',
  'the model did not load in time': 'model_load_timeout',
  "the 'ollama' package is not installed": 'model_client_missing',
};

/** Which check failed, from a 503 body of `GET /ready`. */
function problemFromReady(body: unknown): Pick<HealthReport, 'problem' | 'detail'> {
  const checks = isRecord(body) && isRecord(body.checks) ? body.checks : null;
  if (!checks) return { problem: 'not_ready' };

  // The database first: without documents the model's state hardly matters.
  // Then any check a later backend may add.
  const names = ['database', 'model', ...Object.keys(checks).filter((name) => name !== 'database' && name !== 'model')];

  for (const name of names) {
    const check = checks[name];
    if (!isRecord(check) || check.ok !== false) continue;

    const reason = typeof check.reason === 'string' ? check.reason.trim() : '';
    const known = READY_REASONS[reason];
    if (known) return { problem: known };

    // A reason this interface has no wording for is passed on as it is.
    return reason ? { problem: 'not_ready', detail: reason } : { problem: 'not_ready' };
  }

  return { problem: 'not_ready' };
}

/**
 * Used when an error response carries no code we know: a body in another
 * format, or a code added to the backend later. A 503 could be the
 * database, the model or a full queue, so nothing more specific than
 * "unknown" is claimed for it.
 */
function codeForStatus(status: number): ApiErrorCode {
  if (status === 400 || status === 413 || status === 422) return 'invalid_input';
  return 'unknown';
}

/**
 * A 5xx with nothing in its body. The backend always sends its structured
 * error body, so this was written by something in front of it: Vite's proxy
 * answers a bare 500 when it cannot connect, and other proxies a bare 502,
 * 503 or 504.
 */
function isEmptyGatewayFailure(status: number, text: string): boolean {
  return status >= 500 && text.trim() === '';
}

/** The body as text, and as JSON when it is JSON. */
async function readBody(response: Response): Promise<{ text: string; json: unknown }> {
  let text = '';
  try {
    text = await response.text();
  } catch {
    return { text: '', json: undefined };
  }

  try {
    return { text, json: JSON.parse(text) };
  } catch {
    return { text, json: undefined };
  }
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function errorFromResponse(response: Response, body: { text: string; json: unknown }): AssistantApiError {
  const { status } = response;
  const envelope = isRecord(body.json) && isRecord(body.json.error) ? body.json.error : null;

  // A structured error is believed as it is, whatever its status.
  if (envelope) {
    const known = typeof envelope.code === 'string' ? BACKEND_CODES[envelope.code] : undefined;
    const code = known ?? codeForStatus(status);
    const message = typeof envelope.message === 'string' ? envelope.message : '';
    const requestId = typeof envelope.request_id === 'string' && envelope.request_id ? envelope.request_id : undefined;
    const retryAfterS = code === 'busy' ? retryAfterSeconds(response.headers.get('Retry-After')) : undefined;
    return new AssistantApiError(code, message, status, requestId, retryAfterS);
  }

  if (isEmptyGatewayFailure(status, body.text)) {
    return new AssistantApiError('gateway_error', 'The response was empty.', status);
  }

  return new AssistantApiError(codeForStatus(status), '', status);
}

function isAbort(error: unknown): boolean {
  return error instanceof DOMException && error.name === 'AbortError';
}

export function createHttpClient(options: HttpClientOptions = {}): AssistantClient {
  const baseUrl = (options.baseUrl ?? DEFAULT_BASE_URL).replace(/\/+$/, '');
  const timeoutMs = options.timeoutMs ?? DEFAULT_TIMEOUT_MS;
  const healthTimeoutMs = options.healthTimeoutMs ?? DEFAULT_HEALTH_TIMEOUT_MS;
  const readyTimeoutMs = options.readyTimeoutMs ?? DEFAULT_READY_TIMEOUT_MS;
  const doFetch = options.fetch ?? ((...args: Parameters<typeof fetch>) => fetch(...args));

  /** Fetch with a deadline, still honouring the caller's own signal. */
  async function request(path: string, init: RequestInit, limitMs: number, signal?: AbortSignal) {
    const controller = new AbortController();
    let timedOut = false;

    const timer = setTimeout(() => {
      timedOut = true;
      controller.abort();
    }, limitMs);

    const forward = () => controller.abort();
    if (signal?.aborted) controller.abort();
    signal?.addEventListener('abort', forward);

    try {
      return await doFetch(`${baseUrl}${path}`, { ...init, signal: controller.signal });
    } catch (error) {
      if (timedOut) {
        throw new AssistantApiError('timeout', 'The request took too long and was abandoned.');
      }
      // The caller cancelled: let them see the abort as it is.
      if (isAbort(error)) throw error;
      throw new AssistantApiError('network_error', 'The backend could not be reached.');
    } finally {
      clearTimeout(timer);
      signal?.removeEventListener('abort', forward);
    }
  }

  async function ask(question: string, askOptions: AskOptions = {}): Promise<AssistantAnswer> {
    const payload: { question: string; k?: number } = { question };
    if (askOptions.k !== undefined) payload.k = askOptions.k;

    const response = await request(
      ROUTES.ask,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
        body: JSON.stringify(payload),
      },
      timeoutMs,
      askOptions.signal,
    );

    const body = await readBody(response);

    // Only a 2xx is ever read as an answer. Whatever a failed response has
    // in its body, even something shaped like "not enough evidence", it is
    // an error: a failure says nothing about the documents.
    if (!response.ok) throw errorFromResponse(response, body);
    if (body.json === undefined) {
      throw new AssistantApiError('invalid_response', 'The response was not JSON.', response.status);
    }

    return parseAnswer(body.json);
  }

  /** What a response that is not a usable answer from the backend means. */
  function notFromBackend(response: Response, body: { text: string; json: unknown }): HealthReport | null {
    const envelope = isRecord(body.json) && isRecord(body.json.error) ? body.json.error : null;

    // Written by the development proxy: nothing listens at the backend's address.
    if (envelope?.code === 'backend_unreachable') return { status: 'unavailable', problem: 'unreachable' };
    if (isEmptyGatewayFailure(response.status, body.text)) return { status: 'unavailable', problem: 'gateway' };
    return null;
  }

  /**
   * Two steps, in order, never at the same time.
   *
   * 1. `GET /health`, with a short limit. It does no work, so a backend that
   *    is running answers at once, and one that is not is known within
   *    seconds instead of after the long wait below.
   * 2. `GET /ready`, with a long limit, because it loads the model.
   *
   * The caller must not start a second check while one is in flight (see
   * useBackendHealth): nothing says the backend handles two model loads at
   * once well.
   */
  async function health(signal?: AbortSignal, onAlive?: () => void): Promise<HealthReport> {
    const get = { method: 'GET', headers: { Accept: 'application/json' } };

    // --- 1. Is anything there? ---
    try {
      const alive = await request(ROUTES.health, get, healthTimeoutMs, signal);

      if (!alive.ok) {
        const stopped = notFromBackend(alive, await readBody(alive));
        if (stopped) return stopped;
        // Anything else, including a backend with no such route, did come
        // from a running server. The readiness check will say more.
      }
    } catch (error) {
      if (isAbort(error)) throw error;
      // No reply, or none in the few seconds a running server needs.
      return { status: 'unavailable', problem: 'unreachable' };
    }

    onAlive?.();

    // --- 2. Can it answer? ---
    let response: Response;

    try {
      // 200: the documents can be searched and the model is in memory.
      // 503: one of them is not, and the body says which.
      response = await request(ROUTES.ready, get, readyTimeoutMs, signal);
    } catch (error) {
      if (isAbort(error)) throw error;
      const timedOut = error instanceof AssistantApiError && error.code === 'timeout';
      return { status: 'unavailable', problem: timedOut ? 'check_timeout' : 'unreachable' };
    }

    if (response.ok) return { status: 'ok' };
    // A backend without this route is running; we just cannot tell more.
    if (response.status === 404 || response.status === 405) return { status: 'unknown' };

    const body = await readBody(response);

    // The readiness route's own body names the failing check.
    if (isRecord(body.json) && isRecord(body.json.checks)) {
      return { status: 'unavailable', ...problemFromReady(body.json) };
    }

    // Anything else came from something in front of the backend, or from a
    // backend that failed outright.
    return notFromBackend(response, body) ?? { status: 'unavailable', problem: 'not_ready' };
  }

  return { kind: 'http', ask, health };
}
