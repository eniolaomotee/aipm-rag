import type { Entry } from '../hooks/useAssistant';
import { EVIDENCE_LABELS } from '../lib/format';

interface HistoryProps {
  entries: Entry[];
  currentId: number | null;
  onShow: (entry: Entry) => void;
}

export function History({ entries, currentId, onShow }: HistoryProps) {
  // With one answer on screen there is nothing "earlier" to go back to.
  if (entries.length < 2 && !(entries.length === 1 && currentId === null)) return null;

  return (
    <nav className="history" aria-labelledby="history-heading">
      <h2 id="history-heading" className="eyebrow">
        Asked in this visit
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
      <p className="muted">Kept until you close or reload this page.</p>
    </nav>
  );
}
