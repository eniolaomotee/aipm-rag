import type { ApiErrorCode, EvidenceLevel, HealthProblem, Source } from '../api/types';

/** Wording for the things the backend sends as codes. */

const SOURCE_TYPES: Record<string, string> = {
  school: 'School document',
  general: 'General reference',
  template: 'Template',
  approved_faq: 'Approved FAQ',
  project_file: 'Project file',
};

export function sourceTypeLabel(sourceType: string): string {
  return SOURCE_TYPES[sourceType] ?? sourceType;
}

const COLLECTIONS: Record<string, string> = {
  school: 'School collection',
  general: 'General collection',
};

export function collectionLabel(collection: string | null | undefined): string | null {
  if (!collection) return null;
  return COLLECTIONS[collection] ?? collection;
}

/**
 * Where in the document the passage is. The backend sends one number that is
 * a page for a PDF and a sheet position for a workbook, and does not say
 * which, so the label cannot either. Word files have no page at all.
 */
export function locatorLabel(source: Pick<Source, 'page'>): string | null {
  if (source.page === undefined) return null;
  return source.page === null ? 'No page reference' : `Page/sheet ${source.page}`;
}

export const EVIDENCE_LABELS: Record<EvidenceLevel, string> = {
  sufficient: 'Supported by the documents',
  partial: 'Partly covered by the documents',
  none: 'Not in the documents',
};

export interface ErrorCopy {
  title: string;
  advice: string;
  /** Whether asking the same question again could help. */
  retry: boolean;
}

const ERROR_COPY: Record<ApiErrorCode, ErrorCopy> = {
  invalid_input: {
    title: 'That question can’t be sent',
    advice: 'Change the question and ask again.',
    retry: false,
  },
  invalid_request: {
    title: 'This page sent a request the service refused',
    advice: 'That is a fault in this page, not in your question. Asking again will not help; please report it.',
    retry: false,
  },
  busy: {
    title: 'The assistant is busy',
    advice:
      'It is already answering as many questions as it can. That includes any you cancelled: the service finishes those in the background.',
    retry: true,
  },
  internal_error: {
    title: 'The service failed unexpectedly',
    advice: 'This is a fault in the service, not a gap in the documents. Asking again is unlikely to help; please report it.',
    retry: false,
  },
  unauthenticated: {
    title: 'You need to sign in again',
    advice: 'Your sign-in has ended or was not accepted. Sign in again, then ask once more.',
    retry: false,
  },
  forbidden: {
    title: 'This account can’t use the assistant',
    advice: 'You are signed in, but this account is not allowed to do that. Asking again will not help.',
    retry: false,
  },
  auth_unavailable: {
    title: 'Sign-in can’t be checked right now',
    advice: 'The service could not confirm who is signed in. This is not about your account. Try again in a moment.',
    retry: true,
  },
  storage_unavailable: {
    title: 'Your conversations can’t be saved right now',
    advice: 'Nothing was stored, so no answer is shown. Try again in a moment.',
    retry: true,
  },
  not_found: {
    title: 'That conversation is no longer there',
    advice: 'It may have been deleted. Start a new conversation and ask again.',
    retry: false,
  },
  saved_schedule_not_found: {
    title: 'That saved schedule is no longer there',
    advice: 'It may have been deleted in another tab.',
    retry: false,
  },
  saved_schedule_limit: {
    title: 'You have as many saved schedules as can be kept',
    advice: 'Delete one you no longer need, then save again.',
    retry: false,
  },
  invalid_schedule: {
    title: 'Those tasks cannot be scheduled',
    advice: 'Check the durations and what each task comes after.',
    retry: false,
  },
  connector_rejected_credentials: {
    title: 'The service refused those details',
    advice: 'Check the address, the email and the token. Nothing was saved.',
    retry: false,
  },
  connector_unavailable: {
    title: 'The service could not be reached',
    advice: 'It did not answer in time. Nothing was saved; try again shortly.',
    retry: true,
  },
  oauth_state_invalid: {
    title: 'That approval can no longer be used',
    advice: 'It expired or was already used. Start the connection again from the Account page.',
    retry: false,
  },
  connector_uses_oauth: {
    title: 'This tool is now connected by signing in to it',
    advice: 'Reload the page, then press Connect.',
    retry: false,
  },
  connector_uses_credentials: {
    title: 'This tool is connected by typing its details',
    advice: 'Reload the page, then press Connect.',
    retry: false,
  },
  connector_not_connected: {
    title: 'Access has not been approved yet',
    advice: 'Start the connection again from the Account page.',
    retry: false,
  },
  action_not_pending: {
    title: 'That has already been dealt with',
    advice: 'It was confirmed or cancelled already, or it expired. Ask again to get a new one.',
    retry: false,
  },
  workflow_not_found: {
    title: 'That guided activity isn’t available',
    advice: 'It may have been switched off. You can still ask your question in the usual way.',
    retry: false,
  },
  question_in_progress: {
    title: 'Your earlier question is still being answered',
    advice: 'One question at a time. That includes one you stopped waiting for: the service finishes it first.',
    retry: true,
  },
  rate_limited: {
    title: 'You have asked as many questions as allowed for now',
    advice: 'The limit is per person and resets by itself.',
    retry: true,
  },
  invalid_link: {
    title: 'This sign-in link can’t be used',
    advice: 'A link works once and for a short time. Ask for a new one.',
    retry: false,
  },
  invalid_credentials: {
    title: 'That address and password don’t match',
    advice: 'Check both, or ask for a sign-in link by email instead.',
    retry: false,
  },
  weak_password: {
    title: 'That password can’t be used',
    advice: 'Use at least 10 characters.',
    retry: false,
  },
  invite_exists: {
    title: 'That address is already invited',
    advice: 'Nothing was changed.',
    retry: false,
  },
  gateway_error: {
    title: 'No reply came from the assistant',
    advice:
      'Something between this page and the service answered in its place. The service may not be running. Try again in a moment.',
    retry: true,
  },
  network_error: {
    title: 'The assistant can’t be reached',
    advice: 'Your question was not answered. Check your connection, or try again in a moment.',
    retry: true,
  },
  timeout: {
    title: 'The answer took too long',
    advice: 'The request was abandoned. Try again, or ask a shorter question.',
    retry: true,
  },
  retrieval_failed: {
    title: 'The documents couldn’t be searched',
    advice: 'This is a fault in the service, not a gap in the documents. Try again in a moment.',
    retry: true,
  },
  model_unavailable: {
    title: 'The language model isn’t available',
    advice: 'The documents were searched, but no answer could be written. Try again in a moment.',
    retry: true,
  },
  generation_failed: {
    title: 'The model didn’t produce a usable answer',
    advice: 'It could not write an answer with valid sources. Asking again sometimes works.',
    retry: true,
  },
  configuration_error: {
    title: 'The assistant is set up incorrectly',
    advice: 'Whoever runs the service needs to fix this. Asking again will not help.',
    retry: false,
  },
  invalid_response: {
    title: 'The assistant sent back something unexpected',
    advice: 'The reply could not be read, so nothing is shown. Try again.',
    retry: true,
  },
  unknown: {
    title: 'Something went wrong',
    advice: 'The question was not answered. Try again.',
    retry: true,
  },
};

export function errorCopy(code: ApiErrorCode): ErrorCopy {
  return ERROR_COPY[code] ?? ERROR_COPY.unknown;
}

/** What to say in the banner for each reason the backend cannot answer. */
const HEALTH_COPY: Record<HealthProblem, string> = {
  unreachable: 'The service isn’t responding. It may not be running, or the connection to it is down.',
  gateway: 'Something between this page and the service answered in its place. The service may not be running.',
  check_timeout: 'The service did not say whether it is ready. It may be overloaded.',
  database: 'The service is running, but its documents can’t be read.',
  no_documents: 'The service is running, but it has no approved documents to search.',
  model_unreachable: 'The documents can be searched, but the language model’s server isn’t running.',
  model_not_installed: 'The documents can be searched, but the language model isn’t installed on the server.',
  model_cannot_load:
    'The documents can be searched, but the language model could not be loaded. The server may not have enough free memory.',
  model_load_timeout: 'The documents can be searched, but the language model is taking too long to load.',
  model_client_missing:
    'The documents can be searched, but the service is missing the software it needs to reach the language model.',
  storage: 'The service is running, but it can’t save conversations right now.',
  not_ready: 'The service is running, but it reports that it can’t answer questions.',
};

/**
 * What to say for a reason. A reason this interface has no wording for gets
 * the general sentence, followed by the backend's own words when it gave any.
 */
export function healthCopy(problem: HealthProblem | undefined, detail?: string): string {
  const known = HEALTH_COPY[problem ?? 'not_ready'] ?? HEALTH_COPY.not_ready;
  if (!detail || (problem && problem !== 'not_ready')) return known;

  const reason = detail.length > 200 ? `${detail.slice(0, 200)}…` : detail;
  return `${known} Its reason: “${reason}”.`;
}

export function plural(count: number, one: string, many: string): string {
  return `${count} ${count === 1 ? one : many}`;
}

const WHEN = new Intl.DateTimeFormat('en-GB', { dateStyle: 'medium', timeStyle: 'short' });

/** A stored time in the reader's own time zone: "10 Dec 2026, 09:14". The text as sent if it cannot be read. */
export function formatWhen(iso: string): string {
  const time = Date.parse(iso);
  return Number.isNaN(time) ? iso : WHEN.format(time);
}

const MONTH = new Intl.DateTimeFormat('en-GB', { month: 'long', year: 'numeric' });
const DAY_MS = 24 * 60 * 60 * 1000;

/**
 * The heading a stored time is listed under, by the reader's own calendar:
 * "Today", "Yesterday", "Earlier this week" (the five days before that), then
 * the month, "November 2026". "Earlier" if the time cannot be read.
 */
export function whenGroup(iso: string, now: Date = new Date()): string {
  const time = Date.parse(iso);
  if (Number.isNaN(time)) return 'Earlier';

  const midnight = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
  if (time >= midnight) return 'Today';
  if (time >= midnight - DAY_MS) return 'Yesterday';
  if (time >= midnight - 6 * DAY_MS) return 'Earlier this week';
  return MONTH.format(time);
}

const ONE_DECIMAL = new Intl.NumberFormat('en', { maximumFractionDigits: 1 });

/** A duration measured in milliseconds, in the unit a person would use: "12 ms", "0.9 s", "38.2 s", "1 min 30 s". */
export function formatDuration(ms: number): string {
  if (ms < 1000) return `${Math.round(ms)} ms`;
  const seconds = ms / 1000;
  if (seconds < 60) return `${ONE_DECIMAL.format(seconds)} s`;

  const whole = Math.round(seconds);
  const rest = whole % 60;
  return rest === 0 ? `${Math.floor(whole / 60)} min` : `${Math.floor(whole / 60)} min ${rest} s`;
}

/** How long something has been running: "40 seconds", "25 minutes", "1 h 30 min", "3 days 4 h". */
export function formatUptime(seconds: number): string {
  if (seconds < 60) return plural(Math.floor(seconds), 'second', 'seconds');
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return plural(minutes, 'minute', 'minutes');

  const hours = Math.floor(minutes / 60);
  if (hours < 24) return minutes % 60 === 0 ? `${hours} h` : `${hours} h ${minutes % 60} min`;

  const days = Math.floor(hours / 24);
  return hours % 24 === 0 ? plural(days, 'day', 'days') : `${plural(days, 'day', 'days')} ${hours % 24} h`;
}

/** A share between 0 and 1 as a percentage: "10%", and "under 1%" for a share that would round to nothing. */
export function formatShare(share: number): string {
  if (share > 0 && share < 0.005) return 'under 1%';
  return `${Math.round(share * 100)}%`;
}
