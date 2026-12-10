import { useEffect, useState } from 'react';
import type { AssistantClient, WorkspaceClient } from './api/types';
import { App } from './App';
import { AccountBar, type NavItem } from './components/AccountBar';
import { PageFrame } from './components/PageFrame';
import { useSession } from './hooks/useSession';
import { errorCopy } from './lib/format';
import { SignInPage } from './pages/SignInPage';
import { Link, navigate, PATHS, usePath } from './router';

/** The pages a signed-in user can go to. */
const PAGES: NavItem[] = [{ to: PATHS.ask, label: 'Ask' }];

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

  const account = (
    <AccountBar user={state.user} items={PAGES} current={path} onSignOut={() => void session.signOut()} />
  );
  const known = path === PATHS.ask || SIGN_IN_PATHS.includes(path);

  return (
    <>
      {/* Kept in the page while another is shown, so a conversation and a
          question in flight survive a look elsewhere. */}
      <div hidden={!known}>
        <App client={session.client} account={account} />
      </div>

      {!known && (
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
