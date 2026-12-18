import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { libraryDocuments } from './api/mock/fixtures';
import { createMockClient, type MockClient } from './api/mock/mockClient';
import { AssistantApiError, type AssistantClient } from './api/types';
import { entriesOf } from './hooks/useAssistant';
import { formatWhen, whenGroup } from './lib/format';
import { Root } from './Root';
import { clearSession } from './session';

async function open(client: AssistantClient, address = '/') {
  window.history.replaceState(null, '', address);
  render(<Root client={client} />);
  await waitFor(() => expect(screen.queryByText('Checking your sign-in…')).not.toBeInTheDocument());
  return userEvent.setup();
}

/** Two stored conversations: one with two turns, one with one. The first is the more recently used. */
async function withHistory(client: MockClient) {
  const older = await client.createConversation();
  await client.ask('How is a risk register structured?', { conversationId: older.id });

  const newer = await client.createConversation();
  await client.ask('What does a project charter contain?', { conversationId: newer.id });
  const second = await client.ask('Explain that more simply', { conversationId: newer.id });
  await client.setFeedback(second.message_id!, 'down', 'Still too long.');

  return { older, newer };
}

const rows = () => within(screen.getByRole('region', { name: 'Conversations' })).getAllByRole('listitem');

beforeEach(() => clearSession());
afterEach(() => vi.restoreAllMocks());

describe('moving between pages', () => {
  it('offers History to a signed-in user and marks the current page', async () => {
    const user = await open(createMockClient({ delayMs: 0 }));
    const nav = screen.getAllByRole('navigation', { name: 'Pages' })[0];

    expect(within(nav).getByRole('link', { name: 'Ask' })).toHaveAttribute('aria-current', 'page');

    await user.click(within(nav).getByRole('link', { name: 'History' }));

    expect(window.location.pathname).toBe('/history');
    expect(screen.getByRole('link', { name: 'History' })).toHaveAttribute('aria-current', 'page');
  });

  it('keeps the Library from a student: no link, and no page at its address', async () => {
    const client = createMockClient({ delayMs: 0 });
    const list = vi.spyOn(client, 'listDocuments');
    await open(client, '/library');

    expect(screen.queryByRole('link', { name: 'Library' })).not.toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: 'The library' })).not.toBeInTheDocument();
    expect(screen.getByText(/no page at this address/i)).toBeInTheDocument();
    expect(list).not.toHaveBeenCalled();
    await expect(client.listDocuments()).rejects.toMatchObject({ code: 'forbidden', status: 403 });
  });

  it('offers the Library to an admin', async () => {
    const user = await open(createMockClient({ delayMs: 0, role: 'admin' }));
    const nav = screen.getAllByRole('navigation', { name: 'Pages' })[0];

    await user.click(within(nav).getByRole('link', { name: 'Library' }));

    expect(window.location.pathname).toBe('/library');
    expect(await screen.findByRole('heading', { name: 'The library' })).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Library' })).toHaveAttribute('aria-current', 'page');
  });

  it('opens a page from its address', async () => {
    await open(createMockClient({ delayMs: 0 }), '/history');

    expect(await screen.findByRole('heading', { name: 'Your conversations' })).toBeInTheDocument();
  });

  it('offers neither page on a backend that stores nothing, and has no page at their addresses', async () => {
    const client = createMockClient({ delayMs: 0 });
    vi.spyOn(client, 'me').mockRejectedValue(new AssistantApiError('unknown', '', 404));

    await open(client, '/history');

    expect(screen.queryByRole('link', { name: 'History' })).not.toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'There is no page at this address' })).toBeInTheDocument();
  });
});

describe('history', () => {
  it('says there is nothing yet, with a way to the Ask page', async () => {
    const user = await open(createMockClient({ delayMs: 0 }), '/history');

    expect(await screen.findByText(/Nothing here yet/)).toBeInTheDocument();

    await user.click(screen.getByRole('link', { name: 'Ask a question' }));
    expect(window.location.pathname).toBe('/');
  });

  it('lists conversations most recently used first, with how many questions each holds', async () => {
    const client = createMockClient({ delayMs: 0 });
    const { newer } = await withHistory(client);
    await open(client, '/history');

    await screen.findByRole('heading', { name: /What does a project charter contain\?/ });
    const [first, second] = rows();

    expect(within(first).getByRole('heading')).toHaveTextContent('What does a project charter contain?');
    expect(first).toHaveTextContent('2 questions');
    expect(second).toHaveTextContent('How is a risk register structured?');
    expect(second).toHaveTextContent('1 question ·');
    expect(within(first).getByText(formatWhen((await client.getConversation(newer.id)).updated_at))).toHaveAttribute(
      'datetime',
      (await client.getConversation(newer.id)).updated_at,
    );
  });

  it('lists them under the day they were last used, and finds one by its title', async () => {
    const client = createMockClient({ delayMs: 0 });
    const { newer } = await withHistory(client);
    const user = await open(client, '/history');

    await screen.findByRole('heading', { name: /What does a project charter contain\?/ });
    const when = whenGroup((await client.getConversation(newer.id)).updated_at);
    expect(screen.getByRole('heading', { name: when })).toBeInTheDocument();

    await user.type(screen.getByLabelText('Search your conversations'), 'RISK');
    expect(rows()).toHaveLength(1);
    expect(rows()[0]).toHaveTextContent('How is a risk register structured?');

    await user.type(screen.getByLabelText('Search your conversations'), ' zzz');
    expect(screen.getByRole('status')).toHaveTextContent('No conversation matches “RISK zzz”.');
    expect(screen.queryByRole('region', { name: 'Conversations' })).not.toBeInTheDocument();
  });

  it('opens a stored conversation on the Ask page, with its turns, its rating, and follow-ups going into it', async () => {
    const client = createMockClient({ delayMs: 0 });
    const { newer } = await withHistory(client);
    const askSpy = vi.spyOn(client, 'ask');
    const user = await open(client, '/history');

    await user.click(await screen.findByRole('button', { name: 'Open “What does a project charter contain?”' }));

    // The newest turn is in view, with the rating given to it.
    await waitFor(() => expect(window.location.pathname).toBe('/'));
    expect(screen.getByRole('heading', { name: 'Explain that more simply' })).toBeVisible();
    expect(screen.getByRole('button', { name: 'Not helpful' })).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByLabelText('What was wrong with it? (optional)')).toHaveValue('Still too long.');

    const thread = screen.getByRole('log', { name: 'Conversation' });
    expect(within(thread).getAllByRole('heading', { level: 2 }).map((heading) => heading.textContent)).toEqual([
      'What does a project charter contain?',
      'Explain that more simply',
    ]);

    await user.type(screen.getByLabelText('Your follow-up question'), 'And who signs it?');
    await user.click(screen.getByRole('button', { name: 'Ask' }));
    await waitFor(() => expect(askSpy).toHaveBeenCalled());

    expect(askSpy.mock.calls[0][1]?.conversationId).toBe(newer.id);
  });

  it('marks the conversation that is open on the Ask page', async () => {
    const client = createMockClient({ delayMs: 0 });
    await withHistory(client);
    const user = await open(client, '/history');

    await user.click(await screen.findByRole('button', { name: 'Open “How is a risk register structured?”' }));
    await waitFor(() => expect(window.location.pathname).toBe('/'));
    await user.click(screen.getAllByRole('link', { name: 'History' })[0]);

    const row = (await screen.findByRole('heading', { name: /How is a risk register structured\?/ })).closest('li')!;
    expect(row).toHaveTextContent('open on the Ask page');
  });

  it('deletes only after being asked twice, and can be told to keep it', async () => {
    const client = createMockClient({ delayMs: 0 });
    const { older } = await withHistory(client);
    const remove = vi.spyOn(client, 'deleteConversation');
    const user = await open(client, '/history');

    await user.click(await screen.findByRole('button', { name: 'Delete “How is a risk register structured?”' }));
    expect(screen.getByText('Delete for good?')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Keep it' }));
    expect(remove).not.toHaveBeenCalled();

    await user.click(screen.getByRole('button', { name: 'Delete “How is a risk register structured?”' }));
    await user.click(screen.getByRole('button', { name: 'Yes, delete “How is a risk register structured?”' }));

    await waitFor(() => expect(rows()).toHaveLength(1));
    expect(remove).toHaveBeenCalledWith(older.id);
    await expect(client.getConversation(older.id)).rejects.toMatchObject({ code: 'not_found' });
  });

  it('starts the Ask page afresh when the conversation open there is deleted', async () => {
    const client = createMockClient({ delayMs: 0 });
    await withHistory(client);
    const user = await open(client, '/history');

    await user.click(await screen.findByRole('button', { name: 'Open “How is a risk register structured?”' }));
    await waitFor(() => expect(window.location.pathname).toBe('/'));
    await user.click(screen.getAllByRole('link', { name: 'History' })[0]);
    await user.click(await screen.findByRole('button', { name: 'Delete “How is a risk register structured?”' }));
    await user.click(screen.getByRole('button', { name: /^Yes, delete/ }));
    await waitFor(() => expect(rows()).toHaveLength(1));

    await user.click(screen.getByRole('link', { name: 'Ask' }));

    expect(screen.getByLabelText('Your question')).toBeVisible();
    expect(screen.queryByRole('log', { name: 'Conversation' })).not.toBeInTheDocument();
  });

  it('says why a conversation was not deleted while a question in it is being answered', async () => {
    const client = createMockClient({ delayMs: 0 });
    await withHistory(client);
    vi.spyOn(client, 'deleteConversation').mockRejectedValue(new AssistantApiError('question_in_progress', '', 409));
    const user = await open(client, '/history');

    await user.click(await screen.findByRole('button', { name: 'Delete “How is a risk register structured?”' }));
    await user.click(screen.getByRole('button', { name: /^Yes, delete/ }));

    expect(await screen.findByRole('alert')).toHaveTextContent('It was not deleted: a question in it is still being answered.');
    expect(rows()).toHaveLength(2);
  });

  it('removes from the list a conversation that turns out to be gone when opened', async () => {
    const client = createMockClient({ delayMs: 0 });
    const { older } = await withHistory(client);
    const user = await open(client, '/history');
    await screen.findByRole('button', { name: 'Open “How is a risk register structured?”' });
    await client.deleteConversation(older.id);

    await user.click(screen.getByRole('button', { name: 'Open “How is a risk register structured?”' }));

    expect(await screen.findByRole('alert')).toHaveTextContent('That conversation is no longer there.');
    expect(rows()).toHaveLength(1);
    expect(window.location.pathname).toBe('/history');
  });

  it('shows a failure to load as a failure, not as an empty history, and tries again', async () => {
    const client = createMockClient({ delayMs: 0 });
    await withHistory(client);
    const list = vi.spyOn(client, 'listConversations').mockRejectedValueOnce(new AssistantApiError('storage_unavailable', '', 503));
    const user = await open(client, '/history');

    expect(await screen.findByRole('alert')).toHaveTextContent('Your conversations couldn’t be loaded');
    expect(screen.queryByText(/Nothing here yet/)).not.toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Try again' }));

    await waitFor(() => expect(rows()).toHaveLength(2));
    // Once failing, once again on request; the side panel's own list is asked for separately.
    expect(list.mock.calls.filter(([options]) => options?.limit === undefined)).toHaveLength(2);
  });

  it('fetches more only when asked, and keeps what is already shown', async () => {
    const client = createMockClient({ delayMs: 0 });
    for (let index = 1; index <= 23; index++) await client.createConversation(`Conversation ${index}`);
    const user = await open(client, '/history');

    await waitFor(() => expect(rows()).toHaveLength(20));
    await user.click(screen.getByRole('button', { name: 'Show more' }));

    await waitFor(() => expect(rows()).toHaveLength(23));
    expect(screen.queryByRole('button', { name: 'Show more' })).not.toBeInTheDocument();
  });

  it('pairs each stored question with its answer, newest first, and skips a message without its pair', () => {
    const answer = { answer: 'A', sources: [], insufficient_context: true, evidence_level: 'none' as const, limitation: null, retrieved_chunk_ids: [], rejected_citations: [] };
    const message = (id: string, role: 'user' | 'assistant', content: string) => ({
      id,
      role,
      content,
      created_at: '2026-12-10T09:00:00Z',
      answer: role === 'assistant' ? answer : null,
      feedback: null,
    });

    const entries = entriesOf({
      id: 'c1',
      title: null,
      created_at: '2026-12-10T09:00:00Z',
      updated_at: '2026-12-10T09:00:00Z',
      message_count: 5,
      messages: [message('m1', 'user', 'First'), message('m2', 'assistant', 'A'), message('m3', 'assistant', 'orphan'), message('m4', 'user', 'Second'), message('m5', 'assistant', 'A')],
    });

    expect(entries.map((entry) => entry.question)).toEqual(['Second', 'First']);
    // The stored message is what a rating is attached to.
    expect(entries.map((entry) => entry.answer.message_id)).toEqual(['m5', 'm2']);
  });
});

describe('library', () => {
  it('lists the approved documents with their kind, attribution and terms', async () => {
    await open(createMockClient({ delayMs: 0, role: 'admin' }), '/library');

    const list = await screen.findByRole('list', { name: 'Documents' });
    expect(within(list).getAllByRole('listitem')).toHaveLength(libraryDocuments.length);

    const guide = within(list).getByRole('heading', { name: 'Sample Charter Guide (mock data)' }).closest('li')!;
    expect(guide).toHaveTextContent('PDF · General reference · General collection · version 2');
    expect(guide).toHaveTextContent('© Example Institute, 2024 (invented for the mock)');
    expect(guide).toHaveTextContent('Free to share for teaching with attribution (invented for the mock).');
  });

  it('says when no attribution or terms are recorded, rather than leaving a gap', async () => {
    await open(createMockClient({ delayMs: 0, role: 'admin' }), '/library');

    const template = (await screen.findByRole('heading', { name: 'Sample Charter Template (mock data)' })).closest('li')!;
    expect(within(template).getAllByText('None recorded')).toHaveLength(2);
  });

  it('filters by collection, asking the backend for that collection', async () => {
    const client = createMockClient({ delayMs: 0, role: 'admin' });
    const list = vi.spyOn(client, 'listDocuments');
    const user = await open(client, '/library');
    await screen.findByRole('list', { name: 'Documents' });

    await user.click(screen.getByRole('button', { name: 'School collection' }));

    await waitFor(() => expect(list).toHaveBeenLastCalledWith(expect.objectContaining({ collection: 'school' })));
    await waitFor(() =>
      expect(within(screen.getByRole('list', { name: 'Documents' })).getAllByRole('listitem')).toHaveLength(
        libraryDocuments.filter((document) => document.collection === 'school').length,
      ),
    );
    expect(screen.getByRole('button', { name: 'School collection' })).toHaveAttribute('aria-pressed', 'true');
    expect(screen.queryByText('Sample Charter Guide (mock data)')).not.toBeInTheDocument();
  });

  it('shows a failure to load as a failure, not as an empty library', async () => {
    const client = createMockClient({ delayMs: 0, role: 'admin' });
    vi.spyOn(client, 'listDocuments').mockRejectedValue(new AssistantApiError('retrieval_failed', '', 503));

    await open(client, '/library');

    expect(await screen.findByRole('alert')).toHaveTextContent('The library couldn’t be loaded');
    expect(screen.queryByText(/No approved document/)).not.toBeInTheDocument();
  });
});

describe('the side panel', () => {
  it('lists recent conversations and opens one on the Ask page', async () => {
    const client = createMockClient({ delayMs: 0 });
    await withHistory(client);
    const user = await open(client, '/library');

    const recent = await screen.findByRole('navigation', { name: 'Recent conversations' });
    const items = within(recent).getAllByRole('button');
    expect(items.map((item) => item.textContent)).toEqual([
      'What does a project charter contain?',
      'How is a risk register structured?',
    ]);

    await user.click(items[1]);

    await waitFor(() => expect(window.location.pathname).toBe('/'));
    expect(screen.getByRole('heading', { name: 'How is a risk register structured?' })).toBeVisible();
  });

  it('shows a conversation there once its first question is answered', async () => {
    const user = await open(createMockClient({ delayMs: 0 }));
    expect(screen.queryByRole('navigation', { name: 'Recent conversations' })).not.toBeInTheDocument();

    await user.type(screen.getByLabelText('Your question'), 'A new question');
    await user.click(screen.getByRole('button', { name: 'Ask' }));

    const recent = await screen.findByRole('navigation', { name: 'Recent conversations' });
    expect(within(recent).getByRole('button', { name: 'Recent: A new question' })).toHaveAttribute('aria-current', 'true');
  });

  it('starts a new conversation from anywhere', async () => {
    const client = createMockClient({ delayMs: 0 });
    await withHistory(client);
    const user = await open(client, '/history');
    await user.click(await screen.findByRole('button', { name: 'Open “How is a risk register structured?”' }));
    await waitFor(() => expect(window.location.pathname).toBe('/'));

    await user.click(screen.getByRole('button', { name: 'New conversation' }));

    expect(screen.getByLabelText('Your question')).toBeVisible();
    expect(screen.queryByRole('log', { name: 'Conversation' })).not.toBeInTheDocument();
  });

  it('has no list, and breaks nothing, when the list cannot be fetched', async () => {
    const client = createMockClient({ delayMs: 0 });
    vi.spyOn(client, 'listConversations').mockRejectedValue(new AssistantApiError('storage_unavailable', '', 503));

    await open(client);

    expect(screen.getByLabelText('Your question')).toBeInTheDocument();
    expect(screen.queryByRole('navigation', { name: 'Recent conversations' })).not.toBeInTheDocument();
  });
});
