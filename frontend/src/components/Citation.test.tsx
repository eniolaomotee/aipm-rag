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
  it('shows title, chunk ID, source type, page and version when all are provided', () => {
    const item = renderCitation(sufficientAnswer.sources[0]);

    expect(item).toHaveTextContent('Sample Charter Guide (mock data)');
    expect(item).toHaveTextContent('chunk 9001');
    expect(item).toHaveTextContent('General reference');
    expect(item).toHaveTextContent('Page/sheet 4');
    expect(item).toHaveTextContent('version 2');
  });

  it('shows only the title and chunk ID when nothing else is provided', () => {
    const item = renderCitation({ chunk_id: 12, document_title: 'A bare source' });

    expect(item).toHaveTextContent('A bare source');
    expect(item).toHaveTextContent('Reference: chunk 12');
    expect(item).not.toHaveTextContent('version');
    expect(item).not.toHaveTextContent('Page');
    expect(item).not.toHaveTextContent('Attribution');
    expect(item).not.toHaveTextContent('None recorded');
    expect(item).not.toHaveTextContent('undefined');
  });

  it('tells a missing page (null) apart from a page that was not sent', () => {
    expect(renderCitation({ chunk_id: 1, document_title: 'Word file', page: null })).toHaveTextContent(
      'No page reference',
    );
  });

  it('says so when attribution is sent as empty, and shows an unknown source type as it is', () => {
    const item = renderCitation({
      chunk_id: 1,
      document_title: 'Title',
      source_type: 'something_new',
      attribution: null,
    });

    expect(item).toHaveTextContent('something_new');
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
