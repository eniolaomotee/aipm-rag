import { useCallback, useEffect, useRef, useState } from 'react';
import { AssistantApiError, type Page, type PageOptions } from '../api/types';

function toApiError(error: unknown): AssistantApiError {
  if (error instanceof AssistantApiError) return error;
  return new AssistantApiError('unknown', error instanceof Error ? error.message : '');
}

export interface Paged<T> {
  items: T[];
  /** "loading": the first page. "more": a later one, with the earlier ones still shown. */
  status: 'loading' | 'more' | 'ready' | 'failed';
  error: AssistantApiError | null;
  /** Whether the backend has said there is more to fetch. */
  hasMore: boolean;
  loadMore: () => void;
  /** Start again from the first page. */
  reload: () => void;
  /** Change the list in place after something was done to one of its items. */
  setItems: (update: (items: T[]) => T[]) => void;
}

/**
 * A list fetched a page at a time. `fetchPage` must keep its identity while
 * what is being listed stays the same (wrap it in useCallback); when it
 * changes, the list starts again.
 */
export function usePaged<T>(fetchPage: (options: PageOptions) => Promise<Page<T>>): Paged<T> {
  const [items, setItems] = useState<T[]>([]);
  const [status, setStatus] = useState<Paged<T>['status']>('loading');
  const [error, setError] = useState<AssistantApiError | null>(null);
  const [cursor, setCursor] = useState<string | null>(null);
  const request = useRef<AbortController | null>(null);

  const load = useCallback(
    async (from: string | null) => {
      request.current?.abort();
      const controller = new AbortController();
      request.current = controller;

      setStatus(from === null ? 'loading' : 'more');
      setError(null);

      try {
        const page = await fetchPage({ cursor: from ?? undefined, signal: controller.signal });
        if (controller.signal.aborted) return;

        setItems((current) => (from === null ? page.items : [...current, ...page.items]));
        setCursor(page.nextCursor);
        setStatus('ready');
      } catch (caught) {
        if (controller.signal.aborted) return;
        // What was already listed stays; only the page asked for is missing.
        setError(toApiError(caught));
        setStatus('failed');
      }
    },
    [fetchPage],
  );

  useEffect(() => {
    setItems([]);
    setCursor(null);
    void load(null);
    return () => request.current?.abort();
  }, [load]);

  return {
    items,
    status,
    error,
    hasMore: cursor !== null,
    loadMore: () => void load(cursor),
    reload: () => void load(null),
    setItems: (update) => setItems(update),
  };
}
