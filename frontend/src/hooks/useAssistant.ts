import { useCallback, useEffect, useRef, useState } from 'react';
import { AssistantApiError, type AssistantAnswer, type AssistantClient } from '../api/types';

export interface Entry {
  id: number;
  question: string;
  answer: AssistantAnswer;
}

export type View =
  | { status: 'idle' }
  | { status: 'loading'; question: string }
  | { status: 'answered'; entry: Entry }
  | { status: 'failed'; question: string; error: AssistantApiError };

function toApiError(error: unknown): AssistantApiError {
  if (error instanceof AssistantApiError) return error;
  return new AssistantApiError('unknown', error instanceof Error ? error.message : '');
}

/**
 * One question at a time. Asking again, or cancelling, abandons the request
 * in flight. Answered questions are kept for this page visit only.
 */
export function useAssistant(client: AssistantClient) {
  const [view, setView] = useState<View>({ status: 'idle' });
  const [history, setHistory] = useState<Entry[]>([]);
  const inFlight = useRef<AbortController | null>(null);
  const nextId = useRef(1);

  const ask = useCallback(
    async (rawQuestion: string) => {
      const question = rawQuestion.trim();
      if (!question) return;

      inFlight.current?.abort();
      const controller = new AbortController();
      inFlight.current = controller;

      setView({ status: 'loading', question });

      try {
        const answer = await client.ask(question, { signal: controller.signal });
        if (controller.signal.aborted) return;

        const entry: Entry = { id: nextId.current++, question, answer };
        setHistory((entries) => [entry, ...entries]);
        setView({ status: 'answered', entry });
      } catch (error) {
        // Cancelled or replaced by a newer question: nothing to show.
        if (controller.signal.aborted) return;
        setView({ status: 'failed', question, error: toApiError(error) });
      } finally {
        if (inFlight.current === controller) inFlight.current = null;
      }
    },
    [client],
  );

  const cancel = useCallback(() => {
    inFlight.current?.abort();
    inFlight.current = null;
    setView((current) => (current.status === 'loading' ? { status: 'idle' } : current));
  }, []);

  const show = useCallback((entry: Entry) => {
    inFlight.current?.abort();
    inFlight.current = null;
    setView({ status: 'answered', entry });
  }, []);

  useEffect(() => () => inFlight.current?.abort(), []);

  return { view, history, ask, cancel, show };
}
