import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { AssistantApiError, type AssistantClient, type User, type WorkspaceClient } from '../api/types';
import { linkTokenFrom } from '../router';
import { clearSession, loadSession, msLeft, saveSession, type StoredSession } from '../session';
import { isWorkspace } from './useAssistant';

/** Why the sign-in page is showing, when there is something to say about it. */
export type SignedOutReason = 'expired' | 'signed_out' | 'invalid_link' | 'forbidden';

export type SessionState =
  /** Finding out whether anyone is signed in. */
  | { status: 'checking' }
  | { status: 'signed_out'; reason?: SignedOutReason }
  /** `user` is null for a backend that has no sign-in: everyone is let in, nobody is named. */
  /** `viaLink`: this page load signed in from an emailed link, which lets a password be set without the old one. */
  | { status: 'signed_in'; user: User | null; viaLink?: boolean }
  /** The backend could not say. Not the same as signed out. */
  | { status: 'unavailable'; error: AssistantApiError };

function toApiError(error: unknown): AssistantApiError {
  if (error instanceof AssistantApiError) return error;
  return new AssistantApiError('unknown', error instanceof Error ? error.message : '');
}

/** A backend that has no such route: it answers 404 or 405, and not about a stored thing. */
export function saysNoSuchRoute(error: AssistantApiError): boolean {
  return error.code !== 'not_found' && (error.status === 404 || error.status === 405);
}

/** Signing in and up fail in their own ways, which the sign-in page shows. */
const UNGUARDED = new Set(['requestSignInLink', 'startSession', 'register', 'startPasswordSession']);

// setTimeout cannot wait longer than this; a longer session is rechecked then.
const MAX_TIMER_MS = 2_147_000_000;

/**
 * Wrap a client so that "sign in again" from any route ends the session
 * here too. Without this a page would show its own error and stay open on
 * data the backend no longer serves.
 */
function guarded<T extends AssistantClient>(client: T, onUnauthenticated: () => void): T {
  const wrapped = { ...client } as Record<string, unknown>;

  for (const [name, value] of Object.entries(client)) {
    if (typeof value !== 'function') continue;
    // Signing in fails in its own ways, which the sign-in page shows.
    if (UNGUARDED.has(name)) continue;

    wrapped[name] = (...args: unknown[]) => {
      const result = (value as (...inner: unknown[]) => unknown).apply(client, args);
      if (!(result instanceof Promise)) return result;

      return result.catch((error: unknown) => {
        if (error instanceof AssistantApiError && error.code === 'unauthenticated') onUnauthenticated();
        throw error;
      });
    };
  }

  return wrapped as T;
}

/**
 * Who is signed in, and signing in and out.
 *
 * On opening: a sign-in link in the address is exchanged for a session;
 * otherwise the backend is asked who the caller is. The answer decides the
 * state, not what this browser has stored, so a session ended on the server
 * is noticed and a backend without sign-in simply lets everyone in.
 */
export function useSession(client: AssistantClient, linkHash: string) {
  const [state, setState] = useState<SessionState>({ status: 'checking' });
  const stored = useRef<StoredSession | null>(null);
  const started = useRef(false);

  const signedOut = useCallback((reason?: SignedOutReason) => {
    clearSession();
    stored.current = null;
    setState({ status: 'signed_out', reason });
  }, []);

  const check = useCallback(async () => {
    // A client that only answers questions has nobody to sign in.
    if (!isWorkspace(client)) {
      setState({ status: 'signed_in', user: null });
      return;
    }

    setState({ status: 'checking' });
    const token = linkTokenFrom(linkHash);

    try {
      if (token) {
        const session = await client.startSession(token);
        stored.current = saveSession(session);
        setState({ status: 'signed_in', user: session.user, viaLink: true });
        return;
      }

      stored.current = loadSession();
      setState({ status: 'signed_in', user: await client.me() });
    } catch (caught) {
      const error = toApiError(caught);

      if (error.code === 'invalid_link') signedOut('invalid_link');
      // Opening the page signed out is the ordinary case, not an expiry.
      else if (error.code === 'unauthenticated') signedOut(stored.current ? 'expired' : undefined);
      else if (error.code === 'forbidden') signedOut('forbidden');
      else if (saysNoSuchRoute(error)) setState({ status: 'signed_in', user: null });
      else setState({ status: 'unavailable', error });
    }
  }, [client, linkHash, signedOut]);

  useEffect(() => {
    // Once per page: a sign-in link works once, and React's development
    // mode would otherwise spend it on a first, discarded run.
    if (started.current) return;
    started.current = true;
    void check();
  }, [check]);

  // Sign out here when the session's own time is up, rather than on the next refused request.
  const signedIn = state.status === 'signed_in';
  useEffect(() => {
    const session = stored.current;
    if (!signedIn || !session) return;

    const left = msLeft(session);
    if (!Number.isFinite(left)) return;

    const timer = setTimeout(() => (msLeft(session) <= 0 ? signedOut('expired') : undefined), Math.min(Math.max(left, 0), MAX_TIMER_MS));
    return () => clearTimeout(timer);
  }, [signedIn, signedOut]);

  /** Sign in with a password. A refusal is thrown, for the sign-in page to show. */
  const signIn = useCallback(
    async (email: string, password: string, signal?: AbortSignal) => {
      if (!isWorkspace(client)) return;
      const session = await client.startPasswordSession(email, password, signal);
      stored.current = saveSession(session);
      setState({ status: 'signed_in', user: session.user });
    },
    [client],
  );

  /** A password was set or changed: the user now has one. */
  const passwordSet = useCallback(() => {
    setState((current) =>
      current.status === 'signed_in' && current.user ? { ...current, user: { ...current.user, has_password: true } } : current,
    );
  }, []);

  const signOut = useCallback(async () => {
    try {
      if (isWorkspace(client)) await client.endSession();
    } catch {
      // The backend could not be told. This browser forgets the session all the same.
    }
    signedOut('signed_out');
  }, [client, signedOut]);

  /** The same client, with an ended session noticed wherever it shows up. */
  const guardedClient = useMemo(() => guarded(client, () => signedOut('expired')), [client, signedOut]);

  return { state, signIn, passwordSet, signOut, retry: check, client: guardedClient as AssistantClient | WorkspaceClient };
}
