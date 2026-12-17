import { useEffect, useState } from 'react';
import { AssistantApiError, DIGEST_KINDS, type Digest, type DigestKind, type WorkspaceClient } from '../api/types';
import { errorCopy, formatWhen } from '../lib/format';

type DigestsClient = Pick<WorkspaceClient, 'listDigests'>;

export const DIGEST_LABELS: Record<DigestKind, string> = {
  standup: 'Stand-up',
  overdue: 'Overdue and due soon',
  weekly: 'Weekly summary',
  critical: 'This week’s critical tasks',
};

type View =
  | { status: 'loading' }
  | { status: 'ready'; digests: Digest[] }
  | { status: 'off' }
  | { status: 'failed'; title: string };

/** The draft itself: text as stored, line breaks kept. Never markup, and nothing in it is a link. */
function DraftText({ digest }: { digest: Digest }) {
  return <pre className="digest__text">{digest.text}</pre>;
}

/**
 * The drafts the scheduled jobs wrote, for an admin to read before anything
 * is sent anywhere. This page only shows them: it sends nothing and changes nothing.
 */
export function DigestsPage({ client }: { client: DigestsClient }) {
  const [kind, setKind] = useState<DigestKind>('standup');
  const [view, setView] = useState<View>({ status: 'loading' });
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    const stop = new AbortController();
    setView({ status: 'loading' });
    client
      .listDigests(kind, stop.signal)
      .then((digests) => {
        if (stop.signal.aborted) return;
        setView(digests === null ? { status: 'off' } : { status: 'ready', digests });
      })
      .catch((caught) => {
        if (stop.signal.aborted) return;
        setView({ status: 'failed', title: errorCopy(caught instanceof AssistantApiError ? caught.code : 'unknown').title });
      });
    return () => stop.abort();
  }, [client, kind, attempt]);

  const [newest, ...older] = view.status === 'ready' ? view.digests : [];

  return (
    <main className="main">
      <section className="listing digests" aria-labelledby="digests-heading">
        <h2 id="digests-heading" className="listing__title">
          Digests
        </h2>
        <p className="listing__intro">
          Drafts written by the scheduled jobs, for you to review. Nothing on this page sends anything: copy what you
          want to use and send it yourself.
        </p>

        <div className="filters" role="group" aria-label="Kind of draft">
          {DIGEST_KINDS.map((one) => (
            <button
              key={one}
              type="button"
              className="button button--quiet button--small"
              aria-pressed={kind === one}
              onClick={() => setKind(one)}
            >
              {DIGEST_LABELS[one]}
            </button>
          ))}
        </div>

        <div aria-live="polite">
          {view.status === 'loading' && <p className="listing__empty">Loading the drafts…</p>}

          {view.status === 'off' && <p className="listing__empty">Digests are switched off on this server.</p>}

          {view.status === 'failed' && (
            <div className="note note--error" role="alert">
              <h3 className="note__title">{view.title}</h3>
              <p>The drafts could not be loaded.</p>
              <button type="button" className="button button--primary button--small" onClick={() => setAttempt((n) => n + 1)}>
                Try again
              </button>
            </div>
          )}

          {view.status === 'ready' && !newest && (
            <p className="listing__empty">No drafts yet. The jobs run on weekday mornings and Friday afternoon.</p>
          )}
        </div>

        {newest && (
          <article className="digest" aria-labelledby={`digest-${newest.id}`}>
            <header className="digest__head">
              <span className="digest__tag">Draft</span>
              <h3 id={`digest-${newest.id}`} className="digest__title">
                {DIGEST_LABELS[newest.kind]}
              </h3>
              <time className="muted" dateTime={newest.created_at}>
                {formatWhen(newest.created_at)}
              </time>
            </header>
            <DraftText digest={newest} />
          </article>
        )}

        {older.length > 0 && (
          <>
            <h3 className="listing__sub">Earlier drafts</h3>
            <ul className="digests__older" aria-label="Earlier drafts">
              {older.map((digest) => (
                <li key={digest.id}>
                  <details className="digest digest--older">
                    <summary>
                      <span className="digest__tag">Draft</span>
                      <time dateTime={digest.created_at}>{formatWhen(digest.created_at)}</time>
                    </summary>
                    <DraftText digest={digest} />
                  </details>
                </li>
              ))}
            </ul>
          </>
        )}
      </section>
    </main>
  );
}
