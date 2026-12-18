import { useCallback, useId, useMemo, useState } from 'react';
import { AssistantApiError, type Conversation, type ConversationDetail, type WorkspaceClient } from '../api/types';
import { Icon } from '../components/Icon';
import { ListFoot } from '../components/ListStates';
import { usePaged } from '../hooks/usePaged';
import { errorCopy, formatWhen, plural, whenGroup } from '../lib/format';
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

/** Conversations under the day or month each was last used, keeping the order they came in. */
function grouped(conversations: Conversation[]): { label: string; items: Conversation[] }[] {
  const now = new Date();
  const groups: { label: string; items: Conversation[] }[] = [];

  for (const conversation of conversations) {
    const label = whenGroup(conversation.updated_at, now);
    const last = groups[groups.length - 1];
    if (last?.label === label) last.items.push(conversation);
    else groups.push({ label, items: [conversation] });
  }

  return groups;
}

/**
 * The user's stored conversations, most recently used first, under the day
 * each was last used. Pressing one opens it on the Ask page, to read or to
 * carry on; each can be deleted for good, after being asked twice.
 */
export function HistoryPage({ client, openId, onOpen, onDeleted }: HistoryPageProps) {
  const fetchPage = useCallback((options: Parameters<WorkspaceClient['listConversations']>[0]) => client.listConversations(options), [client]);
  const list = usePaged(fetchPage);
  const searchId = useId();
  const [query, setQuery] = useState('');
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

  const wanted = query.trim().toLowerCase();
  const shown = useMemo(
    () => (wanted ? list.items.filter((item) => titleOf(item).toLowerCase().includes(wanted)) : list.items),
    [list.items, wanted],
  );
  const groups = useMemo(() => grouped(shown), [shown]);
  const empty = list.status === 'ready' && list.items.length === 0;

  return (
    <main className="main">
      <section className="listing chats" aria-labelledby="history-page-heading">
        <header className="chats__head">
          <div>
            <h2 id="history-page-heading" className="listing__title">
              Your conversations
            </h2>
            <p className="listing__intro">Only you can see these. Deleting one removes it for good.</p>
          </div>

          {list.items.length > 0 && (
            <div className="chats__search">
              <label htmlFor={searchId} className="visually-hidden">
                Search your conversations
              </label>
              <Icon name="search" />
              <input
                id={searchId}
                type="search"
                value={query}
                placeholder="Search"
                autoComplete="off"
                onChange={(event) => setQuery(event.target.value)}
              />
            </div>
          )}
        </header>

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

        {wanted && shown.length === 0 && (
          <p className="listing__empty" role="status">
            No conversation matches “{query.trim()}”.
            {list.hasMore && ' Only the ones loaded so far were searched.'}
          </p>
        )}

        {shown.length > 0 && (
          <section className="chats__groups" aria-label="Conversations">
            {groups.map((group) => (
              <div key={group.label} className="chats__group">
                <h3 className="chats__when">{group.label}</h3>
                <ul className="chats__list">
                  {group.items.map((conversation) => {
                    const title = titleOf(conversation);
                    const questions = Math.floor(conversation.message_count / 2);
                    const mine = busy?.id === conversation.id;
                    const isOpen = conversation.id === openId;

                    return (
                      <li key={conversation.id} className={isOpen ? 'chat chat--open' : 'chat'}>
                        <div className="chat__main">
                          <h4 className="chat__title">
                            {/* The button covers the whole row, so anywhere on it opens the conversation. */}
                            <button
                              type="button"
                              className="chat__open"
                              disabled={busy !== null || questions === 0}
                              onClick={() => void open(conversation)}
                              aria-label={`Open “${title}”`}
                            >
                              {title}
                            </button>
                          </h4>
                          <p className="chat__meta">
                            {mine && busy?.doing === 'opening' ? (
                              'Opening…'
                            ) : (
                              <>
                                {plural(questions, 'question', 'questions')} ·{' '}
                                <time dateTime={conversation.updated_at}>{formatWhen(conversation.updated_at)}</time>
                                {isOpen && <span className="chat__tag"> · open on the Ask page</span>}
                              </>
                            )}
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

                        <div className="chat__actions">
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
                            <button
                              type="button"
                              className="chat__delete"
                              disabled={busy !== null}
                              onClick={() => {
                                setProblem(null);
                                setConfirming(conversation.id);
                              }}
                              aria-label={`Delete “${title}”`}
                            >
                              <Icon name="trash" />
                            </button>
                          )}
                        </div>
                      </li>
                    );
                  })}
                </ul>
              </div>
            ))}
          </section>
        )}

        <ListFoot list={list} what="Your conversations" />
      </section>
    </main>
  );
}
