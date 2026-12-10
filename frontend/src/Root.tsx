import { useCallback, useEffect, useState } from 'react';
import type { AssistantClient, ConversationDetail, WorkspaceClient } from './api/types';
import { App } from './App';
import { AccountBar, type NavItem } from './components/AccountBar';
import { PageFrame } from './components/PageFrame';
import { isWorkspace } from './hooks/useAssistant';
import { useSession } from './hooks/useSession';
import { errorCopy } from './lib/format';
import { AdminPage } from './pages/AdminPage';
import { HistoryPage } from './pages/HistoryPage';
import { LibraryPage } from './pages/LibraryPage';
import { SignInPage } from './pages/SignInPage';
import { Link, navigate, PATHS, usePath } from './router';

const ADMIN: NavItem = { to: PATHS.admin, label: 'Admin' };
const ASK: NavItem = { to: PATHS.ask, label: 'Ask' };
/** The pages that need what only a backend with stored data offers. */
const STORED: NavItem[] = [
  { to: PATHS.history, label: 'History' },
  { to: PATHS.library, label: 'Library' },
];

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
  const [ask, setAsk] = useState<{ key: number; resume?: ConversationDetail }>({ key: 0 });
  const [activeId, setActiveId] = useState<string | null>(null);
  const onConversation = useCallback((id: string | null) => setActiveId(id), []);

  // The address follows the state: nobody stays on the sign-in page once
  // signed in, and a spent link's token does not stay in the address bar
  // or the history.
  useEffect(() => {
    const onSignIn = SIGN_IN_PATHS.includes(path);

    if (state.status === 'signed_in' && onSignIn) navigate(PATHS.ask, { replace: true });
    if (state.status === 'signed_out' && (!onSignIn || window.location.hash)) navigate(PATHS.signIn, { replace: true });
  }, [state.status, path]);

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
    return <SignInPage client={client as WorkspaceClient} reason={state.reason} />;
  }

  // A named user means a backend that stores things for them.
  const workspace = isWorkspace(session.client) && state.user !== null ? session.client : null;
  // Offered to admins only. The backend refuses a student either way; this
  // only keeps a page that would fail out of their way.
  const admin = workspace !== null && state.user?.role === 'admin';
  const pages = workspace ? [ASK, ...STORED, ...(admin ? [ADMIN] : [])] : [ASK];

  const account = (
    <AccountBar user={state.user} items={pages} current={path} onSignOut={() => void session.signOut()} />
  );
  const onAsk = path === PATHS.ask || SIGN_IN_PATHS.includes(path);
  const page =
    workspace && path === PATHS.history
      ? 'history'
      : workspace && path === PATHS.library
        ? 'library'
        : admin && path === PATHS.admin
          ? 'admin'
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
            }}
          />
        </PageFrame>
      )}

      {workspace && page === 'library' && (
        <PageFrame account={account}>
          <LibraryPage client={workspace} />
        </PageFrame>
      )}

      {workspace && page === 'admin' && (
        <PageFrame account={account}>
          <AdminPage client={workspace} />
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
