import { useCallback, useState } from 'react';
import { AssistantApiError, type Conversation, type ConversationDetail, type WorkspaceClient } from '../api/types';
import { ListFoot } from '../components/ListStates';
import { usePaged } from '../hooks/usePaged';
import { errorCopy, formatWhen, plural } from '../lib/format';
import { Link, PATHS } from '../router';

interface HistoryPageProps {
  client: WorkspaceClient;
  /** The conversation open on the Ask page, if it is a stored one. */
  openId: string | null;
  /** Show a stored conversation on the Ask page. */
  onOpen: (conversation: ConversationDetail) => void;
  /** A conversation has been deleted. */
  onDeleted: (id: string) => void;
}

type Busy = { id: string; doing: 'opening' | 'deleting' } | null;

function toApiError(error: unknown): AssistantApiError {
  if (error instanceof AssistantApiError) return error;
  return new AssistantApiError('unknown', error instanceof Error ? error.message : '');
}

/** A conversation with no title has no question yet; say so rather than show nothing. */
function titleOf(conversation: Conversation): string {
  return conversation.title?.trim() || 'Conversation without a question';
}

/**
 * The user's stored conversations, most recently used first. One can be
 * opened again on the Ask page, to read or to carry on, or deleted for good.
 */
export function HistoryPage({ client, openId, onOpen, onDeleted }: HistoryPageProps) {
  const fetchPage = useCallback((options: Parameters<WorkspaceClient['listConversations']>[0]) => client.listConversations(options), [client]);
  const list = usePaged(fetchPage);
  const [busy, setBusy] = useState<Busy>(null);
  const [confirming, setConfirming] = useState<string | null>(null);
  const [problem, setProblem] = useState<{ id: string; error: AssistantApiError; doing: 'open' | 'delete' } | null>(null);

  async function open(conversation: Conversation) {
    setBusy({ id: conversation.id, doing: 'opening' });
    setProblem(null);

    try {
      onOpen(await client.getConversation(conversation.id));
    } catch (error) {
      const failure = toApiError(error);
      // Deleted meanwhile, from another tab or device: it is no longer in the list either.
      if (failure.code === 'not_found') list.setItems((items) => items.filter((item) => item.id !== conversation.id));
      setProblem({ id: conversation.id, error: failure, doing: 'open' });
      setBusy(null);
    }
  }

  async function remove(conversation: Conversation) {
    setBusy({ id: conversation.id, doing: 'deleting' });
    setProblem(null);

    try {
      await client.deleteConversation(conversation.id);
    } catch (error) {
      const failure = toApiError(error);
      // Already gone is what was asked for.
      if (failure.code !== 'not_found') {
        setProblem({ id: conversation.id, error: failure, doing: 'delete' });
        setBusy(null);
        setConfirming(null);
        return;
      }
    }

    list.setItems((items) => items.filter((item) => item.id !== conversation.id));
    onDeleted(conversation.id);
    setBusy(null);
    setConfirming(null);
  }

  const empty = list.status === 'ready' && list.items.length === 0;

  return (
    <main className="main">
      <section className="listing" aria-labelledby="history-page-heading">
        <h2 id="history-page-heading" className="listing__title">
          Your conversations
        </h2>
        <p className="listing__intro">
          Every question you ask is kept with its answer and sources, as it was given at the time. Only you can see
          your conversations. Deleting one removes it for good, with any ratings you gave in it.
        </p>

        {empty && (
          <p className="listing__empty">
            Nothing here yet. <Link to={PATHS.ask}>Ask a question</Link> and it will be kept here.
          </p>
        )}

        {/* A problem with a conversation that is no longer listed still has to be said. */}
        {problem && !list.items.some((item) => item.id === problem.id) && (
          <div className="note note--error" role="alert">
            <p>That conversation is no longer there. It may have been deleted elsewhere.</p>
          </div>
        )}

        {list.items.length > 0 && (
          <ul className="listing__items" aria-label="Conversations">
            {list.items.map((conversation) => {
              const title = titleOf(conversation);
              const questions = Math.floor(conversation.message_count / 2);
              const mine = busy?.id === conversation.id;

              return (
                <li key={conversation.id} className="row">
                  <div className="row__main">
                    <h3 className="row__title">
                      {title}
                      {conversation.id === openId && <span className="row__tag"> · open on the Ask page</span>}
                    </h3>
                    <p className="muted">
                      {plural(questions, 'question', 'questions')} · last used{' '}
                      <time dateTime={conversation.updated_at}>{formatWhen(conversation.updated_at)}</time>
                    </p>

                    {problem?.id === conversation.id && (
                      <p className="row__problem" role="alert">
                        {problem.doing === 'open' ? 'It could not be opened' : 'It was not deleted'}:{' '}
                        {problem.error.code === 'question_in_progress'
                          ? 'a question in it is still being answered. Try again when it has finished.'
                          : `${errorCopy(problem.error.code).title.toLowerCase()}.`}
                      </p>
                    )}
                  </div>

                  <div className="row__actions">
                    {confirming === conversation.id ? (
                      <>
                        <span className="row__confirm" role="status">
                          Delete for good?
                        </span>
                        <button
                          type="button"
                          className="button button--danger button--small"
                          disabled={busy !== null}
                          onClick={() => void remove(conversation)}
                          aria-label={`Yes, delete “${title}”`}
                        >
                          {mine && busy?.doing === 'deleting' ? 'Deleting…' : 'Yes, delete'}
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
                      <>
                        <button
                          type="button"
                          className="button button--quiet button--small"
                          disabled={busy !== null || questions === 0}
                          onClick={() => void open(conversation)}
                          aria-label={`Open “${title}”`}
                        >
                          {mine && busy?.doing === 'opening' ? 'Opening…' : 'Open'}
                        </button>
                        <button
                          type="button"
                          className="button button--quiet button--small"
                          disabled={busy !== null}
                          onClick={() => {
                            setProblem(null);
                            setConfirming(conversation.id);
                          }}
                          aria-label={`Delete “${title}”`}
                        >
                          Delete
                        </button>
                      </>
                    )}
                  </div>
                </li>
              );
            })}
          </ul>
        )}

        <ListFoot list={list} what="Your conversations" />
      </section>
    </main>
  );
}
