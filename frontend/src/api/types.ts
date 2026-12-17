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

/** What an answer rests on: the documents, the model's own knowledge (unchecked), or nothing. */
export type AnswerBasis = 'documents' | 'general_knowledge' | 'none' | 'workflow' | 'connectors';

/** A guided activity the backend offers, such as planning a sprint. From `GET /workflows`. */
export interface Workflow {
  /** What to send as `workflow` to start it. */
  name: string;
  title: string;
  /** One sentence saying what it produces. */
  description: string;
  /** What to send as the question when starting it, shown as the user's turn. */
  starter: string;
  /** How many questions it asks. */
  steps: number;
}

/** Where a conversation stands in a workflow. Carried by every answer given while one is in progress. */
export interface WorkflowState {
  name: string;
  title: string;
  /** The number of the question now waiting for a reply, from 1. Equal to `steps` once done. */
  step: number;
  steps: number;
  /** The question waiting for a reply. Null once done. */
  question: string | null;
  /** True on the answer that carries the result. The conversation is then no longer in a workflow. */
  done: boolean;
}

/** A task as given to the scheduler. */
export interface ScheduleTask {
  /** Unique in the list. */
  id: string;
  name: string;
  /** Working days. */
  duration_days: number;
  /** The ids of the tasks that must finish before this one starts. */
  depends_on: string[];
}

/**
 * A task as scheduled. Day numbers count working days, the project's first
 * being 1, and both ends are inclusive: a 3-day task starting on day 1
 * finishes on day 3.
 */
export interface ScheduledTask extends ScheduleTask {
  start_date: string;
  finish_date: string;
  earliest_start: number;
  earliest_finish: number;
  latest_start: number;
  latest_finish: number;
  /** How many working days it can slip without delaying the project. */
  slack_days: number;
  /** True when it cannot slip at all. */
  critical: boolean;
}

/** When each task of a project can run and which cannot slip, computed by the server, never by the model. */
export interface Schedule {
  start_date: string;
  finish_date: string;
  /** Working days from start to finish, inclusive. */
  duration_days: number;
  /** "weekdays": Monday to Friday. Holidays are not known. */
  calendar: string;
  /** The ids of one longest chain of dependent tasks, in order. */
  critical_path: string[];
  /** In an order in which every task comes after those it depends on. */
  tasks: ScheduledTask[];
  /** The days off the scheduler skipped besides weekends, `YYYY-MM-DD`. Absent from a server that knows none. */
  holidays?: string[];
}

/** One value a connector needs from the user to connect, such as a site address or a token. */
export interface ConnectorField {
  /** The key in the request. */
  name: string;
  label: string;
  /** Shown as a password field. The backend never returns a secret. */
  secret: boolean;
}

/** An outside service the assistant can use for the signed-in user, and whether they have connected it. */
export interface Connector {
  /** Used in paths: "jira". */
  name: string;
  title: string;
  connected: boolean;
  /** How the service names the connected account, for display. */
  account: string | null;
  connected_at: string | null;
  fields: ConnectorField[];
  /**
   * How the user connects. "oauth": they approve access on the service's own
   * page and type nothing here. "credentials": they type the `fields`. A server
   * from before this says nothing, which means "credentials".
   */
  auth: 'oauth' | 'credentials';
  /** For Jira, the site in use. Null when not connected, or when the account has several and none is chosen. */
  site: ConnectorSite | null;
}

/** One site of the service that the approved account can reach. */
export interface ConnectorSite {
  id: string;
  name: string;
  url: string;
}

/** Where to send the browser for the user to approve access. The page must not build or change the address. */
export interface ConnectionStart {
  authorize_url: string;
  expires_at: string;
}

/** What the server says once the approval has been handed to it. */
export interface ConnectionResult {
  connector: Connector;
  /** The path given when the connection was started, or null. A path on this site only. */
  return_to: string | null;
}

/** The longest value the backend accepts for one field. */
export const MAX_CREDENTIAL_CHARS = 1000;

/** Something read from a connected service, such as Jira, to write an answer. The summary is the server's. */
export interface ConnectorRead {
  connector: string;
  operation: string;
  summary: string;
}

export type ActionStatus = 'pending' | 'running' | 'done' | 'failed' | 'cancelled' | 'expired';

/**
 * A change to a connected service that the assistant proposes and only the
 * user can make happen, by confirming it. `summary` and `details` are written
 * by the server from the exact arguments it will send.
 */
export interface ConnectorAction {
  id: string;
  connector: string;
  operation: string;
  summary: string;
  /** The arguments that will be sent. Their shape depends on the operation. */
  details: Record<string, unknown>;
  status: ActionStatus;
  /** Done: `{summary, data}`. Failed: `{code, message}` and `partial` when part of it was applied. */
  result: Record<string, unknown> | null;
  conversation_id: string | null;
  message_id: string | null;
  created_at: string;
  /** A pending action not confirmed by then can no longer run. */
  expires_at: string;
}

/** Sent as `workflow` to leave the one in progress. */
export const LEAVE_WORKFLOW = 'none';

export const GENERAL_GUIDANCE_NOTICE =
  'This is general guidance. It does not come from your course documents, so check it against them.';

/** An answer stored before `basis` existed has none: then it declined, or it came from the documents. */
export function basisOf(answer: Pick<AssistantAnswer, 'basis' | 'insufficient_context'>): AnswerBasis {
  return answer.basis ?? (answer.insufficient_context ? 'none' : 'documents');
}

export interface AssistantAnswer {
  /** Left out by older backends and older stored answers; read it with `basisOf`. */
  basis?: AnswerBasis;
  /** Present on every answer given while a guided workflow is in progress, and on the one that ends it. */
  workflow?: WorkflowState;
  /** The schedule a `project_schedule` workflow ends with, for the chart. */
  schedule?: Schedule;
  /** What was read from connected services for this answer, in order. */
  connector_reads?: ConnectorRead[];
  /**
   * A change the user is asked to confirm, as it stood when the answer was
   * written. Its status afterwards is read from `getAction`.
   */
  proposed_action?: ConnectorAction | null;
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
  // The three below are planned (docs/api.md, "Follow-up questions"). A
  // backend that has not built them leaves them out.
  /** The conversation the answer was stored in, or null. */
  conversation_id?: string | null;
  /** The stored assistant message, for feedback, or null when nothing was stored. */
  message_id?: string | null;
  /** What was searched for: the question, or the follow-up made self-contained. */
  retrieval_query?: string;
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
  // Planned codes (docs/api.md, "All planned codes").
  | 'unauthenticated'
  | 'forbidden'
  | 'auth_unavailable'
  | 'storage_unavailable'
  /** `conversation_not_found` and `message_not_found`. */
  | 'not_found'
  /** The workflow named does not exist, or workflows are switched off on the server. */
  | 'workflow_not_found'
  /** The service refused the credentials given. Nothing was stored. */
  | 'connector_rejected_credentials'
  /** The service could not be reached, or did not answer in time. */
  | 'connector_unavailable'
  /** The approval that came back is unknown, expired, already used or another user's. */
  | 'oauth_state_invalid'
  /** This connector is connected through the service's sign-in, not typed details. */
  | 'connector_uses_oauth'
  /** This connector is connected with typed details, not the service's sign-in. */
  | 'connector_uses_credentials'
  /** The user has not approved access yet. */
  | 'connector_not_connected'
  /** No such saved schedule, or it is not this user's. */
  | 'saved_schedule_not_found'
  /** The user already has as many saved schedules as are allowed. */
  | 'saved_schedule_limit'
  /** The task list cannot be scheduled. The message names the task and says what to correct; it is safe to show. */
  | 'invalid_schedule'
  /** The action has already been confirmed or cancelled, or has expired. */
  | 'action_not_pending'
  | 'question_in_progress'
  | 'rate_limited'
  /** The sign-in link has been used, has expired or was never issued. */
  | 'invalid_link'
  /** Wrong address or password, or the current password was wrong. One code for every cause. */
  | 'invalid_credentials'
  /** The password does not meet the server's rule. */
  | 'weak_password'
  /** The address already has an invite that has not been revoked. */
  | 'invite_exists'
  | 'gateway_error'
  | 'network_error'
  | 'timeout'
  | 'invalid_response'
  | 'unknown';

/** What is kept of a schedule: its input. The dates are worked out again each time it is opened. */
export interface SavedScheduleInput {
  name: string;
  start_date: string;
  tasks: ScheduleTask[];
  holidays: string[];
}

export interface SavedSchedule extends SavedScheduleInput {
  id: string;
  created_at: string;
  updated_at: string;
}

/** A saved schedule as the list gives it: without its tasks. */
export interface SavedScheduleSummary {
  id: string;
  name: string;
  start_date: string;
  task_count: number;
  created_at: string;
  updated_at: string;
}

export const MAX_SAVED_NAME_CHARS = 120;

/** How many days off one schedule may name. */
export const MAX_HOLIDAYS = 100;

export class AssistantApiError extends Error {
  readonly code: ApiErrorCode;
  readonly status?: number;
  /** The backend's ID for the request, for finding it in the server log. */
  readonly requestId?: string;
  /** For "busy" and "rate_limited": how many seconds the backend asked the caller to wait. */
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
  /** Planned: `checks.storage`. Conversations cannot be saved. */
  | 'storage'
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
  /** Answer as the next turn of this conversation, and store it there. */
  conversationId?: string;
  /**
   * A workflow's name starts it in the conversation (which must be given);
   * `LEAVE_WORKFLOW` leaves the one in progress. Left out, the conversation
   * carries on as it is, and the question is the reply to a waiting one.
   */
  workflow?: string;
  /**
   * Called with what the backend is doing while the question waits and is
   * answered. Giving it asks through `POST /ask/events`; a backend without
   * that route is asked through `POST /ask` and reports nothing.
   */
  onProgress?: (progress: Progress) => void;
}

/** `using_connector` is reported only while a connected service is being read. */
export type Stage = 'using_connector' | 'searching' | 'reading' | 'writing' | 'checking_citations';

/** What the backend reports before the answer. No answer text is ever part of it. */
export type Progress =
  /** Waiting for a free slot; 1 is next. */
  | { kind: 'queued'; position: number }
  /** A stage has begun. `attempt` rises when the model is asked again. */
  | { kind: 'stage'; stage: Stage; attempt: number };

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

// ---------------------------------------------------------------------------
// Planned routes: sign-in, conversations, feedback, library.
//
// The shapes follow the "Planned" section of the backend's docs/api.md. The
// backend has not built them; the mock adapter stands in until it has.
// ---------------------------------------------------------------------------

export type Role = 'student' | 'admin';

/** `GET /me`. */
export interface User {
  id: string;
  email: string;
  name: string | null;
  role: Role;
  /** Whether a password is set. Null from a backend that signs in by link only. */
  has_password: boolean | null;
}

export interface Conversation {
  id: string;
  title: string | null;
  created_at: string;
  updated_at: string;
  /** Messages stored: two per answered question. */
  message_count: number;
}

export type Rating = 'up' | 'down';

export interface Feedback {
  message_id: string;
  rating: Rating;
  reason: string | null;
  created_at: string;
  updated_at: string;
}

export interface Message {
  id: string;
  role: 'user' | 'assistant';
  /** The question, or the answer's text. */
  content: string;
  created_at: string;
  /** For an assistant message, the answer as it was returned. Null for a question. */
  answer: AssistantAnswer | null;
  /** This user's rating of an assistant message, if any. */
  feedback: Feedback | null;
}

/** `GET /conversations/{id}`: the conversation and all its messages, oldest first. */
export interface ConversationDetail extends Conversation {
  messages: Message[];
  /**
   * The workflow in progress in this conversation, or null. This is where a
   * reopened conversation stands; the copies on its messages are for display.
   * Left out by a backend from before workflows.
   */
  workflow?: WorkflowState | null;
}

/** One entry of `GET /admin/feedback`. It never says who the student is. */
export interface AdminFeedback {
  id: string;
  message_id: string;
  rating: Rating;
  reason: string | null;
  created_at: string;
  updated_at: string;
  question: string;
  retrieval_query: string;
  answer: AssistantAnswer;
}

/** One entry of `GET /documents`: a document the assistant can cite. */
export interface LibraryDocument {
  document_id: string;
  title: string;
  /** pdf | docx | xlsx */
  file_type: string;
  source_type: string;
  collection: string | null;
  attribution: string | null;
  usage_conditions: string | null;
  version_number: number;
}

/** A signed-in session, as `POST /auth/sessions` returns it. */
export interface Session {
  /** Sent as `Authorization: Bearer` on every later request. */
  token: string;
  /** When the session ends by itself. */
  expires_at: string;
  user: User;
}

/** An address an admin has allowed to sign in. */
export interface Invite {
  id: string;
  email: string;
  role: Role;
  created_at: string;
  /** When it was withdrawn, or null while it stands. */
  revoked_at: string | null;
  /** When its holder last signed in, or null if never. */
  last_sign_in_at: string | null;
}

/** One page of a list. `nextCursor` is null when there is no more. */
export interface Page<T> {
  items: T[];
  nextCursor: string | null;
}

export interface PageOptions {
  /** 1 to 100. The backend's default is 20. */
  limit?: number;
  cursor?: string;
  signal?: AbortSignal;
}

/**
 * Everything the signed-in interface needs from a backend: the assistant,
 * and the planned routes around it.
 */
export interface WorkspaceClient extends AssistantClient {
  me(signal?: AbortSignal): Promise<User>;

  /** The guided workflows on offer, in the order to show them. Empty when the server has none. */
  listWorkflows(signal?: AbortSignal): Promise<Workflow[]>;
  /** Leave the workflow in progress in a conversation. Nothing is added to the thread. Safe when there is none. */
  leaveWorkflow(conversationId: string, signal?: AbortSignal): Promise<void>;

  /** The connectors switched on, with this user's state. Empty when the server has none. */
  listConnectors(signal?: AbortSignal): Promise<Connector[]>;
  /**
   * Connect with the values for the connector's fields. The backend checks
   * them with the service before storing them, and replaces any stored before.
   */
  connect(name: string, credentials: Record<string, string>, signal?: AbortSignal): Promise<Connector>;
  /** Forget this user's credentials. Nothing is changed in the service. Safe when there were none. */
  disconnect(name: string, signal?: AbortSignal): Promise<void>;
  /**
   * Begin connecting through the service's own sign-in. `returnTo` is a path on
   * this site to come back to afterwards; the server keeps it and hands it back.
   */
  startConnection(name: string, returnTo?: string, signal?: AbortSignal): Promise<ConnectionStart>;
  /** Hand over what the service sent back with the browser. Usable once. */
  finishConnection(name: string, code: string, state: string, signal?: AbortSignal): Promise<ConnectionResult>;
  /** The sites the approved account can reach, asked of the service at that moment. */
  listConnectorSites(name: string, signal?: AbortSignal): Promise<ConnectorSite[]>;
  /** Use one of those sites. The connector comes back connected. */
  chooseConnectorSite(name: string, id: string, signal?: AbortSignal): Promise<Connector>;

  /**
   * Schedule a task list by the critical path method. The server does the
   * arithmetic; no model is asked and nothing is stored.
   */
  computeSchedule(startDate: string, tasks: ScheduleTask[], signal?: AbortSignal, holidays?: string[]): Promise<Schedule>;

  /**
   * Whether this server drafts plans from a description. False from a server
   * without the route, or with guided workflows switched off.
   */
  canDraftPlan(signal?: AbortSignal): Promise<boolean>;
  /**
   * Ask the model for a task list from a description of a project. The server
   * checks and schedules it. It counts as a question, and nothing is stored.
   */
  draftPlan(description: string, startDate?: string, signal?: AbortSignal): Promise<PlanDraft>;

  /** The user's saved schedules, most recently updated first. Null from a server that does not keep them. */
  listSavedSchedules(signal?: AbortSignal): Promise<SavedScheduleSummary[] | null>;
  getSavedSchedule(id: string, signal?: AbortSignal): Promise<SavedSchedule>;
  /** Keep a schedule's input under a name. Refused if it could not be scheduled. */
  createSavedSchedule(input: SavedScheduleInput, signal?: AbortSignal): Promise<SavedSchedule>;
  /** Replace everything about a saved schedule. */
  replaceSavedSchedule(id: string, input: SavedScheduleInput, signal?: AbortSignal): Promise<SavedSchedule>;
  deleteSavedSchedule(id: string, signal?: AbortSignal): Promise<void>;

  /** A proposed action as it stands now. */
  getAction(id: string, signal?: AbortSignal): Promise<ConnectorAction>;
  /**
   * Run a pending action, once, and wait for the service. Resolves with the
   * action `done` or `failed`; rejects with `action_not_pending` when it has
   * already been confirmed or cancelled, or has expired.
   */
  confirmAction(id: string, signal?: AbortSignal): Promise<ConnectorAction>;
  /** Cancel a pending action. Nothing is changed in the service. */
  cancelAction(id: string, signal?: AbortSignal): Promise<ConnectorAction>;

  /**
   * Ask for a sign-in link to be emailed. Resolves in the same way whether
   * or not the address is invited: the backend does not say, by design.
   */
  requestSignInLink(email: string, signal?: AbortSignal): Promise<void>;
  /** Exchange the token of an emailed link for a session. A link works once. */
  startSession(linkToken: string, signal?: AbortSignal): Promise<Session>;
  /**
   * Create an account with a password. Resolves in the same way whether or
   * not the address already has one: a confirmation link is emailed, and the
   * password counts only once that link has been opened.
   */
  register(email: string, password: string, signal?: AbortSignal): Promise<void>;
  /** Sign in with a password. Every cause of refusal is `invalid_credentials`. */
  startPasswordSession(email: string, password: string, signal?: AbortSignal): Promise<Session>;
  /**
   * Set a first password or replace one. The current password is needed
   * unless this session began from an emailed link.
   */
  setPassword(password: string, currentPassword?: string, signal?: AbortSignal): Promise<void>;
  /** End the current session. Not an error when it has already ended. */
  endSession(signal?: AbortSignal): Promise<void>;

  /** Admins only. */
  listInvites(options?: PageOptions): Promise<Page<Invite>>;
  createInvite(email: string, signal?: AbortSignal): Promise<Invite>;
  /** Withdraws the invite and ends its holder's sessions. */
  revokeInvite(id: string, signal?: AbortSignal): Promise<void>;

  listConversations(options?: PageOptions): Promise<Page<Conversation>>;
  createConversation(title?: string, signal?: AbortSignal): Promise<Conversation>;
  getConversation(id: string, signal?: AbortSignal): Promise<ConversationDetail>;
  deleteConversation(id: string, signal?: AbortSignal): Promise<void>;

  /** One rating per answer; sending another replaces it. No reason clears an earlier one. */
  setFeedback(messageId: string, rating: Rating, reason?: string, signal?: AbortSignal): Promise<Feedback>;
  clearFeedback(messageId: string, signal?: AbortSignal): Promise<void>;
  /** Admins only. */
  listAdminFeedback(options?: PageOptions & { rating?: Rating }): Promise<Page<AdminFeedback>>;
  /** How the server is doing since it started. Admins only. */
  getAdminMetrics(signal?: AbortSignal): Promise<AdminMetrics>;
  /**
   * The newest drafts written by the scheduled jobs, most recent first, at
   * most 20; of one kind when one is named. Admins only. Null when the server
   * has digests switched off, or is from before them.
   */
  listDigests(kind?: DigestKind, signal?: AbortSignal): Promise<Digest[] | null>;

  listDocuments(options?: PageOptions & { collection?: 'school' | 'general' }): Promise<Page<LibraryDocument>>;
}

/** Limits the backend applies to the planned request bodies. */
export const MAX_TITLE_CHARS = 200;
/** The longest address the backend accepts. */
export const MAX_EMAIL_CHARS = 320;
/** The server's rule for a password: its length, and nothing else. */
export const MIN_PASSWORD_CHARS = 10;
export const MAX_PASSWORD_CHARS = 128;

/** A password's length as the server counts it: in characters, so an emoji is one. */
export function passwordLength(password: string): number {
  return [...password].length;
}

/** Whether text has the shape of an email address. Only the backend knows whether it is invited. */
export function looksLikeEmail(text: string): boolean {
  const value = text.trim();
  return value.length <= MAX_EMAIL_CHARS && /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(value);
}
export const MAX_FEEDBACK_REASON_CHARS = 1000;

/** How long one stage of answering took, over the answers the server still remembers. */
export interface TimingSummary {
  count: number;
  median_ms: number;
  p95_ms: number;
  max_ms: number;
}

export interface RatingTotals {
  up: number;
  down: number;
  /** Thumbs-down as a share of all ratings, 0 to 1. Null until there is a rating. */
  down_share: number | null;
}

/**
 * `GET /admin/metrics`: counts and timings since the server process started,
 * the queue right now, the answer cache and the rating totals.
 *
 * The backend may add keys, and a part it could not work out is left out or
 * null. So every part is optional here: null means "not reported", which is
 * not the same as zero and must not be shown as zero.
 */
export interface AdminMetrics {
  uptime_s: number | null;
  answers: { total: number; declined: number; follow_ups: number } | null;
  cache: { hit: number; miss: number; off: number; entries: number | null; given_from_entries: number | null } | null;
  /** How many requests ended in each error code. Empty when none did. */
  errors: Record<string, number>;
  /** What the model provider did wrong, by kind of error. */
  model_failures: Record<string, number>;
  left_the_queue: number | null;
  /** By stage: total, queue, search, generate, from_cache, and any the backend adds. */
  timings: Record<string, TimingSummary>;
  queue: { answering: number; waiting: number; max_concurrent: number | null; max_waiting: number | null } | null;
  /** Null when the application database could not be read. */
  feedback: (RatingTotals & { last_7_days: RatingTotals | null }) | null;
}

/** A project description for a draft plan: the server's limits, after trimming. */
export const MIN_DESCRIPTION_CHARS = 10;
export const MAX_DESCRIPTION_CHARS = 2000;

/** The body of `POST /schedules/draft`: a task list the model proposed, checked and scheduled by the server. */
export interface PlanDraft {
  /** A schedule's input, ready to edit, schedule again or save. */
  draft: { start_date: string; tasks: ScheduleTask[]; holidays: string[] };
  schedule: Schedule;
  /** What the model assumed where the description did not say. Written by the model; may be empty. */
  assumptions: string[];
  /** Fixed text from the server, to be shown with the draft. */
  notice: string;
  /** The time the description gave, in working days as the model read it; null when it gave none. */
  target_days: number | null;
}

export const DIGEST_KINDS = ['standup', 'overdue', 'weekly', 'critical'] as const;
export type DigestKind = (typeof DIGEST_KINDS)[number];

/**
 * A draft written by a scheduled job, for a person to review. `text` is plain
 * text holding words copied from Jira issues: it is shown as stored, never as
 * HTML or Markdown, and a link inside it is not made clickable.
 */
export interface Digest {
  id: string;
  kind: DigestKind;
  text: string;
  created_at: string;
}
