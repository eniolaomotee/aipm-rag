import {
  parseAdminFeedbackPage,
  parseAdminMetrics,
  parseAction,
  parseComputedSchedule,
  parsePlanDraft,
  parseSavedSchedule,
  parseSavedSchedules,
  parseConnectionResult,
  parseConnectionStart,
  parseConnector,
  parseDigests,
  parseSites,
  parseConnectors,
  parseAnswer,
  parseConversation,
  parseConversationDetail,
  parseWorkflows,
  parseConversationPage,
  parseDocumentPage,
  parseFeedback,
  parseInvite,
  parseInvitePage,
  parseProgress,
  parseSession,
  parseUser,
} from './parse';
import { readEvents } from './sse';
import {
  AssistantApiError,
  type ApiErrorCode,
  type AskOptions,
  type AssistantAnswer,
  type HealthProblem,
  type HealthReport,
  type PageOptions,
  type WorkspaceClient,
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
  /** The guided workflows on offer. Empty when the server has them off. */
  workflows: '/workflows',
  /** The process is up. Touches neither the database nor the model. */
  health: '/health',
  /** A question can be answered now. Loads the model, so it can be slow. */
  ready: '/ready',
  // Planned (docs/api.md, "Planned"). Not built by the backend yet.
  /** `POST /ask` as a stream of progress events that ends with the answer. */
  askEvents: '/ask/events',
  me: '/me',
  /** Sign-in by emailed link. Neither route needs a token. */
  authLinks: '/auth/links',
  authSessions: '/auth/sessions',
  /** Sign-up and sign-in with a password. Neither needs a token. */
  authRegister: '/auth/register',
  authPasswordSessions: '/auth/password-sessions',
  myPassword: '/me/password',
  currentSession: '/auth/sessions/current',
  adminInvites: '/admin/invites',
  adminInvite: (id: string) => `/admin/invites/${encodeURIComponent(id)}`,
  conversations: '/conversations',
  conversation: (id: string) => `/conversations/${encodeURIComponent(id)}`,
  conversationWorkflow: (id: string) => `/conversations/${encodeURIComponent(id)}/workflow`,
  connectors: '/connectors',
  /** Schedules a task list. No model, nothing stored. */
  schedules: '/schedules',
  scheduleDraft: '/schedules/draft',
  /** Schedules kept in the account. Absent (404 or 405) on a server from before them. */
  savedSchedules: '/saved-schedules',
  savedSchedule: (id: string) => `/saved-schedules/${encodeURIComponent(id)}`,
  connectorCredentials: (name: string) => `/connectors/${encodeURIComponent(name)}/credentials`,
  /** Connecting through the service's own sign-in. */
  connectorOauthStart: (name: string) => `/connectors/${encodeURIComponent(name)}/oauth/start`,
  connectorOauthCallback: (name: string) => `/connectors/${encodeURIComponent(name)}/oauth/callback`,
  connectorSites: (name: string) => `/connectors/${encodeURIComponent(name)}/sites`,
  connectorSite: (name: string) => `/connectors/${encodeURIComponent(name)}/site`,
  /** An action a connector proposed: read it, confirm it or cancel it. */
  action: (id: string) => `/actions/${encodeURIComponent(id)}`,
  actionConfirm: (id: string) => `/actions/${encodeURIComponent(id)}/confirm`,
  actionCancel: (id: string) => `/actions/${encodeURIComponent(id)}/cancel`,
  feedback: (messageId: string) => `/messages/${encodeURIComponent(messageId)}/feedback`,
  adminFeedback: '/admin/feedback',
  adminMetrics: '/admin/metrics',
  /** Drafts written by the scheduled jobs. Absent (404) when digests are off, or on a server from before them. */
  adminDigests: '/admin/digests',
  documents: '/documents',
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
  /** How long to wait for the routes that only read or write stored data. */
  routeTimeoutMs?: number;
  /**
   * The signed-in user's token, or null when nobody is signed in. Asked for
   * before every request, so a renewed token is picked up. It is sent as
   * `Authorization: Bearer` on every route except `GET /health`, which
   * needs none.
   */
  getToken?: () => Promise<string | null> | string | null;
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
/** Conversations, feedback and the library only touch a database. */
export const DEFAULT_ROUTE_TIMEOUT_MS = 30_000;

/** How long confirming an action may take: the server waits for the outside service. */
export const CONFIRM_TIMEOUT_MS = 120_000;

/**
 * How long to wait after "busy" when the backend's `Retry-After` header is
 * missing or unreadable. The backend currently sends 10.
 */
export const BUSY_RETRY_FALLBACK_S = 10;
/** A larger `Retry-After` is not believed; the wait shown stops here. */
const BUSY_RETRY_MAX_S = 120;
/**
 * The per-user limit is counted over a period the backend sets (an hour is
 * proposed), so its wait can be long. Beyond a day it is not believed.
 */
const RATE_LIMIT_RETRY_MAX_S = 86_400;

/** Seconds to wait, from a `Retry-After` header: a number or an HTTP date. */
export function retryAfterSeconds(
  header: string | null,
  now: number = Date.now(),
  maxSeconds: number = BUSY_RETRY_MAX_S,
): number {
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
  return Math.min(Math.max(seconds, 1), maxSeconds);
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
  // Planned codes.
  unauthenticated: 'unauthenticated',
  forbidden: 'forbidden',
  auth_unavailable: 'auth_unavailable',
  storage_unavailable: 'storage_unavailable',
  workflow_not_found: 'workflow_not_found',
  invalid_schedule: 'invalid_schedule',
  saved_schedule_not_found: 'saved_schedule_not_found',
  saved_schedule_limit: 'saved_schedule_limit',
  connector_not_found: 'not_found',
  connector_rejected_credentials: 'connector_rejected_credentials',
  connector_unavailable: 'connector_unavailable',
  oauth_state_invalid: 'oauth_state_invalid',
  connector_uses_oauth: 'connector_uses_oauth',
  connector_uses_credentials: 'connector_uses_credentials',
  connector_not_connected: 'connector_not_connected',
  action_not_found: 'not_found',
  action_not_pending: 'action_not_pending',
  conversation_not_found: 'not_found',
  message_not_found: 'not_found',
  invite_not_found: 'not_found',
  question_in_progress: 'question_in_progress',
  rate_limited: 'rate_limited',
  invalid_link: 'invalid_link',
  invalid_credentials: 'invalid_credentials',
  weak_password: 'weak_password',
  invite_exists: 'invite_exists',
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
  // Planned: `checks.storage`.
  'the application database cannot be reached': 'storage',
  'the application database has not been migrated': 'storage',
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
  // Something in front of the backend may enforce sign-in and answer in its
  // own format. The status alone still says what to do next.
  if (status === 401) return 'unauthenticated';
  if (status === 403) return 'forbidden';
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

/** An error from the backend's error object: `{code, message, request_id}`. */
function errorFromEnvelope(
  envelope: Record<string, unknown>,
  status: number,
  retryAfter: string | null,
): AssistantApiError {
  const known = typeof envelope.code === 'string' ? BACKEND_CODES[envelope.code] : undefined;
  const code = known ?? codeForStatus(status);
  const message = typeof envelope.message === 'string' ? envelope.message : '';
  const requestId = typeof envelope.request_id === 'string' && envelope.request_id ? envelope.request_id : undefined;

  let retryAfterS: number | undefined;
  if (code === 'busy') retryAfterS = retryAfterSeconds(retryAfter);
  if (code === 'rate_limited') retryAfterS = retryAfterSeconds(retryAfter, Date.now(), RATE_LIMIT_RETRY_MAX_S);

  return new AssistantApiError(code, message, status, requestId, retryAfterS);
}

function errorFromResponse(response: Response, body: { text: string; json: unknown }): AssistantApiError {
  const { status } = response;
  const envelope = isRecord(body.json) && isRecord(body.json.error) ? body.json.error : null;

  // A structured error is believed as it is, whatever its status.
  if (envelope) return errorFromEnvelope(envelope, status, response.headers.get('Retry-After'));

  if (isEmptyGatewayFailure(status, body.text)) {
    return new AssistantApiError('gateway_error', 'The response was empty.', status);
  }

  return new AssistantApiError(codeForStatus(status), '', status);
}

function isAbort(error: unknown): boolean {
  return error instanceof DOMException && error.name === 'AbortError';
}

function query(parameters: Record<string, string | number | undefined>): string {
  const search = new URLSearchParams();
  for (const [name, value] of Object.entries(parameters)) {
    if (value !== undefined) search.set(name, String(value));
  }
  const text = search.toString();
  return text ? `?${text}` : '';
}

export function createHttpClient(options: HttpClientOptions = {}): WorkspaceClient {
  const baseUrl = (options.baseUrl ?? DEFAULT_BASE_URL).replace(/\/+$/, '');
  const timeoutMs = options.timeoutMs ?? DEFAULT_TIMEOUT_MS;
  const healthTimeoutMs = options.healthTimeoutMs ?? DEFAULT_HEALTH_TIMEOUT_MS;
  const readyTimeoutMs = options.readyTimeoutMs ?? DEFAULT_READY_TIMEOUT_MS;
  const routeTimeoutMs = options.routeTimeoutMs ?? DEFAULT_ROUTE_TIMEOUT_MS;
  // Set once the backend has shown it has no `POST /ask/events`, so later
  // questions go straight to `POST /ask`.
  let eventsUnsupported = false;
  const doFetch = options.fetch ?? ((...args: Parameters<typeof fetch>) => fetch(...args));

  /** The headers of a request: the caller's, and the token when there is one. */
  async function headersFor(path: string, init: RequestInit): Promise<Headers> {
    const headers = new Headers(init.headers);
    // Liveness needs no sign-in, and asking for a link or exchanging one
    // happens before there is one: the token is not sent where it is not needed.
    const open = path === ROUTES.health || path === ROUTES.authLinks || path === ROUTES.authSessions;
    if (open || !options.getToken) return headers;

    const token = await options.getToken();
    if (token) headers.set('Authorization', `Bearer ${token}`);
    return headers;
  }

  /**
   * Run `work` under a deadline, still honouring the caller's own signal.
   * The deadline covers everything `work` does with the signal it is given:
   * the request, and reading a streamed body.
   */
  async function withDeadline<T>(
    limitMs: number,
    signal: AbortSignal | undefined,
    work: (signal: AbortSignal) => Promise<T>,
  ): Promise<T> {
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
      return await work(controller.signal);
    } catch (error) {
      // What the backend said, or what was wrong with its reply.
      if (error instanceof AssistantApiError) throw error;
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

  /** One request, with the token. Not sent at all if it was cancelled while the token was fetched. */
  async function send(path: string, init: RequestInit, signal: AbortSignal): Promise<Response> {
    const headers = await headersFor(path, init);
    if (signal.aborted) throw new DOMException('Aborted', 'AbortError');
    return doFetch(`${baseUrl}${path}`, { ...init, headers, signal });
  }

  /** Fetch with a deadline, still honouring the caller's own signal. */
  async function request(path: string, init: RequestInit, limitMs: number, signal?: AbortSignal) {
    return withDeadline(limitMs, signal, (inner) => send(path, init, inner));
  }

  /** One of the planned JSON routes: send, check the status, parse the body. */
  async function call<T>(
    method: string,
    path: string,
    parse: (body: unknown) => T,
    extra: { body?: unknown; signal?: AbortSignal; timeoutMs?: number } = {},
  ): Promise<T> {
    const init: RequestInit = { method, headers: { Accept: 'application/json' } };
    if (extra.body !== undefined) {
      init.headers = { ...init.headers, 'Content-Type': 'application/json' };
      init.body = JSON.stringify(extra.body);
    }

    const response = await request(path, init, extra.timeoutMs ?? routeTimeoutMs, extra.signal);
    const body = await readBody(response);

    if (!response.ok) throw errorFromResponse(response, body);
    // 204, or a reply nothing is read from: done.
    if (response.status === 204 || (parse as unknown) === nothing) return parse(undefined);
    if (body.json === undefined) {
      throw new AssistantApiError('invalid_response', 'The response was not JSON.', response.status);
    }
    return parse(body.json);
  }

  const nothing = () => undefined;

  function pageQuery(page: PageOptions = {}, more: Record<string, string | undefined> = {}): string {
    return query({ limit: page.limit, cursor: page.cursor, ...more });
  }

  /** A complete JSON response to a question: an answer, or an error. */
  async function answerFrom(response: Response): Promise<AssistantAnswer> {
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

  function parseEventData(data: string): unknown {
    try {
      return JSON.parse(data);
    } catch {
      throw new AssistantApiError('invalid_response', 'An event from the backend was not JSON.');
    }
  }

  /**
   * Read the stream of `POST /ask/events` to its end: progress, then exactly
   * one of an answer and an error.
   */
  async function answerFromEvents(response: Response, askOptions: AskOptions): Promise<AssistantAnswer> {
    if (!response.body) throw new AssistantApiError('invalid_response', 'The response had no body.', response.status);

    for await (const { event, data } of readEvents(response.body)) {
      if (event === 'answer') return parseAnswer(parseEventData(data));

      if (event === 'error') {
        const failure = parseEventData(data);
        const envelope = isRecord(failure) && isRecord(failure.error) ? failure.error : null;
        const status = isRecord(failure) && typeof failure.status === 'number' ? failure.status : 500;

        if (!envelope) throw new AssistantApiError('invalid_response', 'The error event had no error in it.');
        // The stream has no headers of its own to carry a wait.
        throw errorFromEnvelope(envelope, status, null);
      }

      if (event === 'queued' || event === 'stage') {
        const progress = parseProgress(event, parseEventData(data));
        if (progress) askOptions.onProgress?.(progress);
      }
      // Any other event is one this interface does not know, and is ignored.
    }

    // The stream ended with neither: it was cut off. Not an answer.
    throw new AssistantApiError('network_error', 'The connection closed before the answer arrived.');
  }

  /**
   * True when a response to `POST /ask/events` says the route does not
   * exist, as opposed to the conversation not existing.
   */
  function saysNoSuchRoute(response: Response, body: { json: unknown }): boolean {
    if (response.status !== 404 && response.status !== 405) return false;
    const envelope = isRecord(body.json) && isRecord(body.json.error) ? body.json.error : null;
    return envelope?.code !== 'conversation_not_found';
  }

  async function ask(question: string, askOptions: AskOptions = {}): Promise<AssistantAnswer> {
    const payload: { question: string; k?: number; conversation_id?: string; workflow?: string } = { question };
    if (askOptions.k !== undefined) payload.k = askOptions.k;
    if (askOptions.workflow !== undefined) payload.workflow = askOptions.workflow;
    if (askOptions.conversationId !== undefined) payload.conversation_id = askOptions.conversationId;

    const post = (accept: string): RequestInit => ({
      method: 'POST',
      headers: { 'Content-Type': 'application/json', Accept: accept },
      body: JSON.stringify(payload),
    });

    return withDeadline(timeoutMs, askOptions.signal, async (signal) => {
      if (askOptions.onProgress && !eventsUnsupported) {
        const response = await send(ROUTES.askEvents, post('text/event-stream'), signal);
        const type = response.headers.get('Content-Type') ?? '';

        if (response.ok && type.includes('text/event-stream')) return answerFromEvents(response, askOptions);

        // Refused before work started: an ordinary JSON error, as `POST /ask`
        // would give. Or a backend that has not built this route yet, which
        // is asked the old way from now on.
        const body = await readBody(response);
        if (!saysNoSuchRoute(response, body)) {
          if (!response.ok) throw errorFromResponse(response, body);
          if (body.json === undefined) {
            throw new AssistantApiError('invalid_response', 'The response was not JSON.', response.status);
          }
          return parseAnswer(body.json);
        }
        eventsUnsupported = true;
      }

      return answerFrom(await send(ROUTES.ask, post('application/json'), signal));
    });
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
    // Planned: readiness needs a sign-in. Without one the backend is running
    // and will not say more. That is for the sign-in page to deal with.
    if (response.status === 401 || response.status === 403) return { status: 'unknown' };

    const body = await readBody(response);

    // The readiness route's own body names the failing check.
    if (isRecord(body.json) && isRecord(body.json.checks)) {
      return { status: 'unavailable', ...problemFromReady(body.json) };
    }

    // Anything else came from something in front of the backend, or from a
    // backend that failed outright.
    return notFromBackend(response, body) ?? { status: 'unavailable', problem: 'not_ready' };
  }

  return {
    kind: 'http',
    ask,
    health,

    me: (signal) => call('GET', ROUTES.me, parseUser, { signal }),

    // The reply is the same for every address, and nothing in it is used.
    requestSignInLink: (email, signal) => call('POST', ROUTES.authLinks, nothing, { body: { email: email.trim() }, signal }),
    startSession: (linkToken, signal) => call('POST', ROUTES.authSessions, parseSession, { body: { token: linkToken }, signal }),
    register: (email, password, signal) =>
      call('POST', ROUTES.authRegister, nothing, { body: { email: email.trim(), password }, signal }),
    startPasswordSession: (email, password, signal) =>
      call('POST', ROUTES.authPasswordSessions, parseSession, { body: { email: email.trim(), password }, signal }),
    setPassword: (password, currentPassword, signal) =>
      call('PUT', ROUTES.myPassword, nothing, {
        body: currentPassword === undefined ? { password } : { password, current_password: currentPassword },
        signal,
      }),
    endSession: (signal) => call('DELETE', ROUTES.currentSession, nothing, { signal }),

    async listInvites(page = {}) {
      return call('GET', ROUTES.adminInvites + pageQuery(page), parseInvitePage, { signal: page.signal });
    },
    createInvite: (email, signal) => call('POST', ROUTES.adminInvites, parseInvite, { body: { email: email.trim() }, signal }),
    revokeInvite: (id, signal) => call('DELETE', ROUTES.adminInvite(id), nothing, { signal }),

    async listWorkflows(signal) {
      try {
        return await call('GET', ROUTES.workflows, parseWorkflows, { signal });
      } catch (error) {
        // A backend from before workflows has no such route: it offers none.
        if (error instanceof AssistantApiError && (error.status === 404 || error.status === 405)) return [];
        throw error;
      }
    },

    leaveWorkflow: (id, signal) => call('DELETE', ROUTES.conversationWorkflow(id), nothing, { signal }),

    async listConnectors(signal) {
      try {
        return await call('GET', ROUTES.connectors, parseConnectors, { signal });
      } catch (error) {
        // A backend from before connectors has no such route: it offers none.
        if (error instanceof AssistantApiError && (error.status === 404 || error.status === 405)) return [];
        throw error;
      }
    },
    connect: (name, credentials, signal) =>
      call('PUT', ROUTES.connectorCredentials(name), parseConnector, { body: { credentials }, signal }),
    disconnect: (name, signal) => call('DELETE', ROUTES.connectorCredentials(name), nothing, { signal }),
    startConnection: (name, returnTo, signal) =>
      call('POST', ROUTES.connectorOauthStart(name), parseConnectionStart, {
        ...(returnTo ? { body: { return_to: returnTo } } : {}),
        signal,
      }),
    finishConnection: (name, code, state, signal) =>
      call('POST', ROUTES.connectorOauthCallback(name), parseConnectionResult, { body: { code, state }, signal }),
    listConnectorSites: (name, signal) => call('GET', ROUTES.connectorSites(name), parseSites, { signal }),
    chooseConnectorSite: (name, id, signal) => call('PUT', ROUTES.connectorSite(name), parseConnector, { body: { id }, signal }),

    computeSchedule: (startDate, tasks, signal, holidays = []) =>
      call('POST', ROUTES.schedules, parseComputedSchedule, {
        // Left out when there are none, so a server from before holidays is asked what it knows.
        body: holidays.length > 0 ? { start_date: startDate, tasks, holidays } : { start_date: startDate, tasks },
        signal,
      }),

    async canDraftPlan(signal) {
      // There is no route that says whether drafting is offered, so an empty
      // request asks. Where the route exists it is refused as invalid (422,
      // which the server does not count as a question); where it does not, or
      // workflows are off, the answer is 404 or 405.
      try {
        await call('POST', ROUTES.scheduleDraft, nothing, { body: {}, signal });
        return true;
      } catch (error) {
        if (!(error instanceof AssistantApiError)) return false;
        if (error.status === 404 || error.status === 405) return false;
        // Refused for any other reason by a server that was reached: the route is there.
        return error.status !== undefined;
      }
    },
    draftPlan: (description, startDate, signal) =>
      call('POST', ROUTES.scheduleDraft, parsePlanDraft, {
        body: startDate ? { description, start_date: startDate } : { description },
        signal,
        // The model is asked, so this waits as long as a question does.
        timeoutMs,
      }),

    async listSavedSchedules(signal) {
      try {
        return await call('GET', ROUTES.savedSchedules, parseSavedSchedules, { signal });
      } catch (error) {
        // A backend from before saved schedules has no such route: saving is not offered.
        if (error instanceof AssistantApiError && (error.status === 404 || error.status === 405)) return null;
        throw error;
      }
    },
    getSavedSchedule: (id, signal) => call('GET', ROUTES.savedSchedule(id), parseSavedSchedule, { signal }),
    createSavedSchedule: (input, signal) => call('POST', ROUTES.savedSchedules, parseSavedSchedule, { body: input, signal }),
    replaceSavedSchedule: (id, input, signal) => call('PUT', ROUTES.savedSchedule(id), parseSavedSchedule, { body: input, signal }),
    deleteSavedSchedule: (id, signal) => call('DELETE', ROUTES.savedSchedule(id), nothing, { signal }),

    getAction: (id, signal) => call('GET', ROUTES.action(id), parseAction, { signal }),
    // Confirming waits while the service does the work, which for a list of issues is one request each.
    confirmAction: (id, signal) =>
      call('POST', ROUTES.actionConfirm(id), parseAction, { signal, timeoutMs: CONFIRM_TIMEOUT_MS }),
    cancelAction: (id, signal) => call('POST', ROUTES.actionCancel(id), parseAction, { signal }),

    async listConversations(page = {}) {
      return call('GET', ROUTES.conversations + pageQuery(page), parseConversationPage, { signal: page.signal });
    },
    createConversation: (title, signal) =>
      call('POST', ROUTES.conversations, parseConversation, { body: title === undefined ? {} : { title }, signal }),
    getConversation: (id, signal) => call('GET', ROUTES.conversation(id), parseConversationDetail, { signal }),
    deleteConversation: (id, signal) => call('DELETE', ROUTES.conversation(id), nothing, { signal }),

    setFeedback: (messageId, rating, reason, signal) =>
      call('PUT', ROUTES.feedback(messageId), parseFeedback, {
        // Leaving `reason` out clears an earlier one, so it is only sent when given.
        body: reason === undefined ? { rating } : { rating, reason },
        signal,
      }),
    clearFeedback: (messageId, signal) => call('DELETE', ROUTES.feedback(messageId), nothing, { signal }),
    async listAdminFeedback(page = {}) {
      const path = ROUTES.adminFeedback + pageQuery(page, { rating: page.rating });
      return call('GET', path, parseAdminFeedbackPage, { signal: page.signal });
    },

    getAdminMetrics: (signal) => call('GET', ROUTES.adminMetrics, parseAdminMetrics, { signal }),
    async listDigests(kind, signal) {
      try {
        return await call('GET', kind ? `${ROUTES.adminDigests}?kind=${encodeURIComponent(kind)}` : ROUTES.adminDigests, parseDigests, { signal });
      } catch (error) {
        if (error instanceof AssistantApiError && (error.status === 404 || error.status === 405)) return null;
        throw error;
      }
    },

    async listDocuments(page = {}) {
      const path = ROUTES.documents + pageQuery(page, { collection: page.collection });
      return call('GET', path, parseDocumentPage, { signal: page.signal });
    },
  };
}
