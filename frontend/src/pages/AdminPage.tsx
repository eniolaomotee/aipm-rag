import { AdminMetricsPanel } from './AdminMetrics';
import { type FormEvent, useCallback, useId, useState } from 'react';
import {
  AssistantApiError,
  looksLikeEmail,
  type AdminFeedback,
  type Invite,
  type Rating,
  type WorkspaceClient,
} from '../api/types';
import { ListFoot } from '../components/ListStates';
import { usePaged } from '../hooks/usePaged';
import { errorCopy, EVIDENCE_LABELS, formatWhen, plural } from '../lib/format';

function toApiError(error: unknown): AssistantApiError {
  if (error instanceof AssistantApiError) return error;
  return new AssistantApiError('unknown', error instanceof Error ? error.message : '');
}

// --- Invites ---------------------------------------------------------------

type InviteOutcome =
  | { status: 'idle' }
  | { status: 'saving' }
  | { status: 'invited'; email: string }
  | { status: 'failed'; error: AssistantApiError };

function InviteForm({ client, onInvited }: { client: WorkspaceClient; onInvited: (invite: Invite) => void }) {
  const fieldId = useId();
  const helpId = useId();
  const [email, setEmail] = useState('');
  const [touched, setTouched] = useState(false);
  const [outcome, setOutcome] = useState<InviteOutcome>({ status: 'idle' });
  const valid = looksLikeEmail(email);

  async function submit(event: FormEvent) {
    event.preventDefault();
    setTouched(true);
    if (!valid || outcome.status === 'saving') return;

    setOutcome({ status: 'saving' });
    try {
      const invite = await client.createInvite(email);
      onInvited(invite);
      setEmail('');
      setTouched(false);
      setOutcome({ status: 'invited', email: invite.email });
    } catch (error) {
      setOutcome({ status: 'failed', error: toApiError(error) });
    }
  }

  return (
    <form className="invite-form" onSubmit={(event) => void submit(event)} noValidate>
      <label className="composer__label" htmlFor={fieldId}>
        Invite an email address
      </label>
      <div className="invite-form__row">
        <input
          id={fieldId}
          className="sign-in__field"
          type="email"
          autoComplete="off"
          inputMode="email"
          value={email}
          aria-describedby={helpId}
          aria-invalid={(touched && !valid) || undefined}
          onChange={(event) => {
            setEmail(event.target.value);
            if (outcome.status !== 'saving') setOutcome({ status: 'idle' });
          }}
        />
        <button type="submit" className="button button--primary" disabled={outcome.status === 'saving'}>
          {outcome.status === 'saving' ? 'Inviting…' : 'Invite'}
        </button>
      </div>

      <p id={helpId} className={touched && !valid ? 'composer__help composer__help--error' : 'composer__help'}>
        {touched && !valid
          ? 'Enter an email address, such as name@example.edu.'
          : 'No email is sent by inviting. Inviting a blocked address lets it sign in again.'}
      </p>

      <p role="status" className="muted">
        {outcome.status === 'invited' && `${outcome.email} can now sign in.`}
      </p>

      {outcome.status === 'failed' && (
        <p className="row__problem" role="alert">
          {outcome.error.code === 'invite_exists'
            ? 'That address is already invited. Nothing was changed.'
            : `The invite was not saved: ${errorCopy(outcome.error.code).title.toLowerCase()}.`}
        </p>
      )}
    </form>
  );
}

function Invites({ client }: { client: WorkspaceClient }) {
  const fetchPage = useCallback(
    (options: Parameters<WorkspaceClient['listInvites']>[0]) => client.listInvites(options),
    [client],
  );
  const list = usePaged(fetchPage);
  const [confirming, setConfirming] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [problem, setProblem] = useState<{
    id: string;
    error: AssistantApiError;
  } | null>(null);

  async function revoke(invite: Invite) {
    setBusy(invite.id);
    setProblem(null);

    try {
      await client.revokeInvite(invite.id);
      // The backend sets the time; until the list is fetched again, now is close enough to show.
      const at = new Date().toISOString();
      list.setItems((items) =>
        items.map((item) => (item.id === invite.id ? { ...item, revoked_at: item.revoked_at ?? at } : item)),
      );
    } catch (error) {
      setProblem({ id: invite.id, error: toApiError(error) });
    }

    setBusy(null);
    setConfirming(null);
  }

  return (
    <section className="listing" aria-labelledby="invites-heading">
      <h2 id="invites-heading" className="listing__title">
        Who can sign in
      </h2>
      <p className="listing__intro">
        Revoking an invite blocks that address: it is signed out at once and gets no more links until it is invited
        again. Its conversations are kept. Whether an address needs an invite to sign in at all is set on the server;
        this list shows only addresses that have one, not everyone who has signed in.
      </p>

      <InviteForm client={client} onInvited={(invite) => list.setItems((items) => [invite, ...items])} />

      {list.status === 'ready' && list.items.length === 0 && (
        <p className="listing__empty">Nobody has been invited yet.</p>
      )}

      {list.items.length > 0 && (
        <ul className="listing__items" aria-label="Invites">
          {list.items.map((invite) => {
            const revoked = invite.revoked_at !== null;

            return (
              <li key={invite.id} className={revoked ? 'row row--revoked' : 'row'}>
                <div className="row__main">
                  <h3 className="row__title">
                    {invite.email}
                    {invite.role === 'admin' && <span className="row__tag"> · admin</span>}
                  </h3>
                  <p className="muted">
                    Invited <time dateTime={invite.created_at}>{formatWhen(invite.created_at)}</time> ·{' '}
                    {invite.last_sign_in_at ? (
                      <>
                        last signed in{' '}
                        <time dateTime={invite.last_sign_in_at}>{formatWhen(invite.last_sign_in_at)}</time>
                      </>
                    ) : (
                      'has not signed in yet'
                    )}
                  </p>
                  {revoked && (
                    <p className="row__status">
                      Blocked since <time dateTime={invite.revoked_at!}>{formatWhen(invite.revoked_at!)}</time>. This
                      address cannot sign in until it is invited again.
                    </p>
                  )}
                  {problem?.id === invite.id && (
                    <p className="row__problem" role="alert">
                      The invite was not revoked: {errorCopy(problem.error.code).title.toLowerCase()}.
                    </p>
                  )}
                </div>

                {!revoked && (
                  <div className="row__actions">
                    {confirming === invite.id ? (
                      <>
                        <span className="row__confirm" role="status">
                          Sign them out and block?
                        </span>
                        <button
                          type="button"
                          className="button button--danger button--small"
                          disabled={busy !== null}
                          onClick={() => void revoke(invite)}
                          aria-label={`Yes, revoke ${invite.email}`}
                        >
                          {busy === invite.id ? 'Revoking…' : 'Yes, revoke'}
                        </button>
                        <button
                          type="button"
                          className="button button--quiet button--small"
                          disabled={busy !== null}
                          onClick={() => setConfirming(null)}
                        >
                          Keep it
                        </button>
                      </>
                    ) : (
                      <button
                        type="button"
                        className="button button--quiet button--small"
                        disabled={busy !== null}
                        onClick={() => {
                          setProblem(null);
                          setConfirming(invite.id);
                        }}
                        aria-label={`Revoke ${invite.email}`}
                      >
                        Revoke
                      </button>
                    )}
                  </div>
                )}
              </li>
            );
          })}
        </ul>
      )}

      <ListFoot list={list} what="The invites" />
    </section>
  );
}

// --- Feedback --------------------------------------------------------------

const RATING_FILTERS: Array<[Rating | null, string]> = [
  [null, 'All ratings'],
  ['down', 'Not helpful'],
  ['up', 'Helpful'],
];

function FeedbackEntry({ entry }: { entry: AdminFeedback }) {
  const { answer } = entry;
  const rewritten = entry.retrieval_query.trim() !== entry.question.trim();

  return (
    <li className="row row--feedback">
      <div className="row__main">
        <p className={entry.rating === 'down' ? 'verdict verdict--down' : 'verdict verdict--up'}>
          {entry.rating === 'down' ? 'Not helpful' : 'Helpful'}
          <span className="muted">
            {' '}
            · <time dateTime={entry.created_at}>{formatWhen(entry.created_at)}</time>
          </span>
        </p>

        <h3 className="row__title">{entry.question}</h3>
        {rewritten && (
          <p className="muted">
            Searched for: <q>{entry.retrieval_query}</q>
          </p>
        )}

        {entry.reason ? (
          <blockquote className="reason">{entry.reason}</blockquote>
        ) : (
          <p className="muted">No reason was given.</p>
        )}

        <details className="details">
          <summary>The answer that was rated</summary>
          <p>
            <strong>{EVIDENCE_LABELS[answer.evidence_level]}.</strong>
          </p>
          <p className="feedback__answer">{answer.answer}</p>
          {answer.limitation && <p>Not covered by the documents: {answer.limitation}</p>}
          {answer.sources.length > 0 ? (
            <>
              <p>{plural(answer.sources.length, 'source', 'sources')}:</p>
              <ul className="feedback__sources">
                {answer.sources.map((source) => (
                  <li key={source.chunk_id}>
                    {source.document_title}
                    {typeof source.page === 'number' ? `, page/sheet ${source.page}` : ''} (chunk {source.chunk_id})
                  </li>
                ))}
              </ul>
            </>
          ) : (
            <p>No sources were cited.</p>
          )}
        </details>
      </div>
    </li>
  );
}

function FeedbackList({ client }: { client: WorkspaceClient }) {
  const [rating, setRating] = useState<Rating | null>(null);
  const fetchPage = useCallback(
    (options: Parameters<WorkspaceClient['listAdminFeedback']>[0]) =>
      client.listAdminFeedback({ ...options, rating: rating ?? undefined }),
    [client, rating],
  );
  const list = usePaged(fetchPage);

  return (
    <section className="listing" aria-labelledby="feedback-heading">
      <h2 id="feedback-heading" className="listing__title">
        What people said about answers
      </h2>
      <p className="listing__intro">
        Each rating is shown with the question and the answer it is about, newest first. It does not say who gave it. A
        rating disappears from here when its conversation is deleted.
      </p>

      <div className="filters" role="group" aria-label="Show">
        {RATING_FILTERS.map(([value, label]) => (
          <button
            key={label}
            type="button"
            className="button button--quiet button--small"
            aria-pressed={rating === value}
            onClick={() => setRating(value)}
          >
            {label}
          </button>
        ))}
      </div>

      {list.status === 'ready' && list.items.length === 0 && (
        <p className="listing__empty">
          {rating ? 'No answer has been given this rating.' : 'No answer has been rated yet.'}
        </p>
      )}

      {list.items.length > 0 && (
        <ul className="listing__items" aria-label="Ratings">
          {list.items.map((entry) => (
            <FeedbackEntry key={entry.id} entry={entry} />
          ))}
        </ul>
      )}

      <ListFoot list={list} what="The ratings" />
    </section>
  );
}

/** For admins: who may sign in, and what people have said about answers. */
export function AdminPage({ client }: { client: WorkspaceClient }) {
  return (
    <main className="main">
      <AdminMetricsPanel client={client} />
      <Invites client={client} />
      <FeedbackList client={client} />
    </main>
  );
}
