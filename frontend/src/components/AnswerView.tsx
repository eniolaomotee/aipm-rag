import type { AssistantAnswer, Feedback, Rating } from '../api/types';
import type { RatingState } from '../hooks/useAssistant';
import { plural } from '../lib/format';
import { AnswerActions } from './AnswerActions';
import { Sources } from './Sources';
import { AssistantLabel } from './Speaker';

interface AnswerViewProps {
  question: string;
  answer: AssistantAnswer;
  /** Given for the turn that focus should move to when it arrives or is opened. */
  headingRef?: React.Ref<HTMLHeadingElement>;
  /**
   * An earlier turn of the thread: the question, the answer and its sources,
   * without the tools for rating, copying and inspecting. `onOpen` brings
   * those back by making it the turn in hand.
   */
  earlier?: boolean;
  onOpen?: () => void;
  feedback?: Feedback | null;
  rating?: RatingState;
  /** Left out when the answer cannot be rated. */
  onRate?: (rating: Rating | null, reason?: string) => void;
}

const NOT_RATING: RatingState = { status: 'idle' };

export function AnswerView({
  question,
  answer,
  headingRef,
  earlier = false,
  onOpen,
  feedback = null,
  rating = NOT_RATING,
  onRate,
}: AnswerViewProps) {
  const declined = answer.insufficient_context;

  const paragraphs = answer.answer.split(/\n{2,}/).filter((paragraph) => paragraph.trim());

  return (
    <article className={`result${declined ? ' result--declined' : ''}${earlier ? ' result--earlier' : ''}`}>
      <div className="result__main">
        <p className="eyebrow">You asked</p>
        <h2 className="result__question" tabIndex={-1} ref={headingRef}>
          {question}
        </h2>

        <AssistantLabel />

        {declined ? (
          <div className="declined">
            <h3 className="declined__title">The documents don’t answer this</h3>
            <p>{answer.answer}</p>
            <p className="muted">
              The assistant only answers from the approved documents, so it gives no answer rather than guess. Try
              different wording, or a question closer to project management.
            </p>
          </div>
        ) : (
          <div className="answer">
            {paragraphs.map((paragraph, index) => (
              <p key={index}>{paragraph}</p>
            ))}
          </div>
        )}

        {!declined && <Sources sources={answer.sources} />}

        {answer.rejected_citations.length > 0 && (
          <div className="note" role="note">
            <h3 className="note__title">
              {plural(answer.rejected_citations.length, 'reference was', 'references were')} discarded
            </h3>
            <p>
              The model pointed to {answer.rejected_citations.join(', ')}, which{' '}
              {answer.rejected_citations.length === 1 ? 'matches' : 'match'} no retrieved passage. Only verified sources
              are listed.
            </p>
          </div>
        )}

        {earlier ? (
          onOpen && (
            <button
              type="button"
              className="result__open"
              // Named with its question, so that one turn's button can be told from another's.
              aria-label={`Rate or copy this answer: ${question}`}
              onClick={onOpen}
            >
              Rate or copy this answer
            </button>
          )
        ) : (
          <>
            <AnswerActions
              question={question}
              answer={answer}
              feedback={feedback}
              rating={rating}
              // Only an answer stored in a conversation has a message to rate.
              onRate={answer.message_id ? onRate : undefined}
            />
          </>
        )}
      </div>
    </article>
  );
}
