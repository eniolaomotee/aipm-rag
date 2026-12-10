import type { Source } from '../api/types';
import { collectionLabel, locatorLabel, sourceTypeLabel } from '../lib/format';

/** Join the parts that exist with a middle dot. */
function Joined({ parts }: { parts: Array<string | null> }) {
  const present = parts.filter((part): part is string => Boolean(part));

  return (
    <>
      {present.map((part, index) => (
        <span key={part}>
          {index > 0 && <span aria-hidden="true"> · </span>}
          {part}
        </span>
      ))}
    </>
  );
}

function Recorded({ label, value }: { label: string; value: string | null | undefined }) {
  // Left out by the backend: say nothing. Sent as null: say none is recorded.
  if (value === undefined) return null;

  return (
    <div>
      <dt>{label}</dt>
      <dd>{value ?? <span className="muted">None recorded</span>}</dd>
    </div>
  );
}

/**
 * One cited passage. Only the title and chunk ID are certain to be there;
 * every other line appears when the backend provides the field.
 */
export function Citation({ source, highlighted = false }: { source: Source; highlighted?: boolean }) {
  const where = [
    locatorLabel(source),
    source.chunk_index === undefined ? null : `passage ${source.chunk_index}`,
    source.version_number === undefined ? null : `version ${source.version_number}`,
  ];
  const kind = [
    source.source_type === undefined ? null : sourceTypeLabel(source.source_type),
    collectionLabel(source.collection),
  ];
  const hasTerms = source.attribution !== undefined || source.usage_conditions !== undefined;

  return (
    <li
      className={highlighted ? 'source source--shown' : 'source'}
      data-chunk-id={source.chunk_id}
      // Focusable from the list of retrieved passages, not from the keyboard's tab order.
      tabIndex={-1}
    >
      <h4 className="source__title">{source.document_title}</h4>

      {where.some(Boolean) && (
        <p className="source__where">
          <Joined parts={where} />
        </p>
      )}

      {kind.some(Boolean) && (
        <p className="source__kind">
          <Joined parts={kind} />
        </p>
      )}

      {hasTerms && (
        <dl className="source__terms">
          <Recorded label="Attribution" value={source.attribution} />
          <Recorded label="Terms of use" value={source.usage_conditions} />
        </dl>
      )}

      <p className="source__ref">
        Reference: {source.document_id ? `${source.document_id}, ` : ''}chunk {source.chunk_id}
      </p>
    </li>
  );
}
