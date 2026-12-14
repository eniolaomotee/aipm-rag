import { useCallback, useEffect, useRef, useState } from 'react';
import {
  AssistantApiError,
  type AssistantAnswer,
  type AssistantClient,
  type ConversationDetail,
  type Feedback,
  type Progress,
  type Rating,
  type Workflow,
  type WorkflowState,
  type WorkspaceClient,
} from '../api/types';

export interface Entry {
  id: number;
  question: string;
  answer: AssistantAnswer;
  /** This user's rating of the answer, when it was stored and has been rated. */
  feedback: Feedback | null;
}

export type View =
  | { status: 'idle' }
  /** `progress` is the last thing the backend reported, or null when it has reported nothing. */
  | { status: 'loading'; question: string; progress: Progress | null }
  | { status: 'answered'; entry: Entry }
  | { status: 'failed'; question: string; error: AssistantApiError };

/** What became of an attempt to rate an answer. */
export type RatingState = { status: 'idle' } | { status: 'saving' } | { status: 'failed'; error: AssistantApiError };

function toApiError(error: unknown): AssistantApiError {
  if (error instanceof AssistantApiError) return error;
  return new AssistantApiError('unknown', error instanceof Error ? error.message : '');
}

/** Whether the client offers conversations, feedback and progress as well as answers. */
export function isWorkspace(client: AssistantClient): client is WorkspaceClient {
  return typeof (client as Partial<WorkspaceClient>).createConversation === 'function';
}

/**
 * A backend that has not built conversations answers their route with 404
 * or 405. That is not a failure of this question: it is asked on its own.
 */
function saysNoConversations(error: AssistantApiError): boolean {
  return error.code !== 'not_found' && (error.status === 404 || error.status === 405);
}

/**
 * One question at a time. Asking again, or cancelling, abandons the request
 * in flight.
 *
 * With a client that offers conversations, the questions of a visit are the
 * turns of one conversation, created when the first is asked, so a follow-up
 * is understood in the light of what came before. `followUps` says whether
 * that is so; without it each question is answered on its own and the
 * answers are kept for this page visit only.
 */
/**
 * The turns of a stored conversation, newest first: each question with the
 * answer that followed it. A message without its pair is left out.
 */
export function entriesOf(conversation: ConversationDetail): Entry[] {
  const entries: Entry[] = [];

  conversation.messages.forEach((message, index) => {
    const question = conversation.messages[index - 1];
    if (message.role !== 'assistant' || !message.answer || question?.role !== 'user') return;

    entries.unshift({
      id: entries.length + 1,
      question: question.content,
      // An answer stored before follow-ups carried their own identifiers still has a message to rate.
      answer: { ...message.answer, message_id: message.answer.message_id ?? message.id },
      feedback: message.feedback,
    });
  });

  return entries;
}

/**
 * `resume` is a stored conversation to carry on with: its turns are shown,
 * newest in view, and the next question is a follow-up in it. It is read
 * once, when the hook is first used.
 */
export function useAssistant(client: AssistantClient, resume?: ConversationDetail) {
  const [initial] = useState(() => (resume ? entriesOf(resume) : []));
  const [view, setView] = useState<View>(() => (initial.length > 0 ? { status: 'answered', entry: initial[0] } : { status: 'idle' }));
  const [history, setHistory] = useState<Entry[]>(initial);
  /** The stored conversation the questions belong to. Null before the first, and without follow-ups. */
  const [activeId, setActiveId] = useState<string | null>(resume?.id ?? null);
  const [rating, setRating] = useState<RatingState>({ status: 'idle' });
  const [followUps, setFollowUps] = useState(() => isWorkspace(client));

  const inFlight = useRef<AbortController | null>(null);
  const nextId = useRef(initial.length + 1);
  const conversationId = useRef<string | null>(resume?.id ?? null);
  const noConversations = useRef(false);
  /**
   * The guided workflow in progress in this conversation, or null. A reopened
   * conversation says where it stands; after that each answer does.
   */
  const [workflow, setWorkflow] = useState<WorkflowState | null>(resume?.workflow ?? null);
  const [leaveError, setLeaveError] = useState<AssistantApiError | null>(null);
  /** Rises with every question asked, so that a slow "leave" can tell the conversation has moved on. */
  const turn = useRef(0);

  const ask = useCallback(
    async (rawQuestion: string, start?: Workflow) => {
      const question = rawQuestion.trim();
      if (!question) return;

      inFlight.current?.abort();
      const controller = new AbortController();
      inFlight.current = controller;
      const { signal } = controller;

      setView({ status: 'loading', question, progress: null });
      setRating({ status: 'idle' });
      turn.current += 1;
      setLeaveError(null);
      try {
        let answer: AssistantAnswer;

        if (isWorkspace(client)) {
          // The conversation is created with its first question, not before:
          // opening the page stores nothing.
          if (conversationId.current === null && !noConversations.current) {
            try {
              conversationId.current = (await client.createConversation(undefined, signal)).id;
              setActiveId(conversationId.current);
            } catch (error) {
              if (signal.aborted) return;
              if (!saysNoConversations(toApiError(error))) throw error;
              noConversations.current = true;
              setFollowUps(false);
            }
          }

          answer = await client.ask(question, {
            signal,
            conversationId: conversationId.current ?? undefined,
            // A workflow lives in a conversation: without one it cannot be started, and the starter is just asked.
            workflow: start && conversationId.current !== null ? start.name : undefined,
            onProgress: (progress) => {
              if (!signal.aborted) setView({ status: 'loading', question, progress });
            },
          });
        } else {
          answer = await client.ask(question, { signal });
        }

        if (signal.aborted) return;

        // Every answer given during a workflow says where it stands; any other answer means there is none.
        setWorkflow(answer.workflow && !answer.workflow.done ? answer.workflow : null);
        const entry: Entry = { id: nextId.current++, question, answer, feedback: null };
        setHistory((entries) => [entry, ...entries]);
        setView({ status: 'answered', entry });
      } catch (error) {
        // Cancelled or replaced by a newer question: nothing to show.
        if (signal.aborted) return;

        const failure = toApiError(error);
        // The conversation has gone (deleted elsewhere). The next question starts another.
        if (failure.code === 'not_found') {
          conversationId.current = null;
          setActiveId(null);
          setWorkflow(null);
        }
        setView({ status: 'failed', question, error: failure });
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
    setRating({ status: 'idle' });
    setView({ status: 'answered', entry });
  }, []);

  /** Leave the conversation. It stays stored; the next question starts a new one. */
  const startOver = useCallback(() => {
    inFlight.current?.abort();
    inFlight.current = null;
    conversationId.current = null;
    setActiveId(null);
    setWorkflow(null);
    setHistory([]);
    setRating({ status: 'idle' });
    setView({ status: 'idle' });
  }, []);

  /**
   * Rate a stored answer, replace its rating, or remove it (`rating` null).
   * A reason left out clears an earlier one, as the backend does.
   */
  const rate = useCallback(
    async (entry: Entry, next: Rating | null, reason?: string) => {
      const messageId = entry.answer.message_id;
      if (!isWorkspace(client) || !messageId) return;

      setRating({ status: 'saving' });

      try {
        const feedback =
          next === null
            ? (await client.clearFeedback(messageId), null)
            : await client.setFeedback(messageId, next, reason?.trim() || undefined);

        const rated = (candidate: Entry): Entry => (candidate.id === entry.id ? { ...candidate, feedback } : candidate);
        setHistory((entries) => entries.map(rated));
        setView((current) => (current.status === 'answered' ? { status: 'answered', entry: rated(current.entry) } : current));
        setRating({ status: 'idle' });
      } catch (error) {
        setRating({ status: 'failed', error: toApiError(error) });
      }
    },
    [client],
  );

  /**
   * Leave the workflow in progress. The strip goes at once. If the request
   * fails, the conversation is asked where it stands: a request that timed
   * out may still have been carried out. Only if the workflow is still in
   * progress does the strip come back, with the reason, since the next
   * message would then be read as a reply.
   */
  const leaveWorkflow = useCallback(async () => {
    const id = conversationId.current;
    const was = workflow;
    if (!isWorkspace(client) || id === null || was === null) return;
    const asked = turn.current;
    setLeaveError(null);
    setWorkflow(null);
    try {
      await client.leaveWorkflow(id);
    } catch (error) {
      let still: WorkflowState | null = was;
      try {
        const stands = (await client.getConversation(id)).workflow;
        if (stands !== undefined) still = stands;
      } catch {
        // Not known: assume it is still in progress, which is the safe reading.
      }
      // A question asked meanwhile has its own answer to say where things stand.
      if (turn.current !== asked || conversationId.current !== id || still === null) return;
      setWorkflow(still);
      setLeaveError(toApiError(error));
    }
  }, [client, workflow]);

  useEffect(() => () => inFlight.current?.abort(), []);

  return {
    view,
    history,
    ask,
    cancel,
    show,
    startOver,
    rate,
    rating,
    followUps,
    conversationId: activeId,
    workflow,
    leaveWorkflow,
    leaveError,
  };
}
