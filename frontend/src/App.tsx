import { useEffect, useRef, useState } from 'react';
import type { MockClient } from './api/mock/mockClient';
import type { AssistantClient } from './api/types';
import { AnswerView } from './components/AnswerView';
import { Composer } from './components/Composer';
import { History } from './components/History';
import { MockNotice } from './components/MockNotice';
import { BackendBanner, EmptyState, ErrorState, LoadingState, PreparingBanner } from './components/States';
import { useAssistant } from './hooks/useAssistant';
import { useBackendHealth } from './hooks/useBackendHealth';

export function App({ client }: { client: AssistantClient }) {
  const { view, history, ask, cancel, show, startOver, rate, rating, followUps } = useAssistant(client);
  const { health, problem, detail, checking, alive, check } = useBackendHealth(client);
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

  function pickExample(question: string) {
    // With follow-ups the field is for the next question, so it stays empty.
    setDraft(followUps ? '' : question);
    void ask(question);
  }

  return (
    <div className="page">
      <header className="masthead">
        <h1 className="masthead__title">PM Assistant</h1>
        <p className="masthead__sub">Project-management answers from approved documents, with sources</p>
      </header>

      {client.kind === 'mock' && <MockNotice client={client as MockClient} onChange={() => void check()} />}
      {/* Up, and loading its model: a wait, said neutrally. Not a failure.
          On the first check or a later one; while the failure banner is up,
          that banner's own "Checking…" says a check is running. */}
      {checking && alive && health !== 'unavailable' && <PreparingBanner />}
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
        />

        {view.status === 'idle' && <EmptyState onPick={pickExample} />}

        {view.status === 'loading' && (
          <LoadingState question={view.question} onCancel={cancel} progress={view.progress} />
        )}

        {view.status === 'answered' && (
          <AnswerView
            key={view.entry.id}
            question={view.entry.question}
            answer={view.entry.answer}
            headingRef={resultHeading}
            feedback={view.entry.feedback}
            rating={rating}
            onRate={(next, reason) => void rate(view.entry, next, reason)}
          />
        )}

        {view.status === 'failed' && (
          <ErrorState
            question={view.question}
            error={view.error}
            onRetry={() => void ask(view.question)}
            headingRef={resultHeading}
          />
        )}

        <History
          entries={history}
          currentId={view.status === 'answered' ? view.entry.id : null}
          onShow={(entry) => {
            // Reopening an earlier turn must not turn it into the next follow-up.
            if (!followUps) setDraft(entry.question);
            show(entry);
          }}
          conversation={followUps}
          onStartOver={() => {
            setDraft('');
            startOver();
          }}
        />
      </main>

      <footer className="colophon">
        <p>
          Answers are written by a language model from approved documents only. Read the sources before relying on an
          answer.
        </p>
      </footer>
    </div>
  );
}
