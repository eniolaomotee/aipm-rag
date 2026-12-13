import {
  AssistantApiError,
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
  type Session,
  type Stage,
  type User,
  type WorkspaceClient,
  type TimingSummary,
} from '../types';

import { declinedAnswer, followUpAnswer, generalAnswer, libraryDocuments, partialAnswer, sufficientAnswer } from './fixtures';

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
      // A week from the mock's clock.
      expires_at: new Date(clock + 7 * 24 * 3600 * 1000).toISOString().replace('.000Z', 'Z'),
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

  function findAnswer(messageId: string): Message {
    for (const conversation of conversations.values()) {
      const message = conversation.messages.find((candidate) => candidate.id === messageId);
      if (message?.role === 'assistant') return message;
    }
    fail('not_found', 'No such message.', 404);
  }

  function summary(conversation: StoredConversation): Conversation {
    const { messages, ...fields } = conversation;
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

const previousAssistantMessage = [...(conversation?.messages ?? [])]
  .reverse()
  .find((message) => message.role === 'assistant');

const previousAnswerWasScrum =
  previousAssistantMessage?.answer?.limitation?.includes(
    'guided mock Scrum workflow',
  ) ?? false;

const workflowStarters = [
  'help me conduct sprint planning',
  'help me prepare for a daily scrum stand-up',
  'help me conduct a sprint review',
  'help me conduct a sprint retrospective',
  'help me write a user story',
];
const isNewWorkflow = workflowStarters.some((starter) =>
  question.toLowerCase().includes(starter),
);
const isScrumFollowUp = previousAnswerWasScrum && !isNewWorkflow;
const previousWorkflowRequest = isScrumFollowUp
  ? [...(conversation?.messages ?? [])]
      .reverse()
      .find(
        (message) =>
          message.role === 'user' &&
          workflowStarters.some((starter) =>
            message.content.toLowerCase().includes(starter),
          ),
      )
  : undefined;
const workflowText = [
  question,
  previousWorkflowRequest?.content ?? '',
].join(' ').toLowerCase();
let scrumAnswer: AssistantAnswer | null = null;
if (workflowText.includes('sprint planning')) {
  scrumAnswer = {
    basis: 'general_knowledge',
    answer: isScrumFollowUp
      ? 'Next, identify the team capacity and review the product backlog. Which tasks can your team realistically complete during this sprint?'
      : 'Welcome to Sprint Planning! Let’s build your sprint step by step.\n\nFirst, what is your sprint goal? Describe what your team wants to achieve by the end of this sprint.',
    sources: [],
    insufficient_context: true,
    evidence_level: 'none',
    limitation: 'This is a guided mock Scrum workflow, not an answer retrieved from course documents.',
    retrieved_chunk_ids: [],
    rejected_citations: [],
  };
} else if (workflowText.includes('stand-up')) {
  scrumAnswer = {
    basis: 'general_knowledge',
    answer: isScrumFollowUp
      ? 'What will you work on next, and is anything blocking your progress?'
      : 'Welcome to your Daily Stand-up!\n\nFirst: What did you complete since your last stand-up?',
    sources: [],
    insufficient_context: true,
    evidence_level: 'none',
    limitation: 'This is a guided mock Scrum workflow, not an answer retrieved from course documents.',
    retrieved_chunk_ids: [],
    rejected_citations: [],
  };
} else if (workflowText.includes('sprint review')) {
  scrumAnswer = {
    basis: 'general_knowledge',
    answer: isScrumFollowUp
      ? 'What feedback did stakeholders provide, and what changes should be considered for the product backlog?'
      : 'Welcome to your Sprint Review!\n\nFirst, what work did your team complete during this sprint? Tell me about the completed features or deliverables.',
    sources: [],
    insufficient_context: true,
    evidence_level: 'none',
    limitation: 'This is a guided mock Scrum workflow, not an answer retrieved from course documents.',
    retrieved_chunk_ids: [],
    rejected_citations: [],
  };
} else if (workflowText.includes('user story')) {
  const isStoryStart = question
    .toLowerCase()
    .includes('help me write a user story');
   const previousStoryInputs = isScrumFollowUp
    ? [...(conversation?.messages ?? [])]
        .reverse()
        .slice(1)
        .filter((message) => message.role === 'user')
        .map((message) => message.content)
        .reverse()
        .slice(1)
    : [];
  const storyInputs = [
    ...previousStoryInputs,
    ...(isStoryStart ? [] : [question]),
  ];

  const userRole = storyInputs[0] ?? '';
  const userGoal = storyInputs[1] ?? '';
  const userBenefit = storyInputs[2] ?? '';

  let storyResponse: string;

  if (storyInputs.length === 0) {
    storyResponse =
      'Let’s create your user story!\n\n' +
      'First, who is the user or person who needs this feature? ' +
      'For example, a student, project manager or team member.';
  } else if (storyInputs.length === 1) {
    storyResponse =
      'What does this user want to achieve? ' +
      'Describe the feature or goal they need.';
  } else if (storyInputs.length === 2) {
    storyResponse =
      'Why is this feature valuable to the user? ' +
      'What benefit will they get from it?';
  } else {

const cleanRole = userRole.trim().replace(/^(a|an|the)\s+/i, '');
const cleanGoal = userGoal.trim().replace(/[.!?]+$/, '');
const cleanBenefit = userBenefit.trim().replace(/[.!?]+$/, '');

const article = /^[aeiou]/i.test(cleanRole) ? 'an' : 'a';

const goal = /^(to |be able to )/i.test(cleanGoal)
  ? cleanGoal
  : `to ${cleanGoal.charAt(0).toLowerCase()}${cleanGoal.slice(1)}`;

const benefitDetail = cleanBenefit
  .replace(/^(it|this feature|this)\s+helps?\s+(me|the user)\s+/i, '')
  .replace(/^i can\s+/i, '')
  .replace(/^to\s+/i, '');

const benefit =
  `I can ${benefitDetail.charAt(0).toLowerCase()}${benefitDetail.slice(1)}`;

storyResponse =
  `Here is your completed user story:\n\n` +
  `As ${article} ${cleanRole.toLowerCase()}, I want ${goal}, so that ${benefit}.\n\n` +
  'Acceptance Criteria:\n\n' +
  '1. Given the project manager has access to a project, when they open its task list, then all project tasks are displayed.\n\n' +
  '2. Given a task exists, when its status changes, then the updated status is displayed.\n\n' +
  '3. Given a task has a deadline, when the deadline passes, then the task is identified as delayed.\n\n' +
  '4. Given multiple tasks are delayed, when the project manager views the project, then all delayed tasks are identifiable.';

  }

  scrumAnswer = {
    basis: 'general_knowledge',
    answer: storyResponse,
    sources: [],
    insufficient_context: true,
    evidence_level: 'none',
    limitation:
      'This is a guided mock Scrum workflow, not an answer retrieved from course documents.',
    retrieved_chunk_ids: [],
    rejected_citations: [],
  };
} else if (workflowText.includes('retrospective')) {

  scrumAnswer = {
    basis: 'general_knowledge',
    answer: isScrumFollowUp
      ? 'What is one concrete action the team can take to improve the next sprint?'
      : 'Welcome to your Sprint Retrospective!\n\nFirst, what went well during this sprint? Share the practices or teamwork that helped you succeed.',
    sources: [],
    insufficient_context: true,
    evidence_level: 'none',
    limitation: 'This is a guided mock Scrum workflow, not an answer retrieved from course documents.',
    retrieved_chunk_ids: [],
    rejected_citations: [],
  };
}

const answer: AssistantAnswer = structuredClone(
  scrumAnswer ?? (isFollowUp && chosen === 'sufficient'
    ? followUpAnswer
    : (ANSWERS[chosen] ?? sufficientAnswer)),
);

      answer.conversation_id = conversation?.id ?? null;
      answer.message_id = null;
      // A follow-up is searched for as a question that stands on its own.
      answer.retrieval_query = isFollowUp ? `${question} (about: ${conversation.messages[0].content})` : question;

      if (conversation) {
        const at = now();
        answer.message_id = newId('message');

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
      });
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

      const all = libraryDocuments
        .filter((document) => !pageOptions.collection || document.collection === pageOptions.collection)
        .sort((a, b) => a.title.localeCompare(b.title));
      return page(all, pageOptions);
    },
  };
}
