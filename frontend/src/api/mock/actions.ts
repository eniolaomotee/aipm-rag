import type { AssistantAnswer, ConnectorAction } from '../types';

/**
 * The mock's stand-in for a connected Jira: a question that asks for things to
 * be created there gets a proposed action, which then waits to be confirmed.
 * Nothing leaves the browser.
 */

const ASKS_TO_CREATE = /\b(create|add|make)\b[\s\S]*\bjira\b/i;
const PROJECT = /\bproject\s+([A-Za-z][A-Za-z0-9_]{1,19})\b/i;

export const MOCK_ACTION_MINUTES = 30;

/** What the mock's Jira does when an action is confirmed. */
export type MockActionOutcome = 'done' | 'failed' | 'partial' | 'outcome_unknown';

const ITEMS = [
  { type: 'Story', summary: 'As a student, I can sign in with my email', description: 'A link is emailed; no password is needed.' },
  { type: 'Story', summary: 'As a student, I can see my sprint backlog', description: '' },
  { type: 'Task', summary: 'Set up the project board', description: 'Columns: To do, In progress, Done.' },
];

export function asksForAction(question: string): boolean {
  return ASKS_TO_CREATE.test(question);
}

export function proposeAction(question: string, id: string, conversationId: string | null): ConnectorAction {
  const project = (PROJECT.exec(question)?.[1] ?? 'DEMO').toUpperCase();
  const created = Date.now();
  const stamp = (ms: number) => new Date(ms).toISOString().replace(/\.\d{3}Z$/, 'Z');

  return {
    id,
    connector: 'jira',
    operation: 'create_issues',
    summary: `Create ${ITEMS.length} issues in Jira project ${project}`,
    details: { project, items: structuredClone(ITEMS) },
    status: 'pending',
    result: null,
    conversation_id: conversationId,
    message_id: null,
    created_at: stamp(created),
    // Real time, not the mock's clock: the page compares it with the browser's.
    expires_at: stamp(created + MOCK_ACTION_MINUTES * 60_000),
  };
}

/** The fixed sentence that goes with a proposal. */
export function proposalAnswer(action: ConnectorAction): AssistantAnswer {
  return {
    basis: 'connectors',
    answer: 'I can do this in Jira. Nothing is changed until you confirm it below.',
    sources: [],
    insufficient_context: false,
    evidence_level: 'none',
    limitation: null,
    retrieved_chunk_ids: [],
    rejected_citations: [],
    connector_reads: [{ connector: 'jira', operation: 'list_projects', summary: 'Listed 2 projects the account can see' }],
    proposed_action: action,
  };
}

/** The action as the service leaves it once confirmed. */
export function runAction(action: ConnectorAction, outcome: MockActionOutcome): ConnectorAction {
  const project = String(action.details.project);
  const count = Array.isArray(action.details.items) ? action.details.items.length : 0;
  const made = (n: number) =>
    Array.from({ length: n }, (_unused, index) => {
      const key = `${project}-${index + 1}`;
      return { key, url: `https://example.atlassian.net/browse/${key}` };
    });

  if (outcome === 'done') {
    return { ...action, status: 'done', result: { summary: `Created ${count} issues in Jira project ${project}`, data: made(count) } };
  }
  if (outcome === 'partial') {
    return {
      ...action,
      status: 'failed',
      result: { code: 'operation_failed', message: 'The service could not complete this.', partial: made(1) },
    };
  }
  if (outcome === 'outcome_unknown') {
    return {
      ...action,
      status: 'failed',
      result: { code: 'outcome_unknown', message: 'The server stopped while this was running, so its outcome is not known.' },
    };
  }
  return { ...action, status: 'failed', result: { code: 'connector_unavailable', message: 'The service could not be reached.' } };
}
