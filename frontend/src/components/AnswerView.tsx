import type { AssistantAnswer, EvidenceLevel } from '../api/types';
import { EVIDENCE_LABELS, plural } from '../lib/format';
import { Citation } from './Citation';

function EvidenceBadge({ level }: { level: EvidenceLevel }) {
  return (
    <p className={`evidence evidence--${level}`}>
      <span className="evidence__mark" aria-hidden="true" />
      {EVIDENCE_LABELS[level]}
    </p>
  );
}

function RetrievalDetails({ answer }: { answer: AssistantAnswer }) {
  const cited = new Set(answer.sources.map((source) => source.chunk_id));

  return (
    <details className="details">
      <summary>How this answer was found</summary>

      <p>
        {plural(answer.retrieved_chunk_ids.length, 'passage was', 'passages were')} retrieved from approved documents
        and shown to the model; {answer.insufficient_context ? 'none were cited' : `${cited.size} cited`}.
      </p>

      {answer.retrieved_chunk_ids.length > 0 && (
        <ul className="chunk-ids" aria-label="Retrieved passages, best match first">
          {answer.retrieved_chunk_ids.map((id) => (
            <li key={id} className={cited.has(id) ? 'chunk-id chunk-id--cited' : 'chunk-id'}>
              {id}
              {cited.has(id) && <span className="visually-hidden"> (cited)</span>}
            </li>
          ))}
        </ul>
      )}

      <p className="muted">
        A source is a passage that was retrieved for this question and shown to the model. Whether it supports each
        sentence that relies on it is not checked automatically.
      </p>
    </details>
  );
}

interface AnswerViewProps {
  question: string;
  answer: AssistantAnswer;
  headingRef: React.Ref<HTMLHeadingElement>;
}

export function AnswerView({ question, answer, headingRef }: AnswerViewProps) {
  const declined = answer.insufficient_context;
  const paragraphs = answer.answer.split(/\n{2,}/).filter((paragraph) => paragraph.trim());

  return (
    <article className={declined ? 'result result--declined' : 'result'}>
      <div className="result__main">
        <p className="eyebrow">You asked</p>
        <h2 className="result__question" tabIndex={-1} ref={headingRef}>
          {question}
        </h2>

        <EvidenceBadge level={answer.evidence_level} />

        {declined ? (
          <div className="declined">
            <h3 className="declined__title">The documents don’t answer this</h3>
            <p>{answer.answer}</p>
            {answer.limitation && <p className="declined__why">{answer.limitation}</p>}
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

        {!declined && answer.limitation && (
          <div className="note note--partial" role="note">
            <h3 className="note__title">Not covered by the documents</h3>
            <p>{answer.limitation}</p>
          </div>
        )}

        {answer.rejected_citations.length > 0 && (
          <div className="note" role="note">
            <h3 className="note__title">
              {plural(answer.rejected_citations.length, 'reference was', 'references were')} discarded
            </h3>
            <p>
              The model pointed to {answer.rejected_citations.join(', ')}, which{' '}
              {answer.rejected_citations.length === 1 ? 'matches' : 'match'} no retrieved passage. Only verified
              sources are listed.
            </p>
          </div>
        )}

        <RetrievalDetails answer={answer} />
      </div>

      {!declined && (
        <aside className="result__sources" aria-labelledby="sources-heading">
          <h3 id="sources-heading" className="eyebrow">
            {plural(answer.sources.length, 'source', 'sources')}
          </h3>
          <ol className="sources">
            {answer.sources.map((source) => (
              <Citation key={source.chunk_id} source={source} />
            ))}
          </ol>
        </aside>
      )}
    </article>
  );
}
