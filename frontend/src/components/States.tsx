import { useEffect, useId, useState } from 'react';
import type { AssistantApiError, HealthProblem, Progress } from '../api/types';
import { errorCopy, healthCopy, plural } from '../lib/format';
import { Icon } from './Icon';
import { ProgressSteps } from './ProgressSteps';

export const EXAMPLE_QUESTIONS = [
  'What does a project charter contain?',
  'What are the stages of managing a meeting?',
  'How is a risk register structured?',
];

const TITLE_WORDS = ['Answers', 'come', 'with', 'their', 'sources'];

export function EmptyState({ onPick }: { onPick: (question: string) => void }) {
  return (
    <section className="empty" aria-labelledby="empty-heading">
      <h2 id="empty-heading" className="empty__title">
        {/* Word by word, so each can arrive in turn. The spaces keep it one sentence to a reader. */}
        {TITLE_WORDS.map((word, index) => (
          <span key={word} className={index === TITLE_WORDS.length - 1 ? 'empty__word empty__word--marked' : 'empty__word'}>
            {word}
            {index < TITLE_WORDS.length - 1 ? ' ' : ''}
          </span>
        ))}
      </h2>
      <p className="empty__text">
        The assistant reads the approved project-management documents and answers from them only. Each answer lists the
        passages it relies on. When the documents don’t cover a question, it says so.
      </p>

      <p className="eyebrow">Suggested questions</p>
      <ul className="examples">
        {EXAMPLE_QUESTIONS.map((question) => (
          <li key={question}>
            <button type="button" className="example" onClick={() => onPick(question)}>
              <span className="example__text">{question}</span>
              <Icon name="arrow" />
            </button>
          </li>
        ))}
      </ul>
    </section>
  );
}

// After this long, say that slowness is expected rather than a fault.
const SLOW_AFTER_S = 10;

interface LoadingStateProps {
  question: string;
  onCancel: () => void;
  /** What the backend last reported, when it reports anything. */
  progress?: Progress | null;
}

export function LoadingState({ question, onCancel, progress = null }: LoadingStateProps) {
  const cancelNoteId = useId();
  const [seconds, setSeconds] = useState(0);

  useEffect(() => {
    const started = Date.now();
    const timer = setInterval(() => setSeconds(Math.floor((Date.now() - started) / 1000)), 1000);
    return () => clearInterval(timer);
  }, []);

  return (
    <section className="loading" role="status" aria-live="polite">
      <p className="eyebrow">You asked</p>
      <h2 className="result__question">{question}</h2>

      <div className="loading__bar" aria-hidden="true" />

      {progress ? (
        <ProgressSteps progress={progress} />
      ) : (
        <p className="loading__text">
          {seconds < SLOW_AFTER_S
            ? 'Searching the documents and writing an answer…'
            : 'Still working. The model can take a few minutes on a long answer.'}
        </p>
      )}

      <div className="loading__foot">
        {seconds >= SLOW_AFTER_S && <span className="muted">{seconds} seconds so far</span>}
        <button type="button" className="button button--quiet" onClick={onCancel} aria-describedby={cancelNoteId}>
          Stop waiting
        </button>
      </div>

      <p id={cancelNoteId} className="muted loading__note">
        {progress?.kind === 'queued'
          ? 'Stopping now gives up your place in line. The question is not answered.'
          : 'Stopping only stops this page waiting. The service carries on writing the answer in the background, so a question asked straight afterwards may find it busy.'}
      </p>
    </section>
  );
}

interface ErrorStateProps {
  question: string;
  error: AssistantApiError;
  onRetry: () => void;
  headingRef: React.Ref<HTMLHeadingElement>;
}

/** Used when a "busy" error carries no wait of its own. */
const BUSY_WAIT_FALLBACK_S = 10;

/**
 * Whole seconds left of a wait that started when the component appeared.
 * Measured against the clock, so a throttled background tab cannot make the
 * wait longer than it was.
 */
function useCountdown(seconds: number): number {
  const [deadline] = useState(() => Date.now() + seconds * 1000);
  const [left, setLeft] = useState(seconds);

  useEffect(() => {
    if (seconds <= 0) return;

    const timer = setInterval(() => {
      const remaining = Math.max(0, Math.ceil((deadline - Date.now()) / 1000));
      setLeft(remaining);
      if (remaining === 0) clearInterval(timer);
    }, 250);

    return () => clearInterval(timer);
  }, [seconds, deadline]);

  return left;
}

/** A wait in words: seconds while short, minutes once it is long. */
function waitWords(seconds: number): string {
  if (seconds < 120) return plural(seconds, 'second', 'seconds');
  return `about ${plural(Math.ceil(seconds / 60), 'minute', 'minutes')}`;
}

export function ErrorState({ question, error, onRetry, headingRef }: ErrorStateProps) {
  const copy = errorCopy(error.code);
  // The backend says how long to wait when it is busy or the asker has
  // reached their limit; asking sooner would only be refused again.
  const waits = error.code === 'busy' || error.code === 'rate_limited';
  const waitS = waits ? (error.retryAfterS ?? BUSY_WAIT_FALLBACK_S) : 0;
  const waitLeft = useCountdown(waitS);

  return (
    <section className="failure" role="alert">
      <p className="eyebrow">You asked</p>
      <p className="failure__question">{question}</p>

      <div className="note note--error">
        <h2 className="note__title" tabIndex={-1} ref={headingRef}>
          {copy.title}
        </h2>
        <p>{copy.advice}</p>

        {/* An input error's message is written for the asker; show it. */}
        {error.code === 'invalid_input' && error.message && <p>{error.message}</p>}

        {waitS > 0 && (
          <p>
            {waitLeft > 0
              ? `The service asked for a wait of ${waitWords(waitS)} before the next try.`
              : 'The wait is over. You can ask again now.'}
          </p>
        )}

        {copy.retry && (
          <button type="button" className="button button--primary" onClick={onRetry} disabled={waitLeft > 0}>
            {waitLeft > 0 ? `Ask again in ${waitLeft >= 120 ? `${Math.ceil(waitLeft / 60)} min` : `${waitLeft} s`}` : 'Ask again'}
          </button>
        )}

        {error.code !== 'invalid_input' && error.message && (
          <details className="details details--inline">
            <summary>Technical detail</summary>
            <p>
              <code>{error.code}</code>
              {error.status ? ` (HTTP ${error.status})` : ''}: {error.message}
            </p>
            {error.requestId && <p>Request ID: {error.requestId}</p>}
          </details>
        )}
      </div>
    </section>
  );
}

// The first check answers at once when the model is already in memory.
// Say something only when it is clearly waiting for the model to load.
const PREPARING_AFTER_MS = 2_000;

/**
 * Shown while a readiness check is still running and the backend is known
 * to be up. The backend loads its language model before it answers,
 * so this is a wait, not a fault.
 */
export function PreparingBanner() {
  const [seconds, setSeconds] = useState(0);

  useEffect(() => {
    const started = Date.now();
    const timer = setInterval(() => setSeconds(Math.floor((Date.now() - started) / 1000)), 1000);
    return () => clearInterval(timer);
  }, []);

  if (seconds * 1000 < PREPARING_AFTER_MS) return null;

  return (
    <div className="banner banner--preparing" role="status">
      <div>
        <strong>Getting the assistant ready.</strong> The language model is being loaded, which usually takes under
        half a minute and can take a few minutes. You can ask now; the first answer will wait for it.
      </div>
      <span className="muted">{seconds} seconds so far</span>
    </div>
  );
}

interface BackendBannerProps {
  problem?: HealthProblem;
  /** The backend's own reason, when the problem is one we have no wording for. */
  detail?: string;
  checking: boolean;
  onCheck: () => void;
}

export function BackendBanner({ problem, detail, checking, onCheck }: BackendBannerProps) {
  return (
    <div className="banner banner--down" role="status">
      <div>
        <strong>The assistant is unavailable.</strong> {healthCopy(problem, detail)} Questions can’t be answered
        until this is fixed. This page keeps checking, 15 seconds after each check ends.
      </div>
      <button type="button" className="button button--quiet" onClick={onCheck} disabled={checking}>
        {checking ? 'Checking…' : 'Check now'}
      </button>
    </div>
  );
}
