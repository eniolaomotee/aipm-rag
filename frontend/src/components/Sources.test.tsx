import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';
import { parseAnswer } from '../api/parse';
import { generalAnswer, sufficientAnswer } from '../api/mock/fixtures';
import { basisOf } from '../api/types';
import { answerAsText } from './AnswerActions';
import { citedDocuments, Sources, tidyTitle } from './Sources';

describe('Sources', () => {
  it('lists a document once, however many of its passages were cited', () => {
    const documents = citedDocuments([
      { chunk_id: 1, document_id: 'a', document_title: 'Charter.docx' },
      { chunk_id: 2, document_id: 'b', document_title: 'Register.pdf' },
      { chunk_id: 3, document_id: 'a', document_title: 'Charter.docx' },
    ]);
    expect(documents.map((document) => document.title)).toEqual(['Charter.docx', 'Register.pdf']);
  });

  it.each([
    ['Project_Charter_Form_Template.docx', 'Project Charter Form Template'],
    ['Project Charter.docx', 'Project Charter'],
    ['Risk register guide', 'Risk register guide'],
    ['.pdf', '.pdf'],
  ])('shows %s as "%s"', (title, shown) => {
    expect(tidyTitle(title)).toBe(shown);
  });

  it('shows a chip per document with its title and nothing else', () => {
    render(<Sources sources={sufficientAnswer.sources} />);
    const chips = within(screen.getByRole('region', { name: 'Sources' })).getAllByRole('listitem');

    expect(chips).toHaveLength(2);
    expect(chips[0]).toHaveTextContent(/^1Sample Charter Guide \(mock data\)$/);
    expect(screen.queryByText(/page|chunk|version|passage/i)).not.toBeInTheDocument();
  });

  it('opens and closes a document’s attribution and terms from its chip', async () => {
    const user = userEvent.setup();
    render(<Sources sources={sufficientAnswer.sources} />);
    const chip = screen.getByRole('button', { name: /Sample Charter Guide/ });

    expect(chip).toHaveAttribute('aria-expanded', 'false');
    await user.click(chip);
    expect(chip).toHaveAttribute('aria-expanded', 'true');
    expect(screen.getByText(/© Example Institute, 2024/)).toBeVisible();

    await user.click(chip);
    expect(screen.queryByText(/© Example Institute, 2024/)).not.toBeInTheDocument();
  });

  it('gives a document with nothing recorded a plain chip, and shows nothing for no sources', () => {
    const { container, rerender } = render(<Sources sources={[{ chunk_id: 12, document_title: 'A bare source' }]} />);
    expect(screen.getByText('A bare source')).toBeInTheDocument();
    expect(screen.queryByRole('button')).not.toBeInTheDocument();

    rerender(<Sources sources={[]} />);
    expect(container).toBeEmptyDOMElement();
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

describe('what an answer is based on', () => {
  it('keeps the basis the backend sends', () => {
    expect(parseAnswer({ ...generalAnswer }).basis).toBe('general_knowledge');
    expect(basisOf(parseAnswer({ ...sufficientAnswer, basis: 'documents' }))).toBe('documents');
  });

  it('reads an answer without one by whether it declined', () => {
    expect(basisOf(parseAnswer({ ...sufficientAnswer }))).toBe('documents');
    expect(basisOf(parseAnswer({ ...generalAnswer, basis: undefined }))).toBe('none');
    // A value this page does not know is treated the same way.
    expect(basisOf(parseAnswer({ ...generalAnswer, basis: 'something_new' }))).toBe('none');
  });

  it('copies a general answer as the question and answer only', () => {
    const text = answerAsText('What is a stand-up meeting?', generalAnswer);
    expect(text).not.toContain('general guidance');
    expect(text).not.toContain('Sources:');
  });
});
