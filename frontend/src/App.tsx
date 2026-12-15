import { type ReactNode, useEffect, useRef, useState } from 'react';
import type { MockClient } from './api/mock/mockClient';
import type { AssistantClient, ConversationDetail, Workflow } from './api/types';
import { AnswerView } from './components/AnswerView';
import { Composer } from './components/Composer';
import { MockNotice } from './components/MockNotice';
import { PageFrame } from './components/PageFrame';
import { BackendBanner, EmptyState, ErrorState, LoadingState } from './components/States';
import { WorkflowPicker, WorkflowStrip } from './components/Workflows';
import { isWorkspace, useAssistant, type Entry } from './hooks/useAssistant';
import { useBackendHealth } from './hooks/useBackendHealth';
import { useWorkflows } from './hooks/useWorkflows';

interface AppProps {
  client: AssistantClient;
  /** Shown in the masthead: who is signed in, and the way between pages. */
  account?: ReactNode;
  /** A stored conversation to show and carry on with. Read once, when the page is created. */
  resume?: ConversationDetail;
  /** A question to ask as soon as the page is created, sent from another page. Read once. */
  send?: string;
  /** Told which stored conversation the questions belong to, whenever that changes. */
  onConversation?: (id: string | null) => void;
}

/** The page that asks questions and shows answers. */
export function App({ client, account, resume, send, onConversation }: AppProps) {
  const {
    view,
    history,
    ask,
    cancel,
    show,
    startOver,
    rate,
    rating,
    followUps,
    conversationId,
    workflow,
    leaveWorkflow,
    leaveError,
  } = useAssistant(client, resume);
  // A workflow lives in a conversation, so a backend without conversations offers none.
  const offered = useWorkflows(client);
  const workflows = followUps ? offered : [];
  const busy = view.status === 'loading';

  // Told again after each answer: by then the conversation has a title and a
  // new place in the list of recent ones.
  const answered = history.length;
  useEffect(() => {
    onConversation?.(conversationId);
  }, [conversationId, answered, onConversation]);
  const { health, problem, detail, checking, check } = useBackendHealth(client);
  const [draft, setDraft] = useState('');
  const resultHeading = useRef<HTMLHeadingElement>(null);

  // When a result or an error arrives, move focus to it so that keyboard and
  // screen-reader users land on what changed.
  const settled = view.status === 'answered' ? view.entry.id : view.status === 'failed' ? view.error : null;
  const failed = view.status === 'failed';
  const healthRef = useRef(health);
  healthRef.current = health;

  useEffect(() => {
    if (settled === null) return;
    resultHeading.current?.focus();

    // A failure may mean the backend has gone; an answer while the banner is
    // up means it is back. Otherwise there is nothing new to learn.
    if (failed || healthRef.current === 'unavailable') void check();
  }, [settled, failed, check]);

  // Oldest first, as a conversation is read.
  const thread = [...history].reverse();
  const inHandId = view.status === 'answered' ? view.entry.id : null;

  function reopen(entry: Entry) {
    // Reopening an earlier turn must not turn it into the next follow-up.
    if (!followUps) setDraft(entry.question);
    show(entry);
  }

  // A question just asked is at the foot of the thread: bring it into view.
  const waiting = useRef<HTMLDivElement>(null);
  const asking = view.status === 'loading' ? view.question : null;
  useEffect(() => {
    if (asking !== null) waiting.current?.scrollIntoView?.({ block: 'end', behavior: 'smooth' });
  }, [asking]);

  // Once, however many times the effect runs: a second send would ask twice.
  const sent = useRef(false);
  useEffect(() => {
    if (!send || sent.current) return;
    sent.current = true;
    void ask(send);
  }, [send, ask]);

  function startWorkflow(chosen: Workflow) {
    setDraft('');
    void ask(chosen.starter, chosen);
  }
  function pickExample(question: string) {
    // With follow-ups the field is for the next question, so it stays empty.
    setDraft(followUps ? '' : question);
    void ask(question);
  }

  return (
    <PageFrame account={account}>
      {client.kind === 'mock' && <MockNotice client={client as MockClient} onChange={() => void check()} />}
      {/* Up, and loading its model: a wait, said neutrally. Not a failure.
          On the first check or a later one; while the failure banner is up,
          that banner's own "Checking…" says a check is running. */}
      {health === 'unavailable' && (
        <BackendBanner problem={problem} detail={detail} checking={checking} onCheck={() => void check()} />
      )}

      <main className="main">
        <Composer
          value={draft}
          onChange={setDraft}
          onAsk={(question) => {
            // A follow-up is a new question: the field is cleared for the next.
            if (followUps) setDraft('');
            void ask(question);
          }}
          busy={view.status === 'loading'}
          followUp={followUps && history.length > 0}
          followUps={followUps}
          reply={workflow !== null}
          // The activity's state sits with the field its replies are typed into.
          lead={
            workflow && (
              <WorkflowStrip workflow={workflow} onLeave={() => void leaveWorkflow()} busy={busy} error={leaveError} />
            )
          }
        />
        {view.status === 'idle' && history.length === 0 && <EmptyState onPick={pickExample} />}
        {/* Offered before anything is asked; in a conversation, at its foot (below). */}
        {view.status === 'idle' && history.length === 0 && (
          <WorkflowPicker workflows={workflows} onStart={startWorkflow} />
        )}

        {/* The whole conversation, oldest first. The turn in hand carries the
            tools for rating, copying and inspecting; the others offer to become it. */}
        {thread.length > 0 && (
          <div className="thread" role="log" aria-label="Conversation">
            {thread.map((entry) => {
              const inHand = entry.id === inHandId;

              return (
                <AnswerView
                  key={entry.id}
                  question={entry.question}
                  answer={entry.answer}
                  headingRef={inHand ? resultHeading : undefined}
                  earlier={!inHand}
                  onOpen={() => reopen(entry)}
                  feedback={entry.feedback}
                  rating={inHand ? rating : undefined}
                  onRate={inHand ? (next, reason) => void rate(entry, next, reason) : undefined}
                  actions={isWorkspace(client) ? client : undefined}
                />
              );
            })}
          </div>
        )}

        {view.status === 'loading' && (
          <div ref={waiting}>
            <LoadingState question={view.question} onCancel={cancel} progress={view.progress} />
          </div>
        )}

        {view.status === 'failed' && (
          <ErrorState
            question={view.question}
            error={view.error}
            onRetry={() => void ask(view.question)}
            headingRef={resultHeading}
          />
        )}

        {/* Once a conversation has no activity in progress, another can be started from its foot. */}
        {history.length > 0 && !workflow && !busy && view.status !== 'failed' && (
          <WorkflowPicker workflows={workflows} onStart={startWorkflow} compact />
        )}
        {history.length > 0 && (
          <div
            className="thread__foot"
            role="group"
            aria-label={followUps ? 'This conversation' : 'Asked in this visit'}
          >
            <p className="muted">
              {followUps
                ? 'A new question here is read together with the ones above.'
                : 'Kept until you close or reload this page.'}
            </p>
            {followUps && (
              <button
                type="button"
                className="button button--quiet button--small"
                onClick={() => {
                  setDraft('');
                  startOver();
                }}
              >
                Start a new conversation
              </button>
            )}
          </div>
        )}
      </main>
    </PageFrame>
  );
}
