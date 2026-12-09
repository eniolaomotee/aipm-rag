import { AssistantApiError, type AssistantAnswer, type EvidenceLevel, type Source } from './types';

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
