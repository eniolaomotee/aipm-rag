import { useId, useState } from 'react';
import type { Source } from '../api/types';

/** A document an answer cites, once, however many of its passages were used. */
interface CitedDocument {
  key: string;
  title: string;
  attribution: string | null | undefined;
  terms: string | null | undefined;
}

/** One entry per document, in the order first cited. */
export function citedDocuments(sources: readonly Source[]): CitedDocument[] {
  const seen = new Map<string, CitedDocument>();
  for (const source of sources) {
    const key = source.document_id ?? source.document_title;
    if (seen.has(key)) continue;
    seen.set(key, {
      key,
      title: source.document_title,
      attribution: source.attribution,
      terms: source.usage_conditions,
    });
  }
  return [...seen.values()];
}

/** A file name reads better without its extension and underscores. */
export function tidyTitle(title: string): string {
  const tidy = title
    .replace(/\.(docx?|pdf|pptx?|xlsx?|txt|md)$/i, '')
    .replace(/_+/g, ' ')
    .trim();
  return tidy || title;
}

/**
 * The documents an answer rests on, as a row of small chips under it.
 * A chip opens that document's attribution and terms of use: some documents
 * may only be used if their reference is kept, so they stay one press away.
 */
export function Sources({ sources }: { sources: readonly Source[] }) {
  const headingId = useId();
  const panelId = useId();
  const [open, setOpen] = useState<string | null>(null);
  const documents = citedDocuments(sources);
  if (documents.length === 0) return null;

  const shown = documents.find((document) => document.key === open);

  return (
    <section className="cites" aria-labelledby={headingId}>
      <h3 id={headingId} className="cites__label">
        Sources
      </h3>
      <ul className="cites__list">
        {documents.map((document, index) => {
          const hasMore = document.attribution != null || document.terms != null;
          const inner = (
            <>
              <span className="cite__n" aria-hidden="true">
                {index + 1}
              </span>
              <span className="cite__title">{tidyTitle(document.title)}</span>
            </>
          );
          return (
            <li key={document.key}>
              {hasMore ? (
                <button
                  type="button"
                  className="cite"
                  aria-expanded={open === document.key}
                  aria-controls={panelId}
                  onClick={() => setOpen((was) => (was === document.key ? null : document.key))}
                >
                  {inner}
                </button>
              ) : (
                <span className="cite">{inner}</span>
              )}
            </li>
          );
        })}
      </ul>
      <div id={panelId} className="cites__panel" hidden={!shown}>
        {shown && (
          <>
            <p className="cites__name">{shown.title}</p>
            {shown.attribution != null && <p>{shown.attribution}</p>}
            {shown.terms != null && <p>{shown.terms}</p>}
          </>
        )}
      </div>
    </section>
  );
}
