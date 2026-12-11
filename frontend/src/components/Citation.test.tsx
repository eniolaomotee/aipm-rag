import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { parseAnswer } from '../api/parse';
import { sufficientAnswer } from '../api/mock/fixtures';
import { Citation } from './Citation';

function renderCitation(source: Parameters<typeof Citation>[0]['source']) {
  render(
    <ol>
      <Citation source={source} />
    </ol>,
  );
  return screen.getByRole('listitem');
}

describe('Citation', () => {
  it('shows the title and the page, and none of the record-keeping', () => {
    const item = renderCitation(sufficientAnswer.sources[0]);

    expect(item).toHaveTextContent('Sample Charter Guide (mock data)');
    expect(item).toHaveTextContent('Page/sheet 4');
    expect(item).not.toHaveTextContent('chunk');
    expect(item).not.toHaveTextContent('Reference');
    expect(item).not.toHaveTextContent('version');
    expect(item).not.toHaveTextContent('passage');
    expect(item).not.toHaveTextContent('General reference');
  });

  it.each([
    ['nothing else is provided', { chunk_id: 12, document_title: 'A bare source' }],
    ['the document has no pages', { chunk_id: 13, document_title: 'A bare source', page: null }],
  ])('shows only the title when %s', (_case, source) => {
    expect(renderCitation(source)).toHaveTextContent(/^A bare source$/);
  });

  it('keeps attribution and terms of use, folded away until asked for', () => {
    const item = renderCitation(sufficientAnswer.sources[0]);
    const more = item.querySelector('details')!;

    expect(more).not.toHaveAttribute('open');
    expect(more.querySelector('summary')).toHaveTextContent('Attribution and terms');
    expect(more).toHaveTextContent('Attribution');
    expect(more).toHaveTextContent('Terms of use');
  });

  it('says so when attribution is sent as empty, and leaves out terms that were not sent', () => {
    const item = renderCitation({ chunk_id: 1, document_title: 'Title', attribution: null });

    expect(item).toHaveTextContent('AttributionNone recorded');
    expect(item).not.toHaveTextContent('Terms of use');
  });
});

describe('parsing sources', () => {
  const base = { ...sufficientAnswer, sources: [] as unknown[] };

  it('accepts a source with only a chunk ID and a title', () => {
    const answer = parseAnswer({ ...base, sources: [{ chunk_id: 5, document_title: 'Only these' }] });

    expect(answer.sources).toEqual([{ chunk_id: 5, document_title: 'Only these' }]);
  });

  it.each([
    [{ document_title: 'No id' }],
    [{ chunk_id: 5 }],
    [{ chunk_id: 5, document_title: 'Bad page', page: 'four' }],
    [{ chunk_id: 5, document_title: 'Bad version', version_number: null }],
  ])('refuses a malformed source: %j', (source) => {
    expect(() => parseAnswer({ ...base, sources: [source] })).toThrow(/not a valid answer/);
  });
});
