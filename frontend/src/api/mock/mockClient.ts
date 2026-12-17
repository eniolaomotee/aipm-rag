import {
  AssistantApiError,
  DIGEST_KINDS,
  LEAVE_WORKFLOW,
  MAX_FEEDBACK_REASON_CHARS,
  MAX_PASSWORD_CHARS,
  MIN_PASSWORD_CHARS,
  passwordLength,
  MAX_QUESTION_CHARS,
  MAX_TITLE_CHARS,
  looksLikeEmail,
  type AdminFeedback,
  type AdminMetrics,
  type ApiErrorCode,
  type AssistantAnswer,
  type Conversation,
  type Feedback,
  type Invite,
  type Message,
  type Page,
  type PageOptions,
  type Progress,
  type Role,
  type SavedSchedule,
  type SavedScheduleInput,
  type Session,
  type Connector,
  type ConnectorSite,
  type ConnectorAction,
  type Stage,
  type User,
  type WorkspaceClient,
  type TimingSummary,
} from '../types';

import { declinedAnswer, followUpAnswer, generalAnswer, libraryDocuments, partialAnswer, sufficientAnswer } from './fixtures';
import { computeSchedule, InvalidSchedule } from './schedule';
import { MOCK_DIGESTS } from './digests';
import { proposalAnswer, proposeAction, runAction, toolAskedFor, type MockActionOutcome, type MockTool } from './actions';
import {
  hasWorkflow,
  isOwnQuestion,
  MOCK_WORKFLOWS,
  replyToWorkflow,
  startWorkflow,
  stateOf,
  type WorkflowRun,
} from './scrum';

/**
 * A stand-in for the backend, for building and demonstrating the interface
 * without one. It is the default adapter (see index.ts), and the interface
 * labels itself clearly while it is in use.
 *
 * Delete this folder once the real backend is the only target; nothing
 * outside `src/api` imports from it except the scenario picker in the notice.
 */

export const MOCK_SCENARIOS = {
  sufficient: 'Full answer',
  partial: 'Partial answer',
  declined: 'Not enough evidence',
  general: 'General guidance (not from the documents)',
  slow: 'Slow model (8 s)',
  queued: 'Waits in the queue first',
  second_attempt: 'Model asked twice',
  busy: 'Error: queue full',
  rate_limited: 'Error: too many questions',
  question_in_progress: 'Error: earlier question still running',
  storage_unavailable: 'Error: conversations cannot be saved',
  signed_out: 'Error: sign-in has ended',
  retrieval_failed: 'Error: search failed',
  model_unavailable: 'Error: model unavailable',
  generation_failed: 'Error: unusable model output',
  configuration_error: 'Error: misconfigured',
  offline: 'Backend unreachable',
  model_cannot_load: 'Not ready: model cannot load',
  warming: 'Slow readiness check (model loading, 8 s)',
} as const;

export type MockScenario = keyof typeof MOCK_SCENARIOS;

const ANSWERS: Partial<Record<MockScenario, AssistantAnswer>> = {
  sufficient: sufficientAnswer,
  partial: partialAnswer,
  declined: declinedAnswer,
  general: generalAnswer,
  slow: sufficientAnswer,
  queued: sufficientAnswer,
  second_attempt: sufficientAnswer,
};

const ERRORS: Partial<Record<MockScenario, [ApiErrorCode, string]>> = {
  busy: ['busy', 'The assistant is answering other questions. Try again shortly.'],
  retrieval_failed: ['retrieval_failed', 'The documents could not be searched. This says nothing about their content.'],
  model_unavailable: [
    'model_unavailable',
    'The language model cannot be reached. This says nothing about the documents.',
  ],
  generation_failed: ['generation_failed', 'The model did not produce a valid, citable answer.'],
  rate_limited: ['rate_limited', 'You have asked too many questions. Try again later.'],
  question_in_progress: ['question_in_progress', 'Another of your questions is still being answered.'],
  storage_unavailable: ['storage_unavailable', 'The conversation could not be saved.'],
  signed_out: ['unauthenticated', 'Sign in to use the assistant.'],
  configuration_error: ['configuration_error', 'The assistant is not configured correctly.'],
  offline: ['network_error', 'The backend could not be reached.'],
  // As the backend does: not ready, and a question then fails the same way.
  model_cannot_load: [
    'model_unavailable',
    'The language model cannot be reached. This says nothing about the documents.',
  ],
};

export interface MockClient extends WorkspaceClient {
  readonly kind: 'mock';
  getScenario(): MockScenario;
  setScenario(scenario: MockScenario): void;
  /** Who `me()` says is signed in. A student by default. */
  setRole(role: Role): void;
  /**
   * The link "emailed" to the last invited address that asked for one, or
   * null. There is no mailbox in the mock, so the page offers it directly.
   */
  lastSignInLink(): string | null;
}

/** Invited from the start, so the mock can be signed in to without an admin. */
export const MOCK_STUDENT_EMAIL = 'student@example.edu';
/** The one API token the mock's Jira refuses. Any other is accepted. */
export const MOCK_REJECTED_TOKEN = 'rejected';
/** The code the mock's stand-in for Atlassian sends back. Any other is refused. */
export const MOCK_OAUTH_CODE = 'mock-code';

export const MOCK_ADMIN_EMAIL = 'admin@example.edu';

/** Where the emailed link points; the token travels in the fragment. */
export const SIGN_IN_PATH = '/sign-in/verify';

/** How long each mock error says to wait, for the codes that say so. */
const RETRY_AFTER_S: Partial<Record<ApiErrorCode, number>> = {
  busy: 10,
  rate_limited: 1200,
};

const STAGES: Stage[] = ['searching', 'reading', 'writing', 'checking_citations'];

/** What the backend reports before the answer, in each scenario. */
function progressFor(scenario: MockScenario): Progress[] {
  const attempt = (number: number, stages: Stage[]): Progress[] =>
    stages.map((stage) => ({ kind: 'stage', stage, attempt: number }));

  const steps: Progress[] = [];
  if (scenario === 'queued') steps.push({ kind: 'queued', position: 2 }, { kind: 'queued', position: 1 });
  steps.push(...attempt(1, STAGES));
  // The model's first output could not be used: everything after the search repeats.
  if (scenario === 'second_attempt') steps.push(...attempt(2, STAGES.slice(1)));
  return steps;
}

interface StoredConversation extends Conversation {
  messages: Message[];
  /** The workflow in progress, with the replies given so far. */
  run?: WorkflowRun | null;
}

/** An answer as an admin sees it: without the identifiers of where it is stored. */
function withoutIdentifiers(answer: AssistantAnswer): AssistantAnswer {
  const { conversation_id: _conversation, message_id: _message, ...rest } = answer;
  return rest;
}

/** First 80 characters of the first question, as the backend titles a conversation. */
const TITLE_FROM_QUESTION_CHARS = 80;

function wait(ms: number, signal?: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) {
      reject(new DOMException('Aborted', 'AbortError'));
      return;
    }
    const timer = setTimeout(resolve, ms);
    signal?.addEventListener('abort', () => {
      clearTimeout(timer);
      reject(new DOMException('Aborted', 'AbortError'));
    });
  });
}

/** The mock's clock starts here, so that what it stores has stable times. */
const MOCK_STARTED = Date.parse('2026-12-09T21:00:00Z');

export function createMockClient(
  options: {
    delayMs?: number;
    scenario?: MockScenario;
    role?: Role;
    signedIn?: boolean;
    /** Passwords already set, by address. Nobody has one otherwise. */
    passwords?: Record<string, string>;
    /** False for a server with guided workflows switched off: none are listed and none can be started. */
    workflows?: boolean;
    /** False for a server that does not draft plans: the route is not there. */
    draftPlans?: boolean;
    /** False for a server from before saved schedules: the routes are not there. */
    savedSchedules?: boolean;
    /** False for a server with no connectors switched on: none are listed. */
    connectors?: boolean;
    /** True for a user who has already connected Jira. Nobody has otherwise. */
    connected?: boolean;
    /** How Jira is connected. By Atlassian's sign-in unless told otherwise, as on the server. */
    jiraAuth?: 'oauth' | 'credentials';
    /** False for a server with digests switched off; "empty" for one where no job has run yet. On unless told. */
    digests?: boolean | 'empty';
    /** How many Jira sites the approved account reaches. One unless told otherwise. */
    jiraSites?: number;
    /** The other tools the server has switched on, connected by sign-in with no site step. None unless told. */
    tools?: MockTool[];
    /** True for a user who has already connected every one of `tools`. */
    toolsConnected?: boolean;
    /** What the connected service does when an action is confirmed. Done unless told otherwise. */
    actionOutcome?: MockActionOutcome;
    /**
     * Where to keep who is signed in and the links not yet used. A browser
     * loads the page afresh when a link is opened, and the mock would
     * otherwise have forgotten the link it had just made.
     */
    store?: Pick<Storage, 'getItem' | 'setItem'>;
  } = {},
): MockClient {
  const delayMs = options.delayMs ?? 900;
  let scenario: MockScenario = options.scenario ?? 'sufficient';
  let role: Role = options.role ?? 'student';
  // Signed in unless told otherwise, so that tests and uses of the mock
  // that are not about sign-in need not go through it.
  let signedInAs: string | null =
    options.signedIn === false ? null : role === 'admin' ? MOCK_ADMIN_EMAIL : MOCK_STUDENT_EMAIL;

  const invites: Invite[] = [];
  /** Link tokens that have been issued and not yet used, and whom each is for. */
  const links = new Map<string, string>();
  let lastLink: string | null = null;
  /** The password of each address that has one. Mock data: kept as typed. */
  const workflowsOn = options.workflows ?? true;
  const passwords = new Map<string, string>(Object.entries(options.passwords ?? {}));
  /** The password chosen at sign-up, waiting for its confirmation link to be opened. */
  const pending = new Map<string, string>();
  /** Whether the session in hand began from an emailed link. */
  let viaLink = false;

  // Everything "stored" lives here and is lost on reload.
  const conversations = new Map<string, StoredConversation>();
  let nextId = 1;
  let clock = MOCK_STARTED;

  const newId = (prefix: string) => `mock-${prefix}-${String(nextId++).padStart(4, '0')}`;
  /** A new time for each stored thing, so that "most recent first" has an order. */
  const now = () => new Date((clock += 1000)).toISOString().replace('.000Z', 'Z');

  function fail(code: ApiErrorCode, message: string, status?: number): never {
    throw new AssistantApiError(code, message, status, undefined, RETRY_AFTER_S[code]);
  }

  function invite(email: string, inviteRole: Role): Invite {
    const created: Invite = {
      id: newId('invite'),
      email,
      role: inviteRole,
      created_at: now(),
      revoked_at: null,
      last_sign_in_at: null,
    };
    invites.push(created);
    return created;
  }

  invite(MOCK_STUDENT_EMAIL, 'student');
  invite(MOCK_ADMIN_EMAIL, 'admin');

  const standing = (email: string) => invites.find((entry) => entry.email === email && entry.revoked_at === null);

  function checkPassword(password: string): void {
    if (passwordLength(password) < MIN_PASSWORD_CHARS || passwordLength(password) > MAX_PASSWORD_CHARS) {
      fail('weak_password', `A password has ${MIN_PASSWORD_CHARS} to ${MAX_PASSWORD_CHARS} characters.`, 422);
    }
  }

  function sessionFor(holder: Invite, byLink: boolean): Session {
    holder.last_sign_in_at = now();
    signedInAs = holder.email;
    role = holder.role;
    viaLink = byLink;
    remember();

    return {
      token: newId('session'),
      // A week from the real time, not from the mock's fixed clock: the page
      // drops a session whose time has passed, so a fixed date would one day
      // sign every mock user straight out again.
      expires_at: new Date(Math.floor(Date.now() / 1000) * 1000 + 7 * 24 * 3600 * 1000).toISOString().replace('.000Z', 'Z'),
      user: {
        id: `mock-user-${holder.id}`,
        email: holder.email,
        name: null,
        role: holder.role,
        has_password: passwords.has(holder.email),
      },
    };
  }

  function requireAdmin(): void {
    if (role !== 'admin') fail('forbidden', 'This account may not do that.', 403);
  }

  /** Scenarios that break every stored route, as the real failures would. */
  function checkAccess(): void {
    if (scenario === 'signed_out' || signedInAs === null) fail('unauthenticated', 'Sign in to use the assistant.', 401);
    if (scenario === 'storage_unavailable') fail('storage_unavailable', 'The conversation could not be saved.', 503);
    if (scenario === 'offline') fail('network_error', 'The backend could not be reached.');
  }

  function owned(id: string): StoredConversation {
    const conversation = conversations.get(id);
    if (!conversation) fail('not_found', 'No such conversation.', 404);
    return conversation;
  }

  const connectorsOn = options.connectors !== false;
  const savingOn = options.savedSchedules !== false;
  const saved = new Map<string, SavedSchedule>();
  let savedClock = Date.parse('2026-12-01T09:00:00Z');
  const savedNow = () => new Date((savedClock += 60_000)).toISOString().replace(/\.\d{3}Z$/, 'Z');

  /** A save is taken only if the scheduler would take the same input. */
  function checkedSave(input: SavedScheduleInput): SavedScheduleInput {
    const name = typeof input.name === 'string' ? input.name.trim() : '';
    if (!name || name.length > 120) fail('invalid_schedule', 'name: must not be blank and at most 120 characters', 422);
    if (input.holidays.length > 100) fail('invalid_schedule', 'Give at most 100 holidays.', 422);
    try {
      computeSchedule(input.start_date, structuredClone(input.tasks), input.holidays);
    } catch (error) {
      if (error instanceof InvalidSchedule) fail('invalid_schedule', error.message, 422);
      throw error;
    }
    return {
      name,
      start_date: input.start_date,
      tasks: structuredClone(input.tasks),
      holidays: [...new Set(input.holidays)].sort(),
    };
  }
  function ownSaved(id: string): SavedSchedule {
    const found = saved.get(id);
    if (!savingOn || !found) fail('saved_schedule_not_found', 'No such saved schedule.', 404);
    return found;
  }
  const jira: Connector = {
    name: 'jira',
    title: 'Jira',
    connected: connectorsOn && options.connected === true,
    account: connectorsOn && options.connected === true ? 'Ada Student' : null,
    connected_at: connectorsOn && options.connected === true ? '2026-12-13T09:12:00Z' : null,
    fields:
      options.jiraAuth === 'credentials'
        ? [
            { name: 'site', label: 'Jira site', secret: false },
            { name: 'email', label: 'Email', secret: false },
            { name: 'token', label: 'API token', secret: true },
          ]
        : [],
    auth: options.jiraAuth === 'credentials' ? 'credentials' : 'oauth',
    site: null,
  };
  const jiraSites: ConnectorSite[] = Array.from({ length: Math.max(0, options.jiraSites ?? 1) }, (_, at) => ({
    id: `mock-site-${at + 1}`,
    name: at === 0 ? 'Team site' : `Team site ${at + 1}`,
    url: at === 0 ? 'https://team.atlassian.net' : `https://team-${at + 1}.atlassian.net`,
  }));
  if (jira.auth === 'oauth' && jira.connected) jira.site = jiraSites[0] ?? null;
  const TOOLS: Record<MockTool, { title: string; account: string }> = {
    slack: { title: 'Slack', account: 'Ada Student in PM Course' },
    google_calendar: { title: 'Google Calendar', account: 'ada@example.edu' },
    teams: { title: 'Microsoft Teams', account: 'Ada Student' },
  };
  const toolsOn = connectorsOn && options.toolsConnected === true;
  const tools: Connector[] = (options.tools ?? []).map((name) => ({
    name,
    title: TOOLS[name].title,
    connected: toolsOn,
    account: toolsOn ? TOOLS[name].account : null,
    connected_at: toolsOn ? '2026-12-13T09:12:00Z' : null,
    fields: [],
    auth: 'oauth',
    site: null,
  }));
  /** The connector of that name, as the server keeps it. */
  function connector(name: string): Connector {
    const found = connectorsOn ? [jira, ...tools].find((one) => one.name === name) : undefined;
    if (!found) fail('not_found', 'No such connector.', 404);
    return found;
  }
  /** Approvals started and not yet handed back: state to the connector and the path to return to. */
  const oauthStates = new Map<string, { name: string; returnTo: string | null }>();
  let oauthSeq = 0;
  /** The user approved, and has several sites to choose from. */
  let jiraApproved = jira.connected;
  let connectTries = 0;

  const actions = new Map<string, ConnectorAction>();

  /** The action as it stands, expired if its time has passed. */
  function action(id: string): ConnectorAction {
    const found = actions.get(id);
    if (!found) fail('not_found', 'No such action.', 404);
    if (found.status === 'pending' && Date.parse(found.expires_at) <= Date.now()) {
      const expired: ConnectorAction = { ...found, status: 'expired' };
      actions.set(id, expired);
      return expired;
    }
    return found;
  }

  function findAnswer(messageId: string): Message {
    for (const conversation of conversations.values()) {
      const message = conversation.messages.find((candidate) => candidate.id === messageId);
      if (message?.role === 'assistant') return message;
    }
    fail('not_found', 'No such message.', 404);
  }

  function summary(conversation: StoredConversation): Conversation {
    const { messages, run: _run, ...fields } = conversation;
    return { ...fields, message_count: messages.length };
  }

  /** One page of `all`. The cursor is the index of the next item, as text. */
  function page<T>(all: T[], pageOptions: PageOptions): Page<T> {
    const limit = pageOptions.limit ?? 20;
    const start = pageOptions.cursor === undefined ? 0 : Number(pageOptions.cursor);

    if (!Number.isInteger(limit) || limit < 1 || limit > 100) fail('invalid_request', 'limit is out of range.', 422);
    if (!Number.isInteger(start) || start < 0 || start > all.length) {
      fail('invalid_request', 'The cursor was not issued by this server.', 422);
    }

    const end = start + limit;
    return {
      items: structuredClone(all.slice(start, end)),
      nextCursor: end < all.length ? String(end) : null,
    };
  }

  const STORE_KEY = 'aipm.mock';

  function remember() {
    try {
      options.store?.setItem(
        STORE_KEY,
        JSON.stringify({ links: [...links], who: signedInAs, passwords: [...passwords], pending: [...pending], viaLink }),
      );
    } catch {
      // Storage that is full or switched off: the mock then forgets on reload.
    }
  }

  try {
    const kept = JSON.parse(options.store?.getItem(STORE_KEY) ?? 'null') as {
      links?: unknown;
      who?: unknown;
      passwords?: unknown;
      pending?: unknown;
      viaLink?: unknown;
    } | null;
    if (Array.isArray(kept?.links)) {
      for (const entry of kept.links) {
        if (Array.isArray(entry) && typeof entry[0] === 'string' && typeof entry[1] === 'string')
          links.set(entry[0], entry[1]);
      }
      // Tokens must not repeat those made before the reload.
      nextId += 1000 * (1 + links.size);
    }
    for (const [name, into] of [
      ['passwords', passwords],
      ['pending', pending],
    ] as const) {
      const entries = kept?.[name];
      if (!Array.isArray(entries)) continue;
      for (const entry of entries) {
        if (Array.isArray(entry) && typeof entry[0] === 'string' && typeof entry[1] === 'string') into.set(entry[0], entry[1]);
      }
    }
    // An address invited after the reload's start-up list was made: sign-up made it.
    for (const address of new Set([...links.values(), ...passwords.keys(), typeof kept?.who === 'string' ? kept.who : ''])) {
      if (address && !invites.some((entry) => entry.email === address)) invite(address, 'student');
    }
    viaLink = kept?.viaLink === true;
    const holder = options.signedIn !== false && typeof kept?.who === 'string' ? standing(kept.who) : undefined;
    if (holder) {
      signedInAs = holder.email;
      role = holder.role;
    }
  } catch {
    // Something unreadable was kept: start as if nothing had been.
  }

  return {
    kind: 'mock',
    getScenario: () => scenario,
    setScenario: (next) => {
      scenario = next;
    },
    setRole: (next) => {
      role = next;
    },
    lastSignInLink: () => lastLink,

    async requestSignInLink(email, signal) {
      await wait(delayMs / 3, signal);
      if (scenario === 'offline') fail('network_error', 'The backend could not be reached.');
      if (scenario === 'rate_limited') fail('rate_limited', 'Too many links were asked for. Try again later.', 429);

      // The reply is the same either way; only an invited address gets a link.
      const address = email.trim().toLowerCase();
      lastLink = null;
      if (!standing(address)) return;

      const token = newId('link');
      links.set(token, address);
      lastLink = `${SIGN_IN_PATH}#token=${token}`;
      remember();
    },

    async startSession(linkToken, signal): Promise<Session> {
      await wait(delayMs / 3, signal);
      if (scenario === 'offline') fail('network_error', 'The backend could not be reached.');

      const address = links.get(linkToken);
      const holder = address === undefined ? undefined : standing(address);
      // Used, unknown, or its invite was withdrawn meanwhile: all the same to the caller.
      if (!holder) fail('invalid_link', 'This sign-in link cannot be used.', 401);

      // A sign-up's link confirms the address, and only then does its password count.
      // An account that has a password keeps it.
      const chosen = pending.get(linkToken);
      if (chosen !== undefined && !passwords.has(holder.email)) passwords.set(holder.email, chosen);
      pending.delete(linkToken);
      links.delete(linkToken);
      lastLink = null;
      return sessionFor(holder, true);
    },

    async register(email, password, signal) {
      await wait(delayMs / 3, signal);
      if (scenario === 'offline') fail('network_error', 'The backend could not be reached.');
      if (scenario === 'rate_limited') fail('rate_limited', 'Too many accounts were asked for. Try again later.', 429);

      const address = email.trim().toLowerCase();
      if (!looksLikeEmail(address)) fail('invalid_request', 'That is not an email address.', 422);
      checkPassword(password);

      // The reply is the same in every case. A blocked address gets nothing.
      lastLink = null;
      const known = invites.some((entry) => entry.email === address);
      if (known && !standing(address)) return;
      if (!known) invite(address, 'student');

      const token = newId('link');
      links.set(token, address);
      // An account that exists (it has a password, or has signed in before) gets an
      // ordinary link: only a new account's password waits on this one.
      const account = standing(address)!;
      if (!passwords.has(address) && account.last_sign_in_at === null) pending.set(token, password);
      lastLink = `${SIGN_IN_PATH}#token=${token}`;
      remember();
    },

    async startPasswordSession(email, password, signal): Promise<Session> {
      await wait(delayMs / 3, signal);
      if (scenario === 'offline') fail('network_error', 'The backend could not be reached.');
      if (scenario === 'rate_limited') fail('rate_limited', 'Too many attempts. Try again later.', 429);

      const holder = standing(email.trim().toLowerCase());
      // Unknown, blocked, no password yet or the wrong one: all the same to the caller.
      if (!holder || passwords.get(holder.email) !== password) {
        fail('invalid_credentials', 'That address and password do not match.', 401);
      }
      return sessionFor(holder, false);
    },

    async setPassword(password, currentPassword, signal) {
      await wait(delayMs / 3, signal);
      checkAccess();
      checkPassword(password);

      const address = signedInAs!;
      if (passwords.has(address) && !viaLink && passwords.get(address) !== currentPassword) {
        fail('invalid_credentials', 'The current password is not right.', 401);
      }
      passwords.set(address, password);
      remember();
    },

    async endSession(signal) {
      await wait(delayMs / 3, signal);
      signedInAs = null;
      remember();
    },

    async listInvites(pageOptions = {}) {
      await wait(delayMs / 3, pageOptions.signal);
      checkAccess();
      requireAdmin();

      return page(
        [...invites].sort((a, b) => b.created_at.localeCompare(a.created_at)),
        pageOptions,
      );
    },

    async createInvite(email, signal) {
      await wait(delayMs / 3, signal);
      checkAccess();
      requireAdmin();

      const address = email.trim().toLowerCase();
      if (!looksLikeEmail(address)) fail('invalid_request', 'That is not an email address.', 422);
      if (standing(address)) fail('invite_exists', 'That address is already invited.', 409);
      return structuredClone(invite(address, 'student'));
    },

    async revokeInvite(id, signal) {
      await wait(delayMs / 3, signal);
      checkAccess();
      requireAdmin();

      const found = invites.find((entry) => entry.id === id);
      if (!found) fail('not_found', 'No such invite.', 404);
      found.revoked_at ??= now();
      // Its holder's sessions end with it.
      if (signedInAs === found.email) signedInAs = null;
    },

    async ask(question, askOptions = {}) {
      const chosen = scenario;

      if (signedInAs === null) {
        await wait(delayMs, askOptions.signal);
        fail('unauthenticated', 'Sign in to use the assistant.', 401);
      }

      // Refused before any work, as the backend refuses them: no progress is reported.
      if (!question.trim()) {
        await wait(delayMs, askOptions.signal);
        throw new AssistantApiError('invalid_input', 'Question cannot be empty.', 422);
      }
      if (question.length > MAX_QUESTION_CHARS) {
        await wait(delayMs, askOptions.signal);
        throw new AssistantApiError('invalid_input', 'The question is too long.', 422);
      }

      const conversation = askOptions.conversationId === undefined ? null : owned(askOptions.conversationId);

      if (askOptions.workflow !== undefined && askOptions.workflow !== LEAVE_WORKFLOW) {
        await wait(delayMs, askOptions.signal);
        if (!workflowsOn || !hasWorkflow(askOptions.workflow)) {
          throw new AssistantApiError('workflow_not_found', 'No such workflow.', 404);
        }
        if (!conversation) {
          throw new AssistantApiError('invalid_request', 'A workflow is started in a conversation.', 422);
        }
      }

      const error = ERRORS[chosen];
      if (error) {
        await wait(delayMs, askOptions.signal);
        fail(error[0], error[1]);
      }

      // The wait is spread over what the backend would report meanwhile.
      const steps = progressFor(chosen);
      const total = chosen === 'slow' ? 8000 : delayMs;
      for (const step of steps) {
        askOptions.onProgress?.(step);
        await wait(total / steps.length, askOptions.signal);
      }

      const isFollowUp = conversation !== null && conversation.messages.length > 0;
      const ordinary = (): AssistantAnswer =>
        structuredClone(isFollowUp && chosen === 'sufficient' ? followUpAnswer : (ANSWERS[chosen] ?? sufficientAnswer));

      let answer: AssistantAnswer;
      const asked = askOptions.workflow;
      if (asked !== undefined && asked !== LEAVE_WORKFLOW) {
        // Start: the answer is the first question. A workflow already in progress is dropped.
        const started = startWorkflow(asked);
        conversation!.run = started.run;
        answer = started.answer;
      } else if (asked === LEAVE_WORKFLOW || !conversation?.run) {
        if (conversation) conversation.run = null;
        const tool = toolAskedFor(question);
        if (tool && connectorsOn && [jira, ...tools].some((one) => one.name === tool && one.connected)) {
          const action = proposeAction(question, newId('action'), conversation?.id ?? null, tool);
          actions.set(action.id, action);
          answer = proposalAnswer(structuredClone(action));
        } else {
          answer = ordinary();
        }
      } else if (isOwnQuestion(question)) {
        // A question of the user's own: answered the ordinary way, and the workflow stays where it was.
        answer = { ...ordinary(), workflow: stateOf(conversation.run)! };
      } else {
        const replied = replyToWorkflow(conversation.run, question);
        answer = replied.answer;
        conversation.run = answer.workflow!.done ? null : replied.run;
      }

      answer.conversation_id = conversation?.id ?? null;
      answer.message_id = null;
      // A follow-up is searched for as a question that stands on its own.
      answer.retrieval_query = isFollowUp ? `${question} (about: ${conversation.messages[0].content})` : question;

      if (conversation) {
        const at = now();
        answer.message_id = newId('message');
        if (answer.proposed_action) {
          answer.proposed_action.message_id = answer.message_id;
          actions.set(answer.proposed_action.id, structuredClone(answer.proposed_action));
        }

        conversation.messages.push(
          {
            id: newId('message'),
            role: 'user',
            content: question,
            created_at: at,
            answer: null,
            feedback: null,
          },
          {
            id: answer.message_id,
            role: 'assistant',
            content: answer.answer,
            created_at: at,
            answer: structuredClone(answer),
            feedback: null,
          },
        );
        conversation.updated_at = at;
        conversation.title ??= question.slice(0, TITLE_FROM_QUESTION_CHARS);
      }

      return answer;
    },

    async health(signal, onAlive) {
      const chosen = scenario;

      // Nothing answers at all: known at once, as with the real liveness check.
      if (chosen === 'offline') return { status: 'unavailable', problem: 'unreachable' };
      onAlive?.();

      // The real readiness check waits while the backend loads the model.
      if (chosen === 'warming') await wait(8000, signal);

      if (chosen === 'model_cannot_load') return { status: 'unavailable', problem: 'model_cannot_load' };
      if (chosen === 'storage_unavailable') return { status: 'unavailable', problem: 'storage' };
      return { status: 'ok' };
    },

    async me(signal): Promise<User> {
      await wait(delayMs / 3, signal);
      checkAccess();
      return {
        id: 'mock-user-0001',
        email: signedInAs!,
        name: role === 'admin' ? 'An Admin (mock)' : 'A. Student (mock)',
        role,
        has_password: passwords.has(signedInAs!),
      };
    },

    async listConversations(pageOptions = {}) {
      await wait(delayMs / 3, pageOptions.signal);
      checkAccess();

      const all = [...conversations.values()].sort((a, b) => b.updated_at.localeCompare(a.updated_at)).map(summary);
      return page(all, pageOptions);
    },

    async createConversation(title, signal) {
      await wait(delayMs / 3, signal);
      checkAccess();

      if (title !== undefined && (!title.trim() || title.length > MAX_TITLE_CHARS)) {
        fail('invalid_request', 'The title is blank or too long.', 422);
      }

      const at = now();
      const conversation: StoredConversation = {
        id: newId('conversation'),
        title: title ?? null,
        created_at: at,
        updated_at: at,
        message_count: 0,
        messages: [],
      };
      conversations.set(conversation.id, conversation);
      return summary(conversation);
    },

    async getConversation(id, signal) {
      await wait(delayMs / 3, signal);
      checkAccess();

      const conversation = owned(id);
      return structuredClone({
        ...summary(conversation),
        messages: conversation.messages,
        workflow: conversation.run ? stateOf(conversation.run) : null,
      });
    },

    async listWorkflows(signal) {
      await wait(delayMs / 3, signal);
      checkAccess();
      return workflowsOn ? structuredClone(MOCK_WORKFLOWS) : [];
    },

    async leaveWorkflow(id, signal) {
      await wait(delayMs / 3, signal);
      checkAccess();
      owned(id).run = null;
    },

    async computeSchedule(startDate, tasks, signal, holidays = []) {
      await wait(delayMs / 3, signal);
      checkAccess();
      if (!/^\d{4}-\d{2}-\d{2}$/.test(startDate)) fail('invalid_schedule', 'start_date: must be a date, YYYY-MM-DD', 422);
      tasks.forEach((task, at) => {
        if (!/^[A-Za-z0-9_-]{1,12}$/.test(task.id)) fail('invalid_schedule', `tasks.${at}.id: must be 1 to 12 letters, digits, - or _`, 422);
        if (!task.name.trim() || task.name.length > 120) fail('invalid_schedule', `tasks.${at}.name: must be 1 to 120 characters`, 422);
        if (!Number.isInteger(task.duration_days) || task.duration_days < 1 || task.duration_days > 365) {
          fail('invalid_schedule', `tasks.${at}.duration_days: must be between 1 and 365`, 422);
        }
      });
      if (holidays.length > 100) fail('invalid_schedule', 'Give at most 100 holidays.', 422);
      const badDate = holidays.findIndex((date) => !/^\d{4}-\d{2}-\d{2}$/.test(date));
      if (badDate >= 0) fail('invalid_schedule', `holidays.${badDate}: must be a date as YYYY-MM-DD`, 422);
      try {
        return computeSchedule(startDate, structuredClone(tasks), holidays);
      } catch (error) {
        if (error instanceof InvalidSchedule) fail('invalid_schedule', error.message, 422);
        throw error;
      }
    },

    async canDraftPlan(signal) {
      await wait(delayMs / 3, signal);
      checkAccess();
      return options.draftPlans !== false && options.workflows !== false;
    },
    async draftPlan(description, startDate, signal) {
      await wait(delayMs, signal);
      checkAccess();
      if (options.draftPlans === false || options.workflows === false) fail('not_found', 'Not found.', 404);
      const about = description.trim();
      if (about.length < 10 || about.length > 2000) {
        fail('invalid_schedule', 'description: must be between 10 and 2000 characters', 422);
      }
      if (startDate !== undefined && !/^\d{4}-\d{2}-\d{2}$/.test(startDate)) {
        fail('invalid_schedule', 'start_date: must be a date, YYYY-MM-DD', 422);
      }
      // The mock cannot judge a description; one with fewer than three words stands in for "not a project".
      if (about.split(/\s+/).length < 3) {
        fail('invalid_schedule', 'That does not describe a project I can plan. Say what the project should deliver.', 422);
      }
      const tasks = [
        { id: 'A', name: 'Agree the scope and the deliverables', duration_days: 3, depends_on: [] },
        { id: 'B', name: 'Plan the work and the roles', duration_days: 2, depends_on: ['A'] },
        { id: 'C', name: 'Design', duration_days: 5, depends_on: ['B'] },
        { id: 'D', name: 'Build', duration_days: 10, depends_on: ['C'] },
        { id: 'E', name: 'Prepare the test cases', duration_days: 3, depends_on: ['C'] },
        { id: 'F', name: 'Test and fix', duration_days: 4, depends_on: ['D', 'E'] },
        { id: 'G', name: 'Hand over', duration_days: 1, depends_on: ['F'] },
      ];
      const schedule = computeSchedule(startDate ?? new Date().toISOString().slice(0, 10), structuredClone(tasks), []);
      return {
        draft: { start_date: schedule.start_date, tasks, holidays: [] },
        schedule,
        assumptions: ['One small team works on the project full time.', 'Testing starts only when the build is complete.'],
        notice:
          'This is a draft the assistant wrote from your description and general practice, not from your course documents. Check every task, duration and dependency before you rely on it.',
        // "in N weeks" in the description stands in for the model reading a time from it.
        target_days: /(\d+) weeks?/.test(about) ? Number(/(\d+) weeks?/.exec(about)![1]) * 5 : null,
      };
    },

    async listSavedSchedules(signal) {
      await wait(delayMs / 3, signal);
      checkAccess();
      if (!savingOn) return null;
      return [...saved.values()]
        .sort((a, b) => b.updated_at.localeCompare(a.updated_at))
        .map(({ id, name, start_date, tasks, created_at, updated_at }) => ({ id, name, start_date, task_count: tasks.length, created_at, updated_at }));
    },
    async getSavedSchedule(id, signal) {
      await wait(delayMs / 3, signal);
      checkAccess();
      return structuredClone(ownSaved(id));
    },
    async createSavedSchedule(input, signal) {
      await wait(delayMs / 3, signal);
      checkAccess();
      if (!savingOn) fail('saved_schedule_not_found', 'No such route.', 404);
      const checked = checkedSave(input);
      if (saved.size >= 50) fail('saved_schedule_limit', 'You already have 50 saved schedules.', 409);
      const at = savedNow();
      const made: SavedSchedule = { id: newId('saved'), ...checked, created_at: at, updated_at: at };
      saved.set(made.id, made);
      return structuredClone(made);
    },
    async replaceSavedSchedule(id, input, signal) {
      await wait(delayMs / 3, signal);
      checkAccess();
      const kept = ownSaved(id);
      const next: SavedSchedule = { ...kept, ...checkedSave(input), updated_at: savedNow() };
      saved.set(id, next);
      return structuredClone(next);
    },
    async deleteSavedSchedule(id, signal) {
      await wait(delayMs / 3, signal);
      checkAccess();
      ownSaved(id);
      saved.delete(id);
    },

    async listConnectors(signal) {
      await wait(delayMs / 3, signal);
      checkAccess();
      return connectorsOn ? structuredClone([jira, ...tools]) : [];
    },

    async connect(name, credentials, signal) {
      await wait(delayMs, signal);
      checkAccess();
      if (connector(name).auth === 'oauth') fail('connector_uses_oauth', 'This connector is connected by signing in to it.', 409);
      const { site = '', email = '', token = '' } = credentials;
      if (!/^https:\/\/[a-z0-9-]+\.atlassian\.net$/i.test(site) || !/^\S+@\S+\.\S+$/.test(email) || !token || /\s/.test(token)) {
        fail('invalid_request', 'The request was not valid.', 422);
      }
      // Ten tries, as the backend allows in ten minutes; the mock does not let them lapse.
      if (++connectTries > 10) fail('rate_limited', 'Too many attempts. Try again later.', 429);
      if (token === MOCK_REJECTED_TOKEN) fail('connector_rejected_credentials', 'The service refused the credentials.', 422);
      jira.connected = true;
      jira.account = 'Ada Student';
      jira.connected_at = now();
      return structuredClone(jira);
    },

    async disconnect(name, signal) {
      await wait(delayMs / 3, signal);
      checkAccess();
      const one = connector(name);
      one.connected = false;
      one.account = null;
      one.connected_at = null;
      one.site = null;
      if (one === jira) jiraApproved = false;
      // The user's pending actions on it are cancelled.
      for (const [id, waiting] of actions) {
        if (waiting.connector === name && waiting.status === 'pending') actions.set(id, { ...waiting, status: 'cancelled' });
      }
    },

    async startConnection(name, returnTo, signal) {
      await wait(delayMs / 3, signal);
      checkAccess();
      if (connector(name).auth !== 'oauth') fail('connector_uses_credentials', 'This connector is connected with typed details.', 409);
      if (returnTo !== undefined && (!returnTo.startsWith('/') || returnTo.includes('//') || returnTo.length > 200)) {
        fail('invalid_request', 'The request was not valid.', 422);
      }
      if (++connectTries > 10) fail('rate_limited', 'Too many attempts. Try again later.', 429);
      const state = `mock-state-${++oauthSeq}`;
      oauthStates.set(state, { name, returnTo: returnTo ?? null });
      // No Atlassian here: the mock sends the browser straight back, approved.
      return {
        authorize_url: `/connectors/${name}/callback?code=${MOCK_OAUTH_CODE}&state=${state}`,
        expires_at: new Date(Date.now() + 10 * 60_000).toISOString(),
      };
    },

    async finishConnection(name, code, state, signal) {
      await wait(delayMs, signal);
      checkAccess();
      const one = connector(name);
      const started = oauthStates.get(state);
      if (!started || started.name !== name) fail('oauth_state_invalid', 'This approval is unknown, expired or already used.', 422);
      const returnTo = started.returnTo;
      oauthStates.delete(state);
      if (one !== jira) {
        // No site step: a refused code (a permission left out, say) stores nothing; otherwise it is connected at once.
        if (code !== MOCK_OAUTH_CODE) fail('connector_rejected_credentials', 'The service refused the credentials.', 422);
        one.connected = true;
        one.account = TOOLS[name as MockTool].account;
        one.connected_at = now();
        return { connector: structuredClone(one), return_to: returnTo };
      }
      if (code !== MOCK_OAUTH_CODE || jiraSites.length === 0) {
        fail('connector_rejected_credentials', 'The service refused the credentials.', 422);
      }
      jiraApproved = true;
      jira.account = 'Ada Student';
      if (jiraSites.length === 1) {
        jira.connected = true;
        jira.connected_at = now();
        jira.site = jiraSites[0];
      } else {
        jira.connected = false;
        jira.site = null;
      }
      return { connector: structuredClone(jira), return_to: returnTo };
    },

    async listConnectorSites(name, signal) {
      await wait(delayMs / 3, signal);
      checkAccess();
      // Only Jira has sites to choose from; for the others there is no such route.
      if (connector(name) !== jira) fail('not_found', 'No such connector.', 404);
      if (!jiraApproved) fail('connector_not_connected', 'Access has not been approved.', 409);
      return structuredClone(jiraSites);
    },

    async chooseConnectorSite(name, id, signal) {
      await wait(delayMs / 3, signal);
      checkAccess();
      // Only Jira has sites to choose from; for the others there is no such route.
      if (connector(name) !== jira) fail('not_found', 'No such connector.', 404);
      if (!jiraApproved) fail('connector_not_connected', 'Access has not been approved.', 409);
      const site = jiraSites.find((one) => one.id === id);
      if (!site) fail('invalid_request', 'The request was not valid.', 422);
      jira.connected = true;
      jira.connected_at = now();
      jira.site = site;
      return structuredClone(jira);
    },

    async getAction(id, signal) {
      await wait(delayMs / 3, signal);
      checkAccess();
      return structuredClone(action(id));
    },

    async confirmAction(id, signal) {
      await wait(delayMs, signal);
      checkAccess();
      const pending = action(id);
      if (pending.status !== 'pending') fail('action_not_pending', 'The action is no longer pending.', 409);
      const after = runAction(pending, options.actionOutcome ?? 'done');
      actions.set(id, after);
      return structuredClone(after);
    },

    async cancelAction(id, signal) {
      await wait(delayMs / 3, signal);
      checkAccess();
      const pending = action(id);
      if (pending.status !== 'pending' && pending.status !== 'cancelled') {
        fail('action_not_pending', 'The action is no longer pending.', 409);
      }
      const after: ConnectorAction = { ...pending, status: 'cancelled' };
      actions.set(id, after);
      return structuredClone(after);
    },

    async deleteConversation(id, signal) {
      await wait(delayMs / 3, signal);
      checkAccess();

      owned(id);
      conversations.delete(id);
    },

    async setFeedback(messageId, rating, reason, signal): Promise<Feedback> {
      await wait(delayMs / 3, signal);
      checkAccess();

      if (reason !== undefined && (!reason.trim() || reason.length > MAX_FEEDBACK_REASON_CHARS)) {
        fail('invalid_request', 'The reason is blank or too long.', 422);
      }

      const message = findAnswer(messageId);
      const at = now();
      message.feedback = {
        message_id: messageId,
        rating,
        // Leaving the reason out clears an earlier one.
        reason: reason ?? null,
        created_at: message.feedback?.created_at ?? at,
        updated_at: at,
      };
      return structuredClone(message.feedback);
    },

    async clearFeedback(messageId, signal) {
      await wait(delayMs / 3, signal);
      checkAccess();

      findAnswer(messageId).feedback = null;
    },

    async listAdminFeedback(pageOptions = {}) {
      await wait(delayMs / 3, pageOptions.signal);
      checkAccess();
      requireAdmin();

      const all: AdminFeedback[] = [];
      for (const conversation of conversations.values()) {
        conversation.messages.forEach((message, index) => {
          if (!message.feedback || !message.answer) return;
          if (pageOptions.rating && message.feedback.rating !== pageOptions.rating) return;

          const question = conversation.messages[index - 1].content;
          const { message_id, rating, reason, created_at, updated_at } = message.feedback;
          all.push({
            id: `mock-feedback-${message_id}`,
            message_id,
            rating,
            reason,
            created_at,
            updated_at,
            question,
            retrieval_query: message.answer.retrieval_query ?? question,
            // The entry must not say which conversation or message it came
            // from, so the answer is sent without the two fields that would.
            answer: withoutIdentifiers(message.answer),
          });
        });
      }

      all.sort((a, b) => b.updated_at.localeCompare(a.updated_at));
      return page(all, pageOptions);
    },

    async listDigests(kind, signal) {
      await wait(delayMs / 3, signal);
      checkAccess();
      // Off for everyone, admin or not, before who is asking is looked at.
      if (options.digests === false) return null;
      requireAdmin();
      if (kind !== undefined && !(DIGEST_KINDS as readonly string[]).includes(kind)) fail('invalid_request', 'The request was not valid.', 422);
      const all = options.digests === 'empty' ? [] : MOCK_DIGESTS;
      return structuredClone(
        all
          .filter((digest) => kind === undefined || digest.kind === kind)
          .sort((a, b) => b.created_at.localeCompare(a.created_at))
          .slice(0, 20),
      );
    },

    async getAdminMetrics(signal): Promise<AdminMetrics> {
      await wait(delayMs / 3, signal);
      checkAccess();
      requireAdmin();

      // Counted from what the mock holds; the timings are invented, since
      // the mock does no work that takes time.
      const answers = [...conversations.values()].flatMap((conversation) =>
        conversation.messages.filter((message) => message.answer).map((message, turn) => ({ message, turn })),
      );
      const up = answers.filter(({ message }) => message.feedback?.rating === 'up').length;
      const down = answers.filter(({ message }) => message.feedback?.rating === 'down').length;
      const totals = { up, down, down_share: up + down === 0 ? null : down / (up + down) };
      const timing = (median_ms: number, p95_ms: number, max_ms: number) => ({ count: answers.length, median_ms, p95_ms, max_ms });

      return {
        uptime_s: Math.round((clock - MOCK_STARTED) / 1000) + 5400,
        answers: {
          total: answers.length,
          declined: answers.filter(({ message }) => message.answer?.insufficient_context).length,
          follow_ups: answers.filter(({ turn }) => turn > 0).length,
        },
        cache: { hit: 0, miss: answers.length, off: 0, entries: answers.length, given_from_entries: 0 },
        errors: {},
        model_failures: {},
        left_the_queue: 0,
        timings:
          answers.length === 0
            ? ({} as Record<string, TimingSummary>)
            : {
                total: timing(38200, 71400, 90300),
                queue: timing(0, 21000, 44000),
                search: timing(900, 2100, 4800),
                generate: timing(36800, 52000, 61000),
              },
        queue: { answering: 0, waiting: 0, max_concurrent: 2, max_waiting: 8 },
        feedback: { ...totals, last_7_days: totals },
      };
    },

    async listDocuments(pageOptions = {}) {
      await wait(delayMs / 3, pageOptions.signal);
      checkAccess();
      // The owner's rule: the list of documents is for admins.
      requireAdmin();

      const all = libraryDocuments
        .filter((document) => !pageOptions.collection || document.collection === pageOptions.collection)
        .sort((a, b) => a.title.localeCompare(b.title));
      return page(all, pageOptions);
    },
  };
}
