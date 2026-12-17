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

/** The tools the mock can stand in for besides Jira. */
export type MockTool = 'slack' | 'google_calendar' | 'teams';

const ASKS: Array<[MockTool, RegExp]> = [
  ['slack', /\b(post|send|share|tell)\b[\s\S]*\bslack\b/i],
  ['teams', /\b(post|send|share|tell)\b[\s\S]*\bteams\b/i],
  ['google_calendar', /\b(add|create|schedule|put|book)\b[\s\S]*\bcalendar\b/i],
];

/** Which connected service a question asks to change, if any. Jira first, as before. */
export function toolAskedFor(question: string): 'jira' | MockTool | null {
  if (asksForAction(question)) return 'jira';
  return ASKS.find(([, asks]) => asks.test(question))?.[0] ?? null;
}

export const MOCK_MESSAGE = 'Sprint 2 planning is on Monday at 10:00. Please add your stories to the backlog before then.';
export const MOCK_SLACK_CHANNEL = 'C0123ABCD';
export const MOCK_TEAMS_CHANNEL = 'General';

const EVENTS = [
  { title: 'Sprint 2 planning', date: '2026-12-21', start: '10:00', minutes: 60, description: 'Agree the sprint goal and what is taken on.' },
  { title: 'Sprint 2 review', date: '2026-12-31', start: '15:30', minutes: 45, description: '' },
];

/** What each tool's write looks like, in the shapes of docs/api.md. */
const WRITES: Record<MockTool, { operation: string; summary: string; details: Record<string, unknown>; read: { operation: string; summary: string } }> = {
  slack: {
    operation: 'post_message',
    summary: `Post a message of ${MOCK_MESSAGE.length} characters to Slack channel ${MOCK_SLACK_CHANNEL}`,
    details: { channel: MOCK_SLACK_CHANNEL, text: MOCK_MESSAGE },
    read: { operation: 'list_channels', summary: 'Listed 8 Slack channels' },
  },
  teams: {
    operation: 'post_message',
    summary: `Post a message of ${MOCK_MESSAGE.length} characters to the Teams channel “${MOCK_TEAMS_CHANNEL}”`,
    details: { team: 'mock-team-1', channel: '19:mockchannel@thread.tacv2', channel_name: MOCK_TEAMS_CHANNEL, text: MOCK_MESSAGE },
    read: { operation: 'list_channels', summary: 'Listed 12 Teams channels' },
  },
  google_calendar: {
    operation: 'create_events',
    summary: `Create ${EVENTS.length} events in Google Calendar, from ${EVENTS[0].date} to ${EVENTS[EVENTS.length - 1].date}`,
    details: { events: EVENTS },
    read: { operation: 'list_events', summary: 'Listed 6 events in the next 7 days' },
  },
};

const TOOL_TITLES: Record<MockTool, string> = { slack: 'Slack', teams: 'Teams', google_calendar: 'Google Calendar' };

export function proposeAction(
  question: string,
  id: string,
  conversationId: string | null,
  tool: 'jira' | MockTool = 'jira',
): ConnectorAction {
  const project = (PROJECT.exec(question)?.[1] ?? 'DEMO').toUpperCase();
  const created = Date.now();
  const stamp = (ms: number) => new Date(ms).toISOString().replace(/\.\d{3}Z$/, 'Z');
  const write =
    tool === 'jira'
      ? { operation: 'create_issues', summary: `Create ${ITEMS.length} issues in Jira project ${project}`, details: { project, items: ITEMS } }
      : WRITES[tool];

  return {
    id,
    connector: tool,
    operation: write.operation,
    summary: write.summary,
    details: structuredClone(write.details),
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
  const tool = action.connector in WRITES ? (action.connector as MockTool) : null;
  return {
    basis: 'connectors',
    answer: `I can do this in ${tool ? TOOL_TITLES[tool] : 'Jira'}. Nothing is changed until you confirm it below.`,
    sources: [],
    insufficient_context: false,
    evidence_level: 'none',
    limitation: null,
    retrieved_chunk_ids: [],
    rejected_citations: [],
    connector_reads: [
      tool
        ? { connector: tool, ...WRITES[tool].read }
        : { connector: 'jira', operation: 'list_projects', summary: 'Listed 2 projects the account can see' },
    ],
    proposed_action: action,
  };
}

/** The action as the service leaves it once confirmed. */
export function runAction(action: ConnectorAction, outcome: MockActionOutcome): ConnectorAction {
  if (action.connector in WRITES) return runToolAction(action, action.connector as MockTool, outcome);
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

/** A confirmed write to Slack, Teams or Google Calendar, with the result each gives (docs/api.md). */
function runToolAction(action: ConnectorAction, tool: MockTool, outcome: MockActionOutcome): ConnectorAction {
  const events = EVENTS.map((event, index) => ({
    key: `${event.date} ${event.start}`,
    url: `https://www.google.com/calendar/event?eid=mock${index + 1}`,
  }));

  if (outcome === 'outcome_unknown') {
    return {
      ...action,
      status: 'failed',
      result: { code: 'outcome_unknown', message: 'The server stopped while this was running, so its outcome is not known.' },
    };
  }
  // Only a list of events can stop part way; a single message is posted or it is not.
  if (outcome === 'partial' && tool === 'google_calendar') {
    return {
      ...action,
      status: 'failed',
      result: { code: 'operation_failed', message: 'The service could not complete this.', partial: events.slice(0, 1) },
    };
  }
  if (outcome === 'partial') {
    return { ...action, status: 'failed', result: { code: 'operation_failed', message: 'The service could not complete this.' } };
  }
  if (outcome !== 'done') {
    return { ...action, status: 'failed', result: { code: 'connector_unavailable', message: 'The service could not be reached.' } };
  }

  const result =
    tool === 'slack'
      ? { summary: `Posted a message to Slack channel ${MOCK_SLACK_CHANNEL}`, data: { key: MOCK_SLACK_CHANNEL, ts: '1766138400.000100' } }
      : tool === 'teams'
        ? {
            summary: `Posted a message to the Teams channel “${MOCK_TEAMS_CHANNEL}”`,
            data: { key: MOCK_TEAMS_CHANNEL, url: 'https://teams.microsoft.com/l/message/mock' },
          }
        : { summary: `Created ${events.length} events in Google Calendar`, data: events };
  return { ...action, status: 'done', result };
}
