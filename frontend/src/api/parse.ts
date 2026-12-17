import {
  AssistantApiError,
  type ActionStatus,
  type AdminFeedback,
  type AdminMetrics,
  type AssistantAnswer,
  type ConnectionResult,
  type ConnectionStart,
  type Connector,
  DIGEST_KINDS,
  type Digest,
  type ConnectorSite,
  type ConnectorAction,
  type ConnectorRead,
  type Conversation,
  type ConversationDetail,
  type EvidenceLevel,
  type Feedback,
  type Invite,
  type LibraryDocument,
  type Message,
  type Page,
  type Progress,
  type Rating,
  type RatingTotals,
  type Role,
  type PlanDraft,
  type SavedSchedule,
  type SavedScheduleSummary,
  type Schedule,
  type ScheduleTask,
  type ScheduledTask,
  type Session,
  type Source,
  type Stage,
  type TimingSummary,
  type User,
  type Workflow,
  type WorkflowState,
} from './types';

/**
 * Check a response body against the contract before the interface uses it.
 * A body that does not match is an `invalid_response` error, never a
 * half-rendered answer.
 */

const LEVELS: EvidenceLevel[] = ['sufficient', 'partial', 'none'];

function fail(what: string): never {
  throw new AssistantApiError('invalid_response', `The response is not a valid answer: ${what}.`);
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function text(record: Record<string, unknown>, key: string): string {
  const value = record[key];
  if (typeof value !== 'string') fail(`${key} must be text`);
  return value;
}

function optionalText(record: Record<string, unknown>, key: string): string | null {
  const value = record[key];
  if (value === null || value === undefined) return null;
  if (typeof value !== 'string') fail(`${key} must be text or null`);
  return value;
}

function whole(record: Record<string, unknown>, key: string): number {
  const value = record[key];
  if (typeof value !== 'number' || !Number.isInteger(value)) fail(`${key} must be a whole number`);
  return value;
}

/**
 * Copy an optional source field, keeping the difference between "left out"
 * (not copied) and "sent as null". A value of the wrong type is refused.
 */
function copyOptional(
  from: Record<string, unknown>,
  to: Record<string, unknown>,
  key: string,
  kind: 'text' | 'whole',
  nullable: boolean,
): void {
  const value = from[key];
  if (value === undefined) return;

  if (value === null) {
    if (!nullable) fail(`${key} cannot be null`);
  } else if (kind === 'text' ? typeof value !== 'string' : !Number.isInteger(value)) {
    fail(`${key} must be ${kind === 'text' ? 'text' : 'a whole number'}`);
  }

  to[key] = value;
}

function parseSource(value: unknown): Source {
  if (!isRecord(value)) fail('a source is not an object');

  // A citation needs at least something to point at and something to call it.
  const source: Record<string, unknown> = {
    chunk_id: whole(value, 'chunk_id'),
    document_title: text(value, 'document_title'),
  };

  copyOptional(value, source, 'document_id', 'text', false);
  copyOptional(value, source, 'page', 'whole', true);
  copyOptional(value, source, 'chunk_index', 'whole', false);
  copyOptional(value, source, 'version_number', 'whole', false);
  copyOptional(value, source, 'source_type', 'text', false);
  copyOptional(value, source, 'collection', 'text', true);
  copyOptional(value, source, 'attribution', 'text', true);
  copyOptional(value, source, 'usage_conditions', 'text', true);

  return source as unknown as Source;
}

function wholeNumber(value: unknown, least: number): value is number {
  return typeof value === 'number' && Number.isInteger(value) && value >= least;
}

function parseWorkflowState(body: unknown): WorkflowState {
  if (!isRecord(body)) fail('workflow is not an object');
  const { step, steps, question, done } = body;
  if (!wholeNumber(steps, 1) || !wholeNumber(step, 1) || step > steps) fail('workflow step must be within its steps');
  if (typeof done !== 'boolean') fail('workflow done must be true or false');
  if (question !== null && typeof question !== 'string') fail('workflow question must be text or null');
  // A workflow still in progress has a question waiting; without one there is nothing to reply to.
  if (!done && !question) fail('a workflow in progress must have a question');
  return { name: text(body, 'name'), title: text(body, 'title'), step, steps, question: done ? null : question, done };
}

export function parseWorkflows(body: unknown): Workflow[] {
  if (!isRecord(body) || !Array.isArray(body.workflows)) fail('workflows must be a list');
  return body.workflows.map((item) => {
    if (!isRecord(item)) fail('a workflow is not an object');
    if (!wholeNumber(item.steps, 1)) fail('a workflow must ask at least one question');
    return {
      name: text(item, 'name'),
      title: text(item, 'title'),
      description: text(item, 'description'),
      starter: text(item, 'starter'),
      steps: item.steps,
    };
  });
}

const DAY = /^\d{4}-\d{2}-\d{2}$/;

function day(record: Record<string, unknown>, key: string): string {
  const value = record[key];
  if (typeof value !== 'string' || !DAY.test(value) || Number.isNaN(Date.parse(`${value}T00:00:00Z`))) {
    fail(`${key} must be a date`);
  }
  return value;
}

/** A schedule whose figures do not hold together would draw a wrong chart, so it is refused whole. */
function parseTaskInput(item: unknown): ScheduleTask {
  if (!isRecord(item)) fail('a saved task is not an object');
  if (!wholeNumber(item.duration_days, 1)) fail('a saved task has no length');
  const after = item.depends_on ?? [];
  if (!Array.isArray(after) || !after.every((id) => typeof id === 'string')) fail('depends_on must be a list of ids');
  return { id: text(item, 'id'), name: text(item, 'name'), duration_days: item.duration_days, depends_on: after as string[] };
}

export function parseSavedSchedule(body: unknown): SavedSchedule {
  if (!isRecord(body)) fail('a saved schedule is not an object');
  if (!Array.isArray(body.tasks) || body.tasks.length === 0) fail('a saved schedule must have tasks');
  const holidays = body.holidays ?? [];
  if (!Array.isArray(holidays) || !holidays.every((date) => typeof date === 'string')) fail('holidays must be a list of dates');
  return {
    id: text(body, 'id'),
    name: text(body, 'name'),
    start_date: day(body, 'start_date'),
    tasks: body.tasks.map(parseTaskInput),
    holidays: holidays as string[],
    created_at: text(body, 'created_at'),
    updated_at: text(body, 'updated_at'),
  };
}

/** The body of `GET /saved-schedules`: `{saved_schedules}`. One that cannot be read is left out, not the whole list. */
export function parseSavedSchedules(body: unknown): SavedScheduleSummary[] {
  if (!isRecord(body) || !Array.isArray(body.saved_schedules)) fail('the list of saved schedules is missing');
  return body.saved_schedules.flatMap((item): SavedScheduleSummary[] => {
    try {
      if (!isRecord(item)) return [];
      return [
        {
          id: text(item, 'id'),
          name: text(item, 'name'),
          start_date: day(item, 'start_date'),
          task_count: wholeNumber(item.task_count, 0) ? item.task_count : 0,
          created_at: text(item, 'created_at'),
          updated_at: text(item, 'updated_at'),
        },
      ];
    } catch {
      return [];
    }
  });
}

/** The body of `POST /schedules`: `{schedule}`. */
export function parseComputedSchedule(body: unknown): Schedule {
  if (!isRecord(body)) throw new Error('The schedule response is not an object.');
  return parseSchedule(body.schedule);
}

export function parseSchedule(body: unknown): Schedule {
  if (!isRecord(body)) fail('a schedule is not an object');
  if (!wholeNumber(body.duration_days, 1)) fail('a schedule must last at least a day');
  if (!Array.isArray(body.tasks) || body.tasks.length === 0) fail('a schedule must have tasks');
  const length = body.duration_days;
  const ids = (value: unknown, what: string): string[] => {
    if (!Array.isArray(value) || !value.every((id) => typeof id === 'string')) fail(`${what} must be a list of ids`);
    return value as string[];
  };

  const tasks: ScheduledTask[] = body.tasks.map((item) => {
    if (!isRecord(item)) fail('a task is not an object');
    const { duration_days: days, earliest_start: es, earliest_finish: ef, latest_start: ls, latest_finish: lf, slack_days: slack } = item;
    if (!wholeNumber(days, 1) || !wholeNumber(es, 1) || !wholeNumber(ef, 1) || !wholeNumber(ls, 1) || !wholeNumber(lf, 1)) {
      fail('a task has a day that is not a whole number');
    }
    if (ef - es + 1 !== days || lf - ls + 1 !== days || ls < es || lf > length) fail('a task does not fit its schedule');
    if (!wholeNumber(slack, 0) || slack !== ls - es) fail('a task has the wrong slack');
    if (typeof item.critical !== 'boolean') fail('critical must be true or false');
    return {
      id: text(item, 'id'),
      name: text(item, 'name'),
      duration_days: days,
      depends_on: ids(item.depends_on ?? [], 'depends_on'),
      start_date: day(item, 'start_date'),
      finish_date: day(item, 'finish_date'),
      earliest_start: es,
      earliest_finish: ef,
      latest_start: ls,
      latest_finish: lf,
      slack_days: slack,
      critical: item.critical,
    };
  });

  return {
    start_date: day(body, 'start_date'),
    finish_date: day(body, 'finish_date'),
    duration_days: length,
    calendar: typeof body.calendar === 'string' ? body.calendar : 'weekdays',
    critical_path: ids(body.critical_path ?? [], 'critical_path'),
    tasks,
    // Marked on the chart only; days that are not dates are left out and the schedule is still drawn.
    ...(Array.isArray(body.holidays)
      ? { holidays: body.holidays.filter((date): date is string => typeof date === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(date)) }
      : {}),
  };
}

export function parseConnector(body: unknown): Connector {
  if (!isRecord(body)) fail('a connector is not an object');
  if (typeof body.connected !== 'boolean') fail('connected must be true or false');
  if (!Array.isArray(body.fields)) fail('fields must be a list');
  return {
    name: text(body, 'name'),
    title: text(body, 'title'),
    connected: body.connected,
    account: optionalText(body, 'account'),
    connected_at: optionalText(body, 'connected_at'),
    fields: body.fields.map((field) => {
      if (!isRecord(field)) fail('a field is not an object');
      return { name: text(field, 'name'), label: text(field, 'label'), secret: field.secret === true };
    }),
    // A server from before sign-in with the service says nothing: the user types the fields.
    auth: body.auth === 'oauth' ? 'oauth' : 'credentials',
    site: isRecord(body.site) ? parseSite(body.site) : null,
  };
}

function parseSite(body: unknown): ConnectorSite {
  if (!isRecord(body)) fail('a site is not an object');
  return { id: text(body, 'id'), name: text(body, 'name'), url: text(body, 'url') };
}

export function parseSites(body: unknown): ConnectorSite[] {
  if (!isRecord(body) || !Array.isArray(body.sites)) fail('sites must be a list');
  return body.sites.map(parseSite);
}

export function parseConnectionStart(body: unknown): ConnectionStart {
  if (!isRecord(body)) fail('a connection start is not an object');
  return { authorize_url: text(body, 'authorize_url'), expires_at: text(body, 'expires_at') };
}

export function parseConnectionResult(body: unknown): ConnectionResult {
  if (!isRecord(body)) fail('a connection result is not an object');
  return { connector: parseConnector(body.connector), return_to: optionalText(body, 'return_to') };
}

export function parseConnectors(body: unknown): Connector[] {
  if (!isRecord(body) || !Array.isArray(body.connectors)) fail('connectors must be a list');
  return body.connectors.map(parseConnector);
}

const ACTION_STATUSES: readonly ActionStatus[] = ['pending', 'running', 'done', 'failed', 'cancelled', 'expired'];

/**
 * An action is something the user is asked to approve, so one that cannot be
 * read in full is refused: the page must not offer to confirm what it cannot show.
 */
export function parseAction(body: unknown): ConnectorAction {
  if (!isRecord(body)) fail('an action is not an object');
  const { status, details, result } = body;
  if (typeof status !== 'string' || !ACTION_STATUSES.includes(status as ActionStatus)) {
    fail('an action has a status this page does not know');
  }
  if (!isRecord(details)) fail('an action must say what it will send');
  if (typeof body.summary !== 'string' || !body.summary.trim()) fail('an action must say what it does');
  if (result !== null && result !== undefined && !isRecord(result)) fail('an action result must be an object or null');
  return {
    id: text(body, 'id'),
    connector: text(body, 'connector'),
    operation: text(body, 'operation'),
    summary: text(body, 'summary'),
    details,
    status: status as ActionStatus,
    result: result ?? null,
    conversation_id: optionalText(body, 'conversation_id'),
    message_id: optionalText(body, 'message_id'),
    created_at: text(body, 'created_at'),
    expires_at: text(body, 'expires_at'),
  };
}

function parseRead(value: unknown): ConnectorRead {
  if (!isRecord(value)) fail('a connector read is not an object');
  return { connector: text(value, 'connector'), operation: text(value, 'operation'), summary: text(value, 'summary') };
}

export function parseAnswer(body: unknown): AssistantAnswer {
  if (!isRecord(body)) fail('it is not an object');

  const level = body.evidence_level;
  if (typeof level !== 'string' || !LEVELS.includes(level as EvidenceLevel)) {
    fail('evidence_level must be sufficient, partial or none');
  }

  if (typeof body.insufficient_context !== 'boolean') fail('insufficient_context must be true or false');
  if (!Array.isArray(body.sources)) fail('sources must be a list');

  const retrieved = body.retrieved_chunk_ids;
  if (!Array.isArray(retrieved) || !retrieved.every((id) => Number.isInteger(id))) {
    fail('retrieved_chunk_ids must be a list of whole numbers');
  }

  // Optional in the contract: older backends may leave it out.
  const rejected = body.rejected_citations ?? [];
  if (!Array.isArray(rejected)) fail('rejected_citations must be a list');

  const answer: AssistantAnswer = {
    answer: text(body, 'answer'),
    sources: body.sources.map(parseSource),
    insufficient_context: body.insufficient_context,
    evidence_level: level as EvidenceLevel,
    limitation: optionalText(body, 'limitation'),
    retrieved_chunk_ids: retrieved as number[],
    rejected_citations: rejected.map(String),
  };

  // Planned fields: kept when sent, with the difference between "left out"
  // and null preserved.
  const planned = answer as unknown as Record<string, unknown>;
  copyOptional(body, planned, 'conversation_id', 'text', true);
  copyOptional(body, planned, 'message_id', 'text', true);
  copyOptional(body, planned, 'retrieval_query', 'text', false);

  // A value this page does not know is left out, and the answer is then read by its other fields.
  if (
    body.basis === 'documents' ||
    body.basis === 'general_knowledge' ||
    body.basis === 'none' ||
    body.basis === 'workflow' ||
    body.basis === 'connectors'
  ) {
    answer.basis = body.basis;
  }
  if (body.workflow !== undefined && body.workflow !== null) answer.workflow = parseWorkflowState(body.workflow);
  if (body.schedule !== undefined && body.schedule !== null) {
    // The answer's text says the same in words, so a chart that cannot be drawn is left out, not fatal.
    try {
      answer.schedule = parseSchedule(body.schedule);
    } catch {
      // No chart.
    }
  }
  if (body.connector_reads !== undefined && body.connector_reads !== null) {
    if (!Array.isArray(body.connector_reads)) fail('connector_reads must be a list');
    answer.connector_reads = body.connector_reads.map(parseRead);
  }
  if (body.proposed_action !== undefined && body.proposed_action !== null) {
    answer.proposed_action = parseAction(body.proposed_action);
  }
  if (answer.basis === 'general_knowledge' && answer.sources.length > 0) {
    fail('a general answer cannot have sources');
  }

  // The backend guarantees both; a response that breaks either would be
  // shown wrongly, so it is refused.
  // A workflow's own answer, and one from a connected tool, cite nothing and
  // decline nothing: their evidence level is "none" by design.
  const fromDocuments = answer.basis !== 'workflow' && answer.basis !== 'connectors';
  if (fromDocuments && answer.insufficient_context !== (answer.evidence_level === 'none')) {
    fail('insufficient_context and evidence_level disagree');
  }
  if (answer.insufficient_context && answer.sources.length > 0) {
    fail('a declined answer cannot have sources');
  }

  return answer;
}

// ---------------------------------------------------------------------------
// Planned routes
// ---------------------------------------------------------------------------

function record(value: unknown, what: string): Record<string, unknown> {
  if (!isRecord(value)) fail(`${what} is not an object`);
  return value;
}

function oneOf<T extends string>(value: Record<string, unknown>, key: string, allowed: readonly T[]): T {
  const found = value[key];
  if (typeof found !== 'string' || !allowed.includes(found as T)) fail(`${key} must be one of ${allowed.join(', ')}`);
  return found as T;
}

const ROLES: readonly Role[] = ['student', 'admin'];
const RATINGS: readonly Rating[] = ['up', 'down'];
const STAGES: readonly Stage[] = ['using_connector', 'searching', 'reading', 'writing', 'checking_citations'];

export function parseUser(body: unknown): User {
  const value = record(body, 'the user');
  return {
    id: text(value, 'id'),
    email: text(value, 'email'),
    name: optionalText(value, 'name'),
    role: oneOf(value, 'role', ROLES),
    has_password: typeof value.has_password === 'boolean' ? value.has_password : null,
  };
}

export function parseConversation(body: unknown): Conversation {
  const value = record(body, 'a conversation');
  return {
    id: text(value, 'id'),
    title: optionalText(value, 'title'),
    created_at: text(value, 'created_at'),
    updated_at: text(value, 'updated_at'),
    message_count: whole(value, 'message_count'),
  };
}

export function parseFeedback(body: unknown): Feedback {
  const value = record(body, 'feedback');
  return {
    message_id: text(value, 'message_id'),
    rating: oneOf(value, 'rating', RATINGS),
    reason: optionalText(value, 'reason'),
    created_at: text(value, 'created_at'),
    updated_at: text(value, 'updated_at'),
  };
}

function parseMessage(body: unknown): Message {
  const value = record(body, 'a message');
  const role = oneOf(value, 'role', ['user', 'assistant'] as const);
  const answer = value.answer === null || value.answer === undefined ? null : parseAnswer(value.answer);
  const feedback = value.feedback === null || value.feedback === undefined ? null : parseFeedback(value.feedback);

  // An answer without its body could only be shown as bare text, without
  // its evidence level or sources, so it is refused.
  if (role === 'assistant' && answer === null) fail('an assistant message has no answer');
  if (role === 'user' && (answer !== null || feedback !== null)) fail('a question carries an answer or feedback');

  return {
    id: text(value, 'id'),
    role,
    content: text(value, 'content'),
    created_at: text(value, 'created_at'),
    answer,
    feedback,
  };
}

export function parseConversationDetail(body: unknown): ConversationDetail {
  const value = record(body, 'a conversation');
  if (!Array.isArray(value.messages)) fail('messages must be a list');
  const detail: ConversationDetail = { ...parseConversation(value), messages: value.messages.map(parseMessage) };
  if (value.workflow !== undefined) {
    // The state in hand is one still in progress; a finished one is no state at all.
    const state = value.workflow === null ? null : parseWorkflowState(value.workflow);
    detail.workflow = state?.done ? null : state;
  }
  return detail;
}

function parseAdminFeedback(body: unknown): AdminFeedback {
  const value = record(body, 'feedback');
  return {
    id: text(value, 'id'),
    message_id: text(value, 'message_id'),
    rating: oneOf(value, 'rating', RATINGS),
    reason: optionalText(value, 'reason'),
    created_at: text(value, 'created_at'),
    updated_at: text(value, 'updated_at'),
    question: text(value, 'question'),
    retrieval_query: text(value, 'retrieval_query'),
    answer: parseAnswer(value.answer),
  };
}

function parseDocument(body: unknown): LibraryDocument {
  const value = record(body, 'a document');
  return {
    document_id: text(value, 'document_id'),
    title: text(value, 'title'),
    file_type: text(value, 'file_type'),
    source_type: text(value, 'source_type'),
    collection: optionalText(value, 'collection'),
    attribution: optionalText(value, 'attribution'),
    usage_conditions: optionalText(value, 'usage_conditions'),
    version_number: whole(value, 'version_number'),
  };
}

/** A list response: the items under `key`, and `next_cursor`. */
function parsePage<T>(body: unknown, key: string, parseItem: (item: unknown) => T): Page<T> {
  const value = record(body, 'the list');
  const items = value[key];
  if (!Array.isArray(items)) fail(`${key} must be a list`);
  return { items: items.map(parseItem), nextCursor: optionalText(value, 'next_cursor') };
}

export function parseSession(body: unknown): Session {
  const value = record(body, 'the session');
  const token = text(value, 'token');
  if (!token) fail('token is empty');
  return { token, expires_at: text(value, 'expires_at'), user: parseUser(value.user) };
}

export function parseInvite(body: unknown): Invite {
  const value = record(body, 'an invite');
  return {
    id: text(value, 'id'),
    email: text(value, 'email'),
    role: oneOf(value, 'role', ROLES),
    created_at: text(value, 'created_at'),
    revoked_at: optionalText(value, 'revoked_at'),
    last_sign_in_at: optionalText(value, 'last_sign_in_at'),
  };
}

export const parseInvitePage = (body: unknown) => parsePage(body, 'invites', parseInvite);
export const parseConversationPage = (body: unknown) => parsePage(body, 'conversations', parseConversation);
export const parseAdminFeedbackPage = (body: unknown) => parsePage(body, 'feedback', parseAdminFeedback);
export const parseDocumentPage = (body: unknown) => parsePage(body, 'documents', parseDocument);

/**
 * The `data` of a `queued` or `stage` event. Null for a stage this
 * interface does not know: the contract says to ignore those.
 */
export function parseProgress(event: string, data: unknown): Progress | null {
  const value = record(data, 'a progress event');

  if (event === 'queued') {
    const position = whole(value, 'position');
    if (position < 1) fail('position must be at least 1');
    return { kind: 'queued', position };
  }

  if (typeof value.stage !== 'string' || !STAGES.includes(value.stage as Stage)) return null;
  // `attempt` starts at 1; a backend that leaves it out means the first.
  const attempt = value.attempt === undefined ? 1 : whole(value, 'attempt');
  return { kind: 'stage', stage: value.stage as Stage, attempt };
}

// ---------------------------------------------------------------------------
// Admin metrics
// ---------------------------------------------------------------------------

/** A count or a duration: a finite number that is not negative. Anything else is "not reported". */
function amount(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) && value >= 0 ? value : null;
}

/** The numeric entries of an object of counts; the rest are dropped. */
function counts(value: unknown): Record<string, number> {
  const found: Record<string, number> = {};
  if (!isRecord(value)) return found;

  for (const [key, entry] of Object.entries(value)) {
    const count = amount(entry);
    if (count !== null) found[key] = count;
  }
  return found;
}

function ratingTotals(value: unknown): RatingTotals | null {
  if (!isRecord(value)) return null;
  const up = amount(value.up);
  const down = amount(value.down);
  if (up === null || down === null) return null;

  const share = amount(value.down_share);
  return { up, down, down_share: share !== null && share <= 1 ? share : null };
}

/**
 * Read `GET /admin/metrics`. Lenient on purpose: the backend says it may add
 * keys and leaves out what it could not work out, and a page of figures that
 * shows what it has is more use than one that refuses over a missing part.
 * A part that is absent or malformed becomes null or empty, never zero.
 */
export function parseAdminMetrics(value: unknown): AdminMetrics {
  const body = record(value, 'The metrics');

  const answers = isRecord(body.answers) ? body.answers : null;
  const total = amount(answers?.total);

  const cache = isRecord(body.cache) ? body.cache : null;
  const hit = amount(cache?.hit);
  const miss = amount(cache?.miss);

  const queue = isRecord(body.queue) ? body.queue : null;
  const answering = amount(queue?.answering);
  const waiting = amount(queue?.waiting);

  const timings: Record<string, TimingSummary> = {};
  if (isRecord(body.timings)) {
    for (const [stage, entry] of Object.entries(body.timings)) {
      if (!isRecord(entry)) continue;
      const count = amount(entry.count);
      const median = amount(entry.median_ms);
      const p95 = amount(entry.p95_ms);
      const max = amount(entry.max_ms);
      if (count === null || median === null || p95 === null || max === null) continue;
      timings[stage] = { count, median_ms: median, p95_ms: p95, max_ms: max };
    }
  }

  const feedback = ratingTotals(body.feedback);

  return {
    uptime_s: amount(body.uptime_s),
    answers:
      total === null
        ? null
        : { total, declined: amount(answers?.declined) ?? 0, follow_ups: amount(answers?.follow_ups) ?? 0 },
    cache:
      hit === null || miss === null
        ? null
        : {
            hit,
            miss,
            off: amount(cache?.off) ?? 0,
            entries: amount(cache?.entries),
            given_from_entries: amount(cache?.given_from_entries),
          },
    errors: counts(body.errors),
    model_failures: counts(body.model_failures),
    left_the_queue: amount(body.left_the_queue),
    timings,
    queue:
      answering === null || waiting === null
        ? null
        : { answering, waiting, max_concurrent: amount(queue?.max_concurrent), max_waiting: amount(queue?.max_waiting) },
    feedback: feedback && { ...feedback, last_7_days: ratingTotals((body.feedback as Record<string, unknown>).last_7_days) },
  };
}

/** The body of `POST /schedules/draft`. */
export function parsePlanDraft(body: unknown): PlanDraft {
  if (!isRecord(body) || !isRecord(body.draft)) fail('the draft plan is missing');
  const draft = body.draft;
  if (!Array.isArray(draft.tasks) || draft.tasks.length === 0) fail('a draft plan must have tasks');
  const holidays = Array.isArray(draft.holidays) ? draft.holidays.filter((date): date is string => typeof date === 'string') : [];
  // Written by the model: anything that is not text is left out, and the server's own limits are kept to.
  const assumptions = Array.isArray(body.assumptions)
    ? body.assumptions
        .filter((item): item is string => typeof item === 'string' && item.trim() !== '')
        .slice(0, 5)
        .map((item) => item.trim().slice(0, 200))
    : [];
  return {
    draft: { start_date: day(draft, 'start_date'), tasks: draft.tasks.map(parseTaskInput), holidays },
    schedule: parseSchedule(body.schedule),
    assumptions,
    notice: text(body, 'notice'),
    // Absent from a server that does not report it; anything but a whole number of days is no target.
    target_days: wholeNumber(body.target_days, 1) ? body.target_days : null,
  };
}

export function parseDigests(body: unknown): Digest[] {
  if (!isRecord(body) || !Array.isArray(body.digests)) fail('digests must be a list');
  return body.digests.map((digest) => {
    if (!isRecord(digest)) fail('a digest is not an object');
    const kind = text(digest, 'kind');
    if (!(DIGEST_KINDS as readonly string[]).includes(kind)) fail('a digest has an unknown kind');
    return { id: text(digest, 'id'), kind: kind as Digest['kind'], text: text(digest, 'text'), created_at: text(digest, 'created_at') };
  });
}
