import type { Entry } from '../hooks/useAssistant';
import { EVIDENCE_LABELS } from '../lib/format';

interface HistoryProps {
  entries: Entry[];
  currentId: number | null;
  onShow: (entry: Entry) => void;
  /** The entries are the turns of one conversation, not unrelated questions. */
  conversation?: boolean;
  /** Offered with a conversation: leave it and start another. */
  onStartOver?: () => void;
}

export function History({ entries, currentId, onShow, conversation = false, onStartOver }: HistoryProps) {
  // With one answer on screen there is nothing "earlier" to go back to.
  if (entries.length < 2 && !(entries.length === 1 && currentId === null)) return null;

  return (
    <nav className="history" aria-labelledby="history-heading">
      <h2 id="history-heading" className="eyebrow">
        {conversation ? 'This conversation' : 'Asked in this visit'}
      </h2>
      <ol className="history__list">
        {entries.map((entry) => (
          <li key={entry.id}>
            <button
              type="button"
              className="history__item"
              aria-current={entry.id === currentId ? 'true' : undefined}
              onClick={() => onShow(entry)}
            >
              <span className={`evidence__mark evidence__mark--${entry.answer.evidence_level}`} aria-hidden="true" />
              <span className="history__question">{entry.question}</span>
              <span className="visually-hidden">. {EVIDENCE_LABELS[entry.answer.evidence_level]}</span>
            </button>
          </li>
        ))}
      </ol>
      {conversation ? (
        <div className="history__foot">
          <p className="muted">Newest first. A new question here is read together with these.</p>
          {onStartOver && (
            <button type="button" className="button button--quiet button--small" onClick={onStartOver}>
              New conversation
            </button>
          )}
        </div>
      ) : (
        <p className="muted">Kept until you close or reload this page.</p>
      )}
    </nav>
  );
}
