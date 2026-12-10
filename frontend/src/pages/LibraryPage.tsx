import { useCallback, useState } from 'react';
import type { LibraryDocument, WorkspaceClient } from '../api/types';
import { ListFoot } from '../components/ListStates';
import { usePaged } from '../hooks/usePaged';
import { collectionLabel, sourceTypeLabel } from '../lib/format';

type Collection = 'school' | 'general';

const FILTERS: Array<[Collection | null, string]> = [
  [null, 'All documents'],
  ['school', 'School collection'],
  ['general', 'General collection'],
];

const FILE_TYPES: Record<string, string> = { pdf: 'PDF', docx: 'Word document', xlsx: 'Excel workbook' };

function DocumentCard({ document }: { document: LibraryDocument }) {
  const facts = [
    FILE_TYPES[document.file_type] ?? null,
    sourceTypeLabel(document.source_type),
    collectionLabel(document.collection),
    `version ${document.version_number}`,
  ].filter(Boolean);

  return (
    <li className="row row--document">
      <span className={`stamp stamp--${document.file_type}`} aria-hidden="true">
        {document.file_type}
      </span>
      <div className="row__main">
        <h3 className="row__title">{document.title}</h3>
        <p className="muted">{facts.join(' · ')}</p>

        {/* Provenance is shown wherever a document is, as recorded. */}
        <dl className="source__terms">
          <div>
            <dt>Attribution</dt>
            <dd>{document.attribution ?? <span className="muted">None recorded</span>}</dd>
          </div>
          <div>
            <dt>Terms of use</dt>
            <dd>{document.usage_conditions ?? <span className="muted">None recorded</span>}</dd>
          </div>
        </dl>
      </div>
    </li>
  );
}

/**
 * The approved documents the assistant answers from. A list of what can be
 * cited: the documents themselves cannot be opened or downloaded here.
 */
export function LibraryPage({ client }: { client: WorkspaceClient }) {
  const [collection, setCollection] = useState<Collection | null>(null);
  const fetchPage = useCallback(
    (options: Parameters<WorkspaceClient['listDocuments']>[0]) =>
      client.listDocuments({ ...options, collection: collection ?? undefined }),
    [client, collection],
  );
  const list = usePaged(fetchPage);
  const empty = list.status === 'ready' && list.items.length === 0;

  return (
    <main className="main">
      <section className="listing" aria-labelledby="library-heading">
        <h2 id="library-heading" className="listing__title">
          The library
        </h2>
        <p className="listing__intro">
          These are the approved documents the assistant answers from, and the only ones it can cite. They are listed
          so you can see what an answer may rest on; they cannot be opened or downloaded here.
        </p>

        <div className="filters" role="group" aria-label="Show">
          {FILTERS.map(([value, label]) => (
            <button
              key={label}
              type="button"
              className="button button--quiet button--small"
              aria-pressed={collection === value}
              onClick={() => setCollection(value)}
            >
              {label}
            </button>
          ))}
        </div>

        {empty && (
          <p className="listing__empty">
            {collection ? 'No approved document is in this collection.' : 'No approved document can be searched yet.'}
          </p>
        )}

        {list.items.length > 0 && (
          <ul className="listing__items" aria-label="Documents">
            {list.items.map((document) => (
              <DocumentCard key={document.document_id} document={document} />
            ))}
          </ul>
        )}

        <ListFoot list={list} what="The library" />
      </section>
    </main>
  );
}
