import type { Source } from '../api/types';
import { locatorLabel } from '../lib/format';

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
 * One cited passage, kept discreet: its title, and its page when there is one.
 * Attribution and terms of use sit behind a toggle. Some documents may only be
 * used if their reference is kept, so they are folded away, not dropped.
 */
export function Citation({ source }: { source: Source }) {
  const page = source.page == null ? null : locatorLabel(source);
  const hasTerms = source.attribution !== undefined || source.usage_conditions !== undefined;

  return (
    <li className="source" data-chunk-id={source.chunk_id}>
      <h4 className="source__title">{source.document_title}</h4>
      {page && <p className="source__where">{page}</p>}

      {hasTerms && (
        <details className="source__more">
          <summary>Attribution and terms</summary>
          <dl className="source__terms">
            <Recorded label="Attribution" value={source.attribution} />
            <Recorded label="Terms of use" value={source.usage_conditions} />
          </dl>
        </details>
      )}
    </li>
  );
}
