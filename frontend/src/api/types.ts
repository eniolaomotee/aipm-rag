/**
 * The contract between this frontend and the PM Assistant backend.
 *
 * The answer shape mirrors `AssistantAnswer.to_dict()` in
 * `src/aipm_rag/assistant.py`. The HTTP layer around it is `src/aipm_rag/api.py`,
 * documented in the backend's `docs/api.md`; everything specific to HTTP
 * lives in httpClient.ts.
 */

export type EvidenceLevel = 'sufficient' | 'partial' | 'none';

/** A cited passage, described from the backend's own database record. */
export interface Source {
  chunk_id: number;
  document_title: string;
  // Everything below is shown when the backend provides it. A field that is
  // left out is not shown; a field sent as null is shown as "none recorded"
  // where that is worth saying.
  document_id?: string;
  /** Page number (PDF), sheet position (Excel) or null (Word). */
  page?: number | null;
  chunk_index?: number;
  version_number?: number;
  /** school | general | template | approved_faq | project_file */
  source_type?: string;
  collection?: string | null;
  attribution?: string | null;
  usage_conditions?: string | null;
}

export interface AssistantAnswer {
  /** The answer, or a fixed sentence when the assistant declines. */
  answer: string;
  /** Cited passages in citation order. Empty when declining. */
  sources: Source[];
  /** True when the assistant declined to answer. */
  insufficient_context: boolean;
  evidence_level: EvidenceLevel;
  /** Partial: what is not covered. None: why there is no answer. */
  limitation: string | null;
  /** Everything retrieval returned, best first, cited or not. */
  retrieved_chunk_ids: number[];
  /** References the model gave that matched no retrieved passage. */
  rejected_citations: string[];
}

/**
 * Why a question got no result, as the interface distinguishes it.
 *
 * From "invalid_input" to "internal_error": reported by the backend in a
 * structured error body (several of its codes can map to one of these; see
 * httpClient.ts). "gateway_error": a 5xx with an empty body, which the
 * backend never sends, so it came from a proxy in front of it. The rest are
 * decided in the browser.
 */
export type ApiErrorCode =
  | 'invalid_input'
  | 'invalid_request'
  | 'busy'
  | 'configuration_error'
  | 'retrieval_failed'
  | 'model_unavailable'
  | 'generation_failed'
  | 'internal_error'
  | 'gateway_error'
  | 'network_error'
  | 'timeout'
  | 'invalid_response'
  | 'unknown';

export class AssistantApiError extends Error {
  readonly code: ApiErrorCode;
  readonly status?: number;
  /** The backend's ID for the request, for finding it in the server log. */
  readonly requestId?: string;
  /** For "busy": how many seconds the backend asked the caller to wait. */
  readonly retryAfterS?: number;

  constructor(code: ApiErrorCode, message: string, status?: number, requestId?: string, retryAfterS?: number) {
    super(message);
    this.name = 'AssistantApiError';
    this.code = code;
    this.status = status;
    this.requestId = requestId;
    this.retryAfterS = retryAfterS;
  }
}

/**
 * "unavailable": the backend is down, or up but unable to answer (database
 * or model). "unknown": it answered but has no readiness route.
 */
export type BackendHealth = 'ok' | 'unavailable' | 'unknown';

/**
 * Why the backend cannot answer. The first three are decided in the browser:
 * nothing answered, a proxy answered in the backend's place, or the
 * readiness check never finished. The others are what `GET /ready` reports
 * in `checks.database.reason` and `checks.model.reason`. "not_ready" is any
 * reason this interface does not know; the report then carries the
 * backend's own words in `detail`.
 */
export type HealthProblem =
  | 'unreachable'
  | 'gateway'
  | 'check_timeout'
  | 'database'
  | 'no_documents'
  | 'model_unreachable'
  | 'model_not_installed'
  | 'model_cannot_load'
  | 'model_load_timeout'
  | 'model_client_missing'
  | 'not_ready';

export interface HealthReport {
  status: BackendHealth;
  /** Set when the status is "unavailable". */
  problem?: HealthProblem;
  /** The backend's own reason, when it is one this interface has no wording for. */
  detail?: string;
}

export interface AskOptions {
  /** How many passages to retrieve, 1 to 20. The backend's default is 5. */
  k?: number;
  signal?: AbortSignal;
}

/** Everything the interface needs from a backend. Two adapters implement it. */
export interface AssistantClient {
  readonly kind: 'http' | 'mock';
  ask(question: string, options?: AskOptions): Promise<AssistantAnswer>;
  /**
   * Whether a question can be answered now. This can take minutes: the
   * backend loads its language model before it replies. `onAlive` is called
   * as soon as the backend is known to be running, so the interface can say
   * "loading" instead of nothing while the rest of the check runs.
   */
  health(signal?: AbortSignal, onAlive?: () => void): Promise<HealthReport>;
}

/** `max_question_chars` in the backend's GenerationConfig. */
export const MAX_QUESTION_CHARS = 4000;
