import { useCallback, useEffect, useState } from 'react';
import type { AssistantClient, Conversation, ConversationDetail, WorkspaceClient } from './api/types';
import { App } from './App';
import { AccountBar, type NavItem } from './components/AccountBar';
import { PageFrame } from './components/PageFrame';
import { isWorkspace } from './hooks/useAssistant';
import { useSession } from './hooks/useSession';
import { errorCopy } from './lib/format';
import { AdminPage } from './pages/AdminPage';
import { HistoryPage } from './pages/HistoryPage';
import { LibraryPage } from './pages/LibraryPage';
import { SchedulePage } from './pages/SchedulePage';
import { AccountPage } from './pages/AccountPage';
import { RESET_FLAG, SignInPage } from './pages/SignInPage';
import { Link, navigate, PATHS, usePath, connectorCallbackName } from './router';
import { ConnectorCallbackPage } from './pages/ConnectorCallbackPage';
import { DigestsPage } from './pages/DigestsPage';

const ADMIN: NavItem = { to: PATHS.admin, label: 'Admin', icon: 'admin' };
/** Drafts from the scheduled jobs: for admins, and only on a server that keeps them. */
const DIGESTS: NavItem = { to: PATHS.digests, label: 'Digests', icon: 'mail' };
/** The documents the assistant answers from: for admins, not for students. */
const LIBRARY: NavItem = { to: PATHS.library, label: 'Library', icon: 'library' };
/** How many recent conversations the side panel lists. */
const RECENT_SHOWN = 8;
const ASK: NavItem = { to: PATHS.ask, label: 'Ask', icon: 'ask' };
/** The pages that need what only a backend with stored data offers. */
const STORED: NavItem[] = [
  { to: PATHS.history, label: 'History', icon: 'history' },
  { to: PATHS.schedule, label: 'Schedule', icon: 'schedule' },
];

const ACCOUNT: NavItem = { to: PATHS.account, label: 'Account', icon: 'account' };

/** Whether a reset link was asked for from this browser; asking is forgotten once read. */
function takeResetRequest(): boolean {
  try {
    const asked = window.localStorage.getItem(RESET_FLAG) !== null;
    window.localStorage.removeItem(RESET_FLAG);
    return asked;
  } catch {
    return false;
  }
}

const SIGN_IN_PATHS: string[] = [PATHS.signIn, PATHS.verify];

/**
 * The whole interface: who is signed in decides whether the sign-in page or
 * the assistant is shown, and the path decides which page of the assistant.
 */
export function Root({ client }: { client: AssistantClient }) {
  const path = usePath();
  // Read once: the link's token is spent on the first look, and then leaves the address bar.
  const [linkHash] = useState(() => window.location.hash);
  const session = useSession(client, linkHash);
  const { state } = session;

  // The Ask page is made anew, with a stored conversation to carry on with,
  // each time one is opened from the history.
  const [ask, setAsk] = useState<{ key: number; resume?: ConversationDetail; send?: string }>({ key: 0 });
  const [activeId, setActiveId] = useState<string | null>(null);
  const [recentStamp, setRecentStamp] = useState(0);

  // Whether this server keeps digests, asked once an admin is signed in. Until
  // it says so, and whenever it cannot say, the Digests page is not offered.
  const [digestsOn, setDigestsOn] = useState(false);
  const isAdmin = 'user' in state && state.user?.role === 'admin';
  useEffect(() => {
    const asked = session.client;
    if (!isAdmin || !isWorkspace(asked) || typeof asked.listDigests !== 'function') {
      setDigestsOn(false);
      return;
    }
    const stop = new AbortController();
    asked
      .listDigests(undefined, stop.signal)
      .then((digests) => !stop.signal.aborted && setDigestsOn(digests !== null))
      .catch(() => !stop.signal.aborted && setDigestsOn(false));
    return () => stop.abort();
  }, [session.client, isAdmin]);
  const onConversation = useCallback((id: string | null) => {
    setActiveId(id);
    setRecentStamp((stamp) => stamp + 1);
  }, []);

  // The side panel lists the conversations used most recently. It is a
  // convenience: if the list cannot be fetched the panel simply has none.
  const [recent, setRecent] = useState<Conversation[]>([]);
  const named = state.status === 'signed_in' && state.user !== null;
  // The client as given, not the one that signs out on a refused request:
  // a list that is only a convenience must not end a session.
  const listClient = named && isWorkspace(client) ? client : null;

  useEffect(() => {
    if (!listClient) {
      setRecent([]);
      return;
    }
    const controller = new AbortController();
    listClient
      .listConversations({ limit: RECENT_SHOWN, signal: controller.signal })
      .then((page) => setRecent(page.items))
      .catch(() => undefined);
    return () => controller.abort();
    // Again whenever the Ask page moves to another conversation, a page is
    // changed to, or something was deleted.
  }, [listClient, activeId, path, recentStamp]);

  async function openRecent(from: WorkspaceClient, conversation: Conversation) {
    try {
      const detail = await from.getConversation(conversation.id);
      setAsk((current) => ({ key: current.key + 1, resume: detail }));
      navigate(PATHS.ask);
    } catch {
      // Gone, or out of reach: fetch the list again so the panel shows what is there.
      setRecentStamp((stamp) => stamp + 1);
    }
  }

  // The address follows the state: nobody stays on the sign-in page once
  // signed in, and a spent link's token does not stay in the address bar
  // or the history.
  useEffect(() => {
    const onSignIn = SIGN_IN_PATHS.includes(path);

    if (state.status === 'signed_in' && onSignIn) {
      // A reset link signs in like any other, and then leads to choosing the new password.
      const reset = state.viaLink === true && state.user?.has_password != null && takeResetRequest();
      navigate(reset ? PATHS.account : PATHS.ask, { replace: true });
    }
    if (state.status === 'signed_out' && (!onSignIn || window.location.hash)) navigate(PATHS.signIn, { replace: true });
  }, [state, path]);

  if (state.status === 'checking') {
    return (
      <PageFrame>
        <main className="main">
          <p className="loading__text" role="status">
            Checking your sign-in…
          </p>
        </main>
      </PageFrame>
    );
  }

  if (state.status === 'unavailable') {
    const copy = errorCopy(state.error.code);

    return (
      <PageFrame>
        <main className="main">
          <div className="note note--error" role="alert">
            <h2 className="note__title">{copy.title}</h2>
            <p>The page could not find out whether you are signed in, so nothing is shown yet.</p>
            <button type="button" className="button button--primary" onClick={() => void session.retry()}>
              Try again
            </button>
          </div>
        </main>
      </PageFrame>
    );
  }

  if (state.status === 'signed_out') {
    // Only a client with sign-in routes can be signed out of.
    return (
      <SignInPage
        client={client as WorkspaceClient}
        reason={state.reason}
        onSignIn={(email, password, signal) => session.signIn(email, password, signal)}
      />
    );
  }

  // A named user means a backend that stores things for them.
  const workspace = isWorkspace(session.client) && state.user !== null ? session.client : null;
  // Offered to admins only. The backend refuses a student either way; this
  // only keeps a page that would fail out of their way.
  const admin = workspace !== null && state.user?.role === 'admin';
  // Only a backend that says whether a password is set has passwords to set.
  const passwords = workspace !== null && state.user?.has_password != null;
  const pages = workspace ? [ASK, ...STORED, ...(admin ? [LIBRARY, ...(digestsOn ? [DIGESTS] : []), ADMIN] : []), ...(passwords ? [ACCOUNT] : [])] : [ASK];

  const account = (
    <AccountBar
      user={state.user}
      items={pages}
      current={path}
      onSignOut={() => void session.signOut()}
      onNew={() => {
        setAsk((current) => ({ key: current.key + 1 }));
        navigate(PATHS.ask);
      }}
      recent={recent}
      openId={activeId}
      onOpenRecent={workspace ? (conversation) => void openRecent(workspace, conversation) : undefined}
    />
  );
  const onAsk = path === PATHS.ask || SIGN_IN_PATHS.includes(path);
  const page =
    workspace && path === PATHS.history
      ? 'history'
      : admin && path === PATHS.library
        ? 'library'
        : workspace && path === PATHS.schedule
          ? 'schedule'
        : admin && digestsOn && path === PATHS.digests
          ? 'digests'
        : admin && path === PATHS.admin
          ? 'admin'
          : passwords && path === PATHS.account
            ? 'account'
            : workspace && connectorCallbackName(path)
              ? 'callback'
              : null;

  return (
    <>
      {/* Kept in the page while another is shown, so a conversation and a
          question in flight survive a look elsewhere. */}
      <div hidden={!onAsk}>
        <App
          key={ask.key}
          client={session.client}
          account={account}
          resume={ask.resume}
          send={ask.send}
          onConversation={onConversation}
        />
      </div>

      {workspace && page === 'history' && (
        <PageFrame account={account}>
          <HistoryPage
            client={workspace}
            openId={activeId}
            onOpen={(conversation) => {
              setAsk((current) => ({ key: current.key + 1, resume: conversation }));
              navigate(PATHS.ask);
            }}
            onDeleted={(id) => {
              // The Ask page must not go on asking in a conversation that is gone.
              if (id === activeId) setAsk((current) => ({ key: current.key + 1 }));
              setRecentStamp((stamp) => stamp + 1);
            }}
          />
        </PageFrame>
      )}

      {workspace && admin && page === 'library' && (
        <PageFrame account={account}>
          <LibraryPage client={workspace} />
        </PageFrame>
      )}

      {workspace && page === 'schedule' && (
        <PageFrame account={account}>
          <SchedulePage
            client={workspace}
            onAsk={(question) => {
              // A new conversation, so the request does not land in the middle of another.
              setAsk((current) => ({ key: current.key + 1, send: question }));
              navigate(PATHS.ask);
            }}
          />
        </PageFrame>
      )}

      {workspace && page === 'digests' && (
        <PageFrame account={account}>
          <DigestsPage client={workspace} />
        </PageFrame>
      )}

      {workspace && page === 'admin' && (
        <PageFrame account={account}>
          <AdminPage client={workspace} />
        </PageFrame>
      )}

      {workspace && state.user && page === 'account' && (
        <PageFrame account={account}>
          <AccountPage client={workspace} user={state.user} viaLink={state.viaLink === true} onSet={session.passwordSet} />
        </PageFrame>
      )}
      {workspace && page === 'callback' && (
        <PageFrame account={account}>
          <ConnectorCallbackPage client={workspace} name={connectorCallbackName(path) ?? ''} search={window.location.search} />
        </PageFrame>
      )}

      {!onAsk && page === null && (
        <PageFrame account={account}>
          <main className="main">
            <section className="empty" aria-labelledby="missing-heading">
              <h2 id="missing-heading" className="empty__title">
                There is no page at this address
              </h2>
              <p className="empty__text">
                <Link to={PATHS.ask}>Go to the assistant</Link>
              </p>
            </section>
          </main>
        </PageFrame>
      )}
    </>
  );
}
