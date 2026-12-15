import { clearDraft } from './lib/scheduleDraft';
import type { Session } from './api/types';

/**
 * Where the signed-in session is kept between visits.
 *
 * The backend's session is an opaque token sent in the Authorization header.
 * It is kept in the browser's local storage so that closing the tab does not
 * sign the user out: a sign-in link works once, and asking for a new email
 * on every visit would be a poor trade. Anything that can run script on this
 * page could read it; the page loads no third-party script for that reason.
 */

const KEY = 'aipm.session';

export interface StoredSession {
  token: string;
  /** ISO time after which the backend no longer accepts the token. */
  expiresAt: string;
}

function storage(): Storage | null {
  try {
    return window.localStorage;
  } catch {
    // Storage can be forbidden outright (some privacy modes).
    return null;
  }
}

/** Milliseconds until the session ends by itself. Not finite when its time cannot be read. */
export function msLeft(session: StoredSession, now: number = Date.now()): number {
  return Date.parse(session.expiresAt) - now;
}

/** The stored session, or null when there is none, it is unreadable or its time has passed. */
export function loadSession(now: number = Date.now()): StoredSession | null {
  const raw = storage()?.getItem(KEY);
  if (!raw) return null;

  try {
    const value = JSON.parse(raw) as Partial<StoredSession>;
    if (typeof value.token !== 'string' || !value.token || typeof value.expiresAt !== 'string') throw new Error();

    const session: StoredSession = { token: value.token, expiresAt: value.expiresAt };
    // An unreadable time is left to the backend to judge; a past one is over.
    if (msLeft(session, now) <= 0) throw new Error();
    return session;
  } catch {
    clearSession();
    return null;
  }
}

export function saveSession(session: Pick<Session, 'token' | 'expires_at'>): StoredSession {
  const stored: StoredSession = { token: session.token, expiresAt: session.expires_at };
  try {
    storage()?.setItem(KEY, JSON.stringify(stored));
  } catch {
    // Storage full or forbidden: the session lasts for this page only.
  }
  return stored;
}

export function clearSession(): void {
  try {
    storage()?.removeItem(KEY);
    // What one user typed is not left for the next on a shared computer.
    clearDraft();
  } catch {
    // Nothing to remove from.
  }
}
