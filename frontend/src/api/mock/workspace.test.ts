import { describe, expect, it } from 'vitest';
import {
  parseAdminFeedbackPage,
  parseAnswer,
  parseConversation,
  parseConversationDetail,
  parseDocumentPage,
  parseFeedback,
  parseUser,
} from '../parse';
import type { Progress } from '../types';
import { createMockClient } from './mockClient';

/** As the HTTP adapter would see it: through JSON and the same validation. */
const wire = <T,>(value: T): unknown => JSON.parse(JSON.stringify(value));

describe('mock adapter, planned routes', () => {
  // The mock is only useful while it obeys the same contract as the backend.
  it('returns shapes that pass the same validation as real responses', async () => {
    const client = createMockClient({ delayMs: 0, role: 'admin' });

    const conversation = await client.createConversation();
    const answer = await client.ask('What does a project charter contain?', { conversationId: conversation.id });
    const feedback = await client.setFeedback(answer.message_id!, 'down', 'Too short.');
    const detail = await client.getConversation(conversation.id);
    const admin = await client.listAdminFeedback();
    const documents = await client.listDocuments();

    expect(parseUser(wire(await client.me()))).toEqual(await client.me());
    expect(parseConversation(wire(conversation))).toEqual(conversation);
    expect(parseAnswer(wire(answer))).toEqual(answer);
    expect(parseFeedback(wire(feedback))).toEqual(feedback);
    expect(parseConversationDetail(wire(detail))).toEqual(detail);
    expect(parseAdminFeedbackPage(wire({ feedback: admin.items, next_cursor: admin.nextCursor }))).toEqual(admin);
    expect(parseDocumentPage(wire({ documents: documents.items, next_cursor: documents.nextCursor }))).toEqual(documents);
  });

  it('stores a question and its answer as a pair, and titles the conversation from the first question', async () => {
    const client = createMockClient({ delayMs: 0 });
    const { id } = await client.createConversation();

    const first = await client.ask('What does a project charter contain?', { conversationId: id });
    const second = await client.ask('Explain that more simply', { conversationId: id });
    const detail = await client.getConversation(id);

    expect(detail.title).toBe('What does a project charter contain?');
    expect(detail.message_count).toBe(4);
    expect(detail.messages.map((message) => message.role)).toEqual(['user', 'assistant', 'user', 'assistant']);
    expect(detail.messages[1].id).toBe(first.message_id);
    expect(detail.messages[3].answer).toEqual(second);
  });

  it('searches for a follow-up as a question that stands on its own', async () => {
    const client = createMockClient({ delayMs: 0 });
    const { id } = await client.createConversation();

    const first = await client.ask('What does a project charter contain?', { conversationId: id });
    const second = await client.ask('Explain that more simply', { conversationId: id });

    expect(first.retrieval_query).toBe('What does a project charter contain?');
    expect(second.retrieval_query).toContain('What does a project charter contain?');
    expect(second.answer).not.toBe(first.answer);
  });

  it('stores nothing for a question asked outside a conversation, or one that fails', async () => {
    const client = createMockClient({ delayMs: 0 });
    const { id } = await client.createConversation();

    const alone = await client.ask('A question');
    client.setScenario('generation_failed');
    await expect(client.ask('A question', { conversationId: id })).rejects.toMatchObject({ code: 'generation_failed' });
    client.setScenario('sufficient');

    expect(alone.conversation_id).toBeNull();
    expect(alone.message_id).toBeNull();
    expect((await client.getConversation(id)).messages).toEqual([]);
  });

  it('refuses a conversation that does not exist, and one that has been deleted', async () => {
    const client = createMockClient({ delayMs: 0 });
    const { id } = await client.createConversation();
    await client.deleteConversation(id);

    await expect(client.getConversation(id)).rejects.toMatchObject({ code: 'not_found' });
    await expect(client.deleteConversation(id)).rejects.toMatchObject({ code: 'not_found' });
    await expect(client.ask('A question', { conversationId: id })).rejects.toMatchObject({ code: 'not_found' });
  });

  it('lists conversations most recently updated first, in pages', async () => {
    const client = createMockClient({ delayMs: 0 });
    const a = await client.createConversation('A');
    const b = await client.createConversation('B');
    await client.createConversation('C');
    await client.ask('A question', { conversationId: a.id });

    const first = await client.listConversations({ limit: 2 });
    const rest = await client.listConversations({ limit: 2, cursor: first.nextCursor! });

    expect(first.items.map((conversation) => conversation.title)).toEqual(['A', 'C']);
    expect(rest.items.map((conversation) => conversation.id)).toEqual([b.id]);
    expect(rest.nextCursor).toBeNull();
    await expect(client.listConversations({ limit: 0 })).rejects.toMatchObject({ code: 'invalid_request' });
  });

  it('keeps one rating per answer: a second replaces it, and no reason clears the reason', async () => {
    const client = createMockClient({ delayMs: 0 });
    const { id } = await client.createConversation();
    const { message_id } = await client.ask('A question', { conversationId: id });

    await client.setFeedback(message_id!, 'down', 'Too short.');
    const replaced = await client.setFeedback(message_id!, 'up');

    expect(replaced).toMatchObject({ rating: 'up', reason: null });
    expect((await client.getConversation(id)).messages[1].feedback).toEqual(replaced);

    await client.clearFeedback(message_id!);
    expect((await client.getConversation(id)).messages[1].feedback).toBeNull();
  });

  it('accepts feedback on an answer only, never on a question', async () => {
    const client = createMockClient({ delayMs: 0 });
    const { id } = await client.createConversation();
    await client.ask('A question', { conversationId: id });
    const [question] = (await client.getConversation(id)).messages;

    await expect(client.setFeedback(question.id, 'up')).rejects.toMatchObject({ code: 'not_found' });
    await expect(client.setFeedback('no-such-message', 'up')).rejects.toMatchObject({ code: 'not_found' });
  });

  it('shows feedback to an admin only, without saying who gave it', async () => {
    const client = createMockClient({ delayMs: 0 });
    const { id } = await client.createConversation();
    const { message_id } = await client.ask('A question', { conversationId: id });
    await client.setFeedback(message_id!, 'down', 'It left out the stakeholders.');

    await expect(client.listAdminFeedback()).rejects.toMatchObject({ code: 'forbidden' });

    client.setRole('admin');
    const [entry] = (await client.listAdminFeedback()).items;

    expect(entry).toMatchObject({ rating: 'down', question: 'A question', reason: 'It left out the stakeholders.' });
    expect(JSON.stringify(entry)).not.toContain('student@example.edu');
    expect(JSON.stringify(entry)).not.toContain(id);
    expect((await client.listAdminFeedback({ rating: 'up' })).items).toEqual([]);
  });

  it('lists the library by title and filters it by collection', async () => {
    const client = createMockClient({ delayMs: 0, role: 'admin' });

    const all = (await client.listDocuments()).items;
    const school = (await client.listDocuments({ collection: 'school' })).items;

    expect(all.map((document) => document.title)).toEqual([...all.map((document) => document.title)].sort());
    expect(school.length).toBeGreaterThan(0);
    expect(school.every((document) => document.collection === 'school')).toBe(true);
  });

  it('reports the stages before the answer, and the queue first when it waits', async () => {
    const client = createMockClient({ delayMs: 0, scenario: 'queued' });
    const seen: Progress[] = [];

    await client.ask('A question', { onProgress: (progress) => seen.push(progress) });

    expect(seen.slice(0, 2)).toEqual([
      { kind: 'queued', position: 2 },
      { kind: 'queued', position: 1 },
    ]);
    expect(seen.slice(2).map((step) => (step.kind === 'stage' ? step.stage : step.kind))).toEqual([
      'searching',
      'reading',
      'writing',
      'checking_citations',
    ]);
  });

  it('repeats the stages after the search when the model is asked again', async () => {
    const client = createMockClient({ delayMs: 0, scenario: 'second_attempt' });
    const seen: Progress[] = [];

    await client.ask('A question', { onProgress: (progress) => seen.push(progress) });

    const second = seen.filter((step) => step.kind === 'stage' && step.attempt === 2);
    expect(second.map((step) => (step.kind === 'stage' ? step.stage : ''))).toEqual([
      'reading',
      'writing',
      'checking_citations',
    ]);
  });

  it('reports nothing before a refusal', async () => {
    const client = createMockClient({ delayMs: 0, scenario: 'rate_limited' });
    const seen: Progress[] = [];

    await expect(client.ask('A question', { onProgress: (progress) => seen.push(progress) })).rejects.toMatchObject({
      code: 'rate_limited',
      retryAfterS: 1200,
    });
    expect(seen).toEqual([]);
  });

  it('fails every stored route when signed out or when storage is down', async () => {
    const client = createMockClient({ delayMs: 0, scenario: 'signed_out' });

    await expect(client.me()).rejects.toMatchObject({ code: 'unauthenticated' });
    await expect(client.listConversations()).rejects.toMatchObject({ code: 'unauthenticated' });

    client.setScenario('storage_unavailable');
    await expect(client.createConversation()).rejects.toMatchObject({ code: 'storage_unavailable' });
    expect(await client.health()).toEqual({ status: 'unavailable', problem: 'storage' });
  });
});
