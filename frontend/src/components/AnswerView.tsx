import { basisOf, GENERAL_GUIDANCE_NOTICE, type AssistantAnswer, type Feedback, type Rating } from '../api/types';
import type { RatingState } from '../hooks/useAssistant';
import { plural } from '../lib/format';
import { ActionCard, ConnectorReads, type ActionClient } from './ActionCard';
import { AnswerActions } from './AnswerActions';
import { Gantt } from './Gantt';
import { Icon } from './Icon';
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
  /** For confirming or cancelling an action the answer proposes. Left out when the backend cannot. */
  actions?: ActionClient;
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
  actions,
}: AnswerViewProps) {
  const basis = basisOf(answer);

  const paragraphs = answer.answer.split(/\n{2,}/).filter((paragraph) => paragraph.trim());

  return (
    <article className={earlier ? 'result result--earlier' : 'result'}>
      <div className="result__main">
        <p className="eyebrow">You asked</p>
        <h2 className="result__question" tabIndex={-1} ref={headingRef}>
          {question}
        </h2>

        <AssistantLabel />

        <div className="answer">
          {paragraphs.map((paragraph, index) => (
            <p key={index}>{paragraph}</p>
          ))}
        </div>

        {/* The model's own answer is not checked against anything, and must say so. */}
        {basis === 'general_knowledge' && (
          <p className="guidance" role="note">
            <Icon name="info" />
            <span>{answer.limitation ?? GENERAL_GUIDANCE_NOTICE}</span>
          </p>
        )}

        {/* A guided activity's text is built from the user's replies, not from the documents. Its first
            question is fixed text and carries no notice. */}
        {basis === 'workflow' && answer.limitation && (
          <p className="guidance" role="note">
            <Icon name="info" />
            <span>{answer.limitation}</span>
          </p>
        )}

        {answer.schedule && <Gantt schedule={answer.schedule} />}

        {/* An answer about the user's own tools: it says what was read, and is not a checked document answer. */}
        {answer.connector_reads && <ConnectorReads reads={answer.connector_reads} />}
        {basis === 'connectors' && !answer.proposed_action && (
          <p className="guidance" role="note">
            <Icon name="info" />
            <span>This comes from your connected tools, not from your course documents.</span>
          </p>
        )}
        {answer.proposed_action && <ActionCard action={answer.proposed_action} client={actions} />}

        {basis === 'documents' && <Sources sources={answer.sources} />}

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
