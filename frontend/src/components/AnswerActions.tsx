import { useEffect, useId, useRef, useState } from 'react';
import {
  basisOf,
  GENERAL_GUIDANCE_NOTICE,
  MAX_FEEDBACK_REASON_CHARS,
  type AssistantAnswer,
  type Feedback,
  type Rating,
} from '../api/types';
import type { RatingState } from '../hooks/useAssistant';
import { errorCopy, locatorLabel } from '../lib/format';

/** The answer as plain text with its sources, for pasting into notes. */
export function answerAsText(question: string, answer: AssistantAnswer): string {
  const lines = [question, '', answer.answer];
  // A copy of the model's own answer carries the same warning as the page.
  if (basisOf(answer) === 'general_knowledge') lines.push('', answer.limitation ?? GENERAL_GUIDANCE_NOTICE);


  if (answer.sources.length > 0) {
    lines.push('', 'Sources:');
    answer.sources.forEach((source, index) => {
      // A Word file has no page; then the title stands alone.
      const where = typeof source.page === 'number' ? locatorLabel(source)?.toLowerCase() : null;
      lines.push(`${index + 1}. ${source.document_title}${where ? `, ${where}` : ''}`);
      // Provenance travels with the source wherever it is shown.
      if (source.attribution) lines.push(`   ${source.attribution}`);
      if (source.usage_conditions) lines.push(`   Terms of use: ${source.usage_conditions}`);
    });
  }

  return lines.join('\n');
}

type CopyState = 'idle' | 'copied' | 'failed';

function CopyButton({ question, answer }: { question: string; answer: AssistantAnswer }) {
  const [state, setState] = useState<CopyState>('idle');
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);

  useEffect(() => () => clearTimeout(timer.current), []);

  async function copy() {
    try {
      await navigator.clipboard.writeText(answerAsText(question, answer));
      setState('copied');
    } catch {
      // No clipboard access (an insecure page, or permission refused).
      setState('failed');
    }
    clearTimeout(timer.current);
    timer.current = setTimeout(() => setState('idle'), 4000);
  }

  return (
    <>
      <button type="button" className="button button--quiet button--small" onClick={() => void copy()}>
        {answer.sources.length > 0 ? 'Copy with sources' : 'Copy answer'}
      </button>
      <span className="muted" role="status">
        {state === 'copied' && 'Copied.'}
        {state === 'failed' && 'This browser did not allow copying. Select the text instead.'}
      </span>
    </>
  );
}

interface RatingProps {
  feedback: Feedback | null;
  state: RatingState;
  onRate: (rating: Rating | null, reason?: string) => void;
}

/** How long the thanks stays before the rating leaves the page. */
export const THANKS_MS = 2500;

/**
 * Was this answer right? One rating per answer. Once "helpful" is saved, or a
 * reason for "not helpful" is, the question has been answered and leaves the
 * page after a short thanks. "Not helpful" alone stays, to ask why, and
 * pressing it again removes it.
 */
function RatingControl({ feedback, state, onRate }: RatingProps) {
  const reasonId = useId();
  const [reason, setReason] = useState(feedback?.reason ?? '');
  const [reasonSaved, setReasonSaved] = useState(false);
  const saving = state.status === 'saving';
  const current = feedback?.rating ?? null;
  const tooLong = reason.length > MAX_FEEDBACK_REASON_CHARS;
  const settled = !saving && state.status === 'idle' && (current === 'up' || (current === 'down' && reasonSaved));
  // An answer already rated when it is opened gets no thanks: nothing was just done.
  const ratedHere = useRef(false);
  const [thanks, setThanks] = useState(false);

  useEffect(() => {
    if (!settled || !ratedHere.current) return;
    setThanks(true);
    const timer = setTimeout(() => setThanks(false), THANKS_MS);
    return () => clearTimeout(timer);
  }, [settled]);

  function choose(rating: Rating) {
    ratedHere.current = true;
    setReasonSaved(false);
    if (current === rating) {
      setReason('');
      onRate(null);
      return;
    }
    // A reason belongs to "not helpful"; changing to "helpful" drops it.
    if (rating === 'up') setReason('');
    onRate(rating, rating === 'down' ? reason : undefined);
  }

  if (settled) {
    return thanks ? (
      <p className="rating__thanks" role="status">
        Thanks for your feedback.
      </p>
    ) : null;
  }

  return (
    <div className="rating">
      <div className="rating__row" role="group" aria-label="Rate this answer">
        <span className="rating__ask">Was this answer helpful?</span>
        <button
          type="button"
          className="button button--quiet button--small"
          aria-pressed={current === 'up'}
          disabled={saving}
          onClick={() => choose('up')}
        >
          Helpful
        </button>
        <button
          type="button"
          className="button button--quiet button--small"
          aria-pressed={current === 'down'}
          disabled={saving}
          onClick={() => choose('down')}
        >
          Not helpful
        </button>
        <span className="muted" role="status">
          {saving && 'Saving…'}
        </span>
      </div>

      {state.status === 'failed' && (
        <p className="rating__error" role="alert">
          Your rating was not saved. {errorCopy(state.error.code).title}.
        </p>
      )}

      {current === 'down' && (
        <form
          className="rating__reason"
          onSubmit={(event) => {
            event.preventDefault();
            if (tooLong || saving) return;
            ratedHere.current = true;
            setReasonSaved(true);
            onRate('down', reason);
          }}
        >
          <label htmlFor={reasonId}>What was wrong with it? (optional)</label>
          <textarea
            id={reasonId}
            rows={2}
            value={reason}
            aria-invalid={tooLong || undefined}
            onChange={(event) => {
              setReason(event.target.value);
              setReasonSaved(false);
            }}
          />
          <div className="rating__reason-foot">
            <span className={tooLong ? 'composer__help composer__help--error' : 'muted'}>
              {tooLong
                ? `At most ${MAX_FEEDBACK_REASON_CHARS.toLocaleString('en')} characters. This has ${reason.length.toLocaleString('en')}.`
                : 'Whoever maintains the assistant reads this with the answer, without your name.'}
            </span>
            <button type="submit" className="button button--quiet button--small" disabled={tooLong || saving}>
              Save reason
            </button>
          </div>
        </form>
      )}
    </div>
  );
}

interface AnswerActionsProps {
  question: string;
  answer: AssistantAnswer;
  feedback: Feedback | null;
  rating: RatingState;
  /** Left out when the answer was not stored, so there is nothing to rate. */
  onRate?: (rating: Rating | null, reason?: string) => void;
}

export function AnswerActions({ question, answer, feedback, rating, onRate }: AnswerActionsProps) {
  return (
    <div className="actions">
      {onRate && <RatingControl feedback={feedback} state={rating} onRate={onRate} />}
      <div className="actions__row">
        <CopyButton question={question} answer={answer} />
      </div>
    </div>
  );
}
