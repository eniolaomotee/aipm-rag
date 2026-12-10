import {
  AssistantApiError,
  type AdminFeedback,
  type AssistantAnswer,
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
  type Role,
  type Session,
  type Source,
  type Stage,
  type User,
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

  // The backend guarantees both; a response that breaks either would be
  // shown wrongly, so it is refused.
  if (answer.insufficient_context !== (answer.evidence_level === 'none')) {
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
const STAGES: readonly Stage[] = ['searching', 'reading', 'writing', 'checking_citations'];

export function parseUser(body: unknown): User {
  const value = record(body, 'the user');
  return {
    id: text(value, 'id'),
    email: text(value, 'email'),
    name: optionalText(value, 'name'),
    role: oneOf(value, 'role', ROLES),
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
  return { ...parseConversation(value), messages: value.messages.map(parseMessage) };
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
