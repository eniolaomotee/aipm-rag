import type { AssistantApiError } from '../api/types';
import type { Paged } from '../hooks/usePaged';
import { errorCopy } from '../lib/format';

/** A list could not be fetched. This is never shown as "the list is empty". */
export function ListError({ error, what, onRetry }: { error: AssistantApiError; what: string; onRetry: () => void }) {
  return (
    <div className="note note--error" role="alert">
      <h3 className="note__title">{what} couldn’t be loaded</h3>
      <p>{errorCopy(error.code).title}. This says nothing about what is stored.</p>
      <button type="button" className="button button--primary" onClick={onRetry}>
        Try again
      </button>
    </div>
  );
}

/** The foot of a paged list: what is being fetched, what failed, and the way to more. */
export function ListFoot<T>({ list, what }: { list: Paged<T>; what: string }) {
  if (list.status === 'loading') {
    return (
      <p className="loading__text" role="status">
        Loading…
      </p>
    );
  }

  return (
    <>
      {list.status === 'failed' && list.error && (
        <ListError error={list.error} what={what} onRetry={list.items.length > 0 ? list.loadMore : list.reload} />
      )}
      {list.status !== 'failed' && list.hasMore && (
        <button type="button" className="button button--quiet" onClick={list.loadMore} disabled={list.status === 'more'}>
          {list.status === 'more' ? 'Loading…' : 'Show more'}
        </button>
      )}
    </>
  );
}
