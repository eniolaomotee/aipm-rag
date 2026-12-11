import { describe, expect, it, vi } from 'vitest';
import { createHttpClient } from './httpClient';
import { sufficientAnswer } from './mock/fixtures';
import { parseConversationDetail, parseProgress, parseUser } from './parse';
import { AssistantApiError, type Progress } from './types';

/**
 * The planned routes of the backend's docs/api.md ("Planned"), as the HTTP
 * adapter speaks them. The backend has not built them; these tests hold the
 * adapter to the document.
 */

function json(body: unknown, status = 200, headers: Record<string, string> = {}): Response {
  return new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json', ...headers } });
}

function failed(code: string, status: number, headers: Record<string, string> = {}): Response {
  return json({ error: { code, message: 'A fixed message.', request_id: 'req-1' } }, status, headers);
}

function events(...blocks: Array<[string, unknown]>): Response {
  const text = blocks.map(([event, data]) => `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`).join('');
  return new Response(text, { status: 200, headers: { 'Content-Type': 'text/event-stream' } });
}

type Call = [string, RequestInit];

function clientWith(...responses: Response[]) {
  const queue = [...responses];
  const fetchMock = vi.fn(async () => queue.shift() ?? json({}, 500));
  const client = createHttpClient({ fetch: fetchMock as unknown as typeof fetch, getToken: () => 'token-1' });
  const call = (index = 0) => fetchMock.mock.calls[index] as unknown as Call;
  return { client, fetchMock, call };
}

async function failure(promise: Promise<unknown>): Promise<AssistantApiError> {
  const error = await promise.then(
    () => null,
    (caught) => caught,
  );
  expect(error).toBeInstanceOf(AssistantApiError);
  return error as AssistantApiError;
}

const CONVERSATION = {
  id: '6f1c',
  title: 'Project charter',
  created_at: '2026-12-09T21:10:00Z',
  updated_at: '2026-12-09T21:14:31Z',
  message_count: 2,
};

const FEEDBACK = {
  message_id: 'a2',
  rating: 'up',
  reason: null,
  created_at: '2026-12-09T21:15:02Z',
  updated_at: '2026-12-09T21:15:02Z',
};

describe('sign-in', () => {
  it('sends the token on every route except the liveness check', async () => {
    const { client, call } = clientWith(json({ status: 'ok' }), json({ status: 'ready', checks: {} }), json(sufficientAnswer));

    await client.health();
    await client.ask('A question');

    expect(new Headers(call(0)[1].headers).has('Authorization')).toBe(false);
    expect(call(0)[0]).toBe('/api/health');
    expect(new Headers(call(1)[1].headers).get('Authorization')).toBe('Bearer token-1');
    expect(new Headers(call(2)[1].headers).get('Authorization')).toBe('Bearer token-1');
  });

  it('asks for the token before each request, so a renewed one is used', async () => {
    const tokens = ['first', 'second'];
    const fetchMock = vi.fn(async () => json({ documents: [], next_cursor: null }));
    const client = createHttpClient({ fetch: fetchMock as unknown as typeof fetch, getToken: async () => tokens.shift()! });

    await client.listDocuments();
    await client.listDocuments();

    const sent = fetchMock.mock.calls.map((call) => new Headers((call as unknown as Call)[1].headers).get('Authorization'));
    expect(sent).toEqual(['Bearer first', 'Bearer second']);
  });

  it('sends no Authorization header when nobody is signed in', async () => {
    const fetchMock = vi.fn(async () => failed('unauthenticated', 401));
    const client = createHttpClient({ fetch: fetchMock as unknown as typeof fetch, getToken: () => null });

    const error = await failure(client.me());

    expect(error.code).toBe('unauthenticated');
    expect(new Headers((fetchMock.mock.calls[0] as unknown as Call)[1].headers).has('Authorization')).toBe(false);
  });

  it.each([
    ['unauthenticated', 401, 'unauthenticated'],
    ['forbidden', 403, 'forbidden'],
    ['auth_unavailable', 503, 'auth_unavailable'],
    ['storage_unavailable', 503, 'storage_unavailable'],
    ['conversation_not_found', 404, 'not_found'],
    ['message_not_found', 404, 'not_found'],
    ['question_in_progress', 409, 'question_in_progress'],
  ])('reads the planned code %s', async (code, status, expected) => {
    const { client } = clientWith(failed(code, status));

    const error = await failure(client.me());

    expect(error.code).toBe(expected);
    expect(error.status).toBe(status);
    expect(error.requestId).toBe('req-1');
  });

  it('reads a 401 or 403 written by something in front of the backend', async () => {
    const { client } = clientWith(new Response('<html>Sign in</html>', { status: 401 }), new Response('', { status: 403 }));

    expect((await failure(client.me())).code).toBe('unauthenticated');
    expect((await failure(client.me())).code).toBe('forbidden');
  });

  it('reads the wait of rate_limited, which can be far longer than that of busy', async () => {
    const { client } = clientWith(failed('rate_limited', 429, { 'Retry-After': '1800' }));

    const error = await failure(client.ask('A question'));

    expect(error.code).toBe('rate_limited');
    expect(error.retryAfterS).toBe(1800);
  });

  it('says a backend that wants a sign-in for readiness is running, not down', async () => {
    const { client } = clientWith(json({ status: 'ok' }), failed('unauthenticated', 401));

    expect(await client.health()).toEqual({ status: 'unknown' });
  });

  it('reads the planned storage check of readiness', async () => {
    const notReady = {
      status: 'not_ready',
      checks: {
        database: { ok: true },
        model: { ok: true },
        storage: { ok: false, reason: 'the application database has not been migrated' },
      },
    };
    const { client } = clientWith(json({ status: 'ok' }), json(notReady, 503));

    expect(await client.health()).toEqual({ status: 'unavailable', problem: 'storage' });
  });

  it('parses the user and refuses a role it does not know', () => {
    const user = { id: 'u1', email: 'student@example.edu', name: null, role: 'student' };

    // A backend that signs in by link only does not say whether a password is set.
    expect(parseUser(user)).toEqual({ ...user, has_password: null });
    expect(parseUser({ ...user, has_password: true }).has_password).toBe(true);
    expect(() => parseUser({ ...user, role: 'owner' })).toThrow(AssistantApiError);
  });
});

describe('conversations', () => {
  it('creates one with a title, or with an empty object when there is none', async () => {
    const { client, call } = clientWith(json(CONVERSATION, 201), json({ ...CONVERSATION, title: null }, 201));

    expect(await client.createConversation('Project charter')).toEqual(CONVERSATION);
    await client.createConversation();

    expect(call(0)[0]).toBe('/api/conversations');
    expect(call(0)[1].method).toBe('POST');
    expect(JSON.parse(call(0)[1].body as string)).toEqual({ title: 'Project charter' });
    expect(JSON.parse(call(1)[1].body as string)).toEqual({});
  });

  it('lists a page and passes limit and cursor on', async () => {
    const { client, call } = clientWith(json({ conversations: [CONVERSATION], next_cursor: 'c2' }));

    const page = await client.listConversations({ limit: 5, cursor: 'c1' });

    expect(page).toEqual({ items: [CONVERSATION], nextCursor: 'c2' });
    expect(call(0)[0]).toBe('/api/conversations?limit=5&cursor=c1');
  });

  it('reads a conversation with its messages, answers and feedback', async () => {
    const detail = {
      ...CONVERSATION,
      messages: [
        { id: 'a1', role: 'user', content: 'A question', created_at: CONVERSATION.updated_at, answer: null, feedback: null },
        {
          id: 'a2',
          role: 'assistant',
          content: sufficientAnswer.answer,
          created_at: CONVERSATION.updated_at,
          answer: sufficientAnswer,
          feedback: FEEDBACK,
        },
      ],
    };
    const { client, call } = clientWith(json(detail));

    expect(await client.getConversation('6f1c')).toEqual(detail);
    expect(call(0)[0]).toBe('/api/conversations/6f1c');
  });

  it('refuses an assistant message without its answer', () => {
    const message = { id: 'a2', role: 'assistant', content: 'Text', created_at: 'now', answer: null, feedback: null };

    expect(() => parseConversationDetail({ ...CONVERSATION, messages: [message] })).toThrow(AssistantApiError);
  });

  it('deletes one, reading nothing from the empty reply', async () => {
    const { client, call } = clientWith(new Response(null, { status: 204 }));

    await expect(client.deleteConversation('6f1c')).resolves.toBeUndefined();
    expect(call(0)[1].method).toBe('DELETE');
  });

  it('escapes an identifier in a path', async () => {
    const { client, call } = clientWith(new Response(null, { status: 204 }));

    await client.deleteConversation('a/b?c');

    expect(call(0)[0]).toBe('/api/conversations/a%2Fb%3Fc');
  });

  it('asks a follow-up in a conversation and keeps the planned fields of the answer', async () => {
    const stored = { ...sufficientAnswer, conversation_id: '6f1c', message_id: 'a2', retrieval_query: 'A fuller question' };
    const { client, call } = clientWith(json(stored));

    const answer = await client.ask('Explain that more simply', { conversationId: '6f1c' });

    expect(answer).toEqual(stored);
    expect(JSON.parse(call(0)[1].body as string)).toEqual({ question: 'Explain that more simply', conversation_id: '6f1c' });
  });
});

describe('feedback', () => {
  it('sends a rating, and a reason only when one is given', async () => {
    const { client, call } = clientWith(json(FEEDBACK), json({ ...FEEDBACK, rating: 'down', reason: 'Too short.' }));

    expect(await client.setFeedback('a2', 'up')).toEqual(FEEDBACK);
    await client.setFeedback('a2', 'down', 'Too short.');

    expect(call(0)[0]).toBe('/api/messages/a2/feedback');
    expect(call(0)[1].method).toBe('PUT');
    expect(JSON.parse(call(0)[1].body as string)).toEqual({ rating: 'up' });
    expect(JSON.parse(call(1)[1].body as string)).toEqual({ rating: 'down', reason: 'Too short.' });
  });

  it('removes a rating', async () => {
    const { client, call } = clientWith(new Response(null, { status: 204 }));

    await client.clearFeedback('a2');

    expect(call(0)).toMatchObject(['/api/messages/a2/feedback', { method: 'DELETE' }]);
  });

  it('lists feedback for an admin, filtered by rating', async () => {
    const entry = { ...FEEDBACK, id: 'f3', question: 'A question', retrieval_query: 'A question', answer: sufficientAnswer };
    const { client, call } = clientWith(json({ feedback: [entry], next_cursor: null }));

    expect(await client.listAdminFeedback({ rating: 'down' })).toEqual({ items: [entry], nextCursor: null });
    expect(call(0)[0]).toBe('/api/admin/feedback?rating=down');
  });
});

describe('library', () => {
  it('lists documents, filtered by collection', async () => {
    const document = {
      document_id: 'pm-general/meeting',
      title: 'Meeting.pdf',
      file_type: 'pdf',
      source_type: 'general',
      collection: 'general',
      attribution: null,
      usage_conditions: null,
      version_number: 1,
    };
    const { client, call } = clientWith(json({ documents: [document], next_cursor: null }));

    expect(await client.listDocuments({ collection: 'general' })).toEqual({ items: [document], nextCursor: null });
    expect(call(0)[0]).toBe('/api/documents?collection=general');
  });

  it('refuses a list that is not a list', async () => {
    const { client } = clientWith(json({ documents: 'none', next_cursor: null }));

    expect((await failure(client.listDocuments())).code).toBe('invalid_response');
  });
});

describe('progress events', () => {
  const STREAM: Array<[string, unknown]> = [
    ['queued', { position: 2 }],
    ['queued', { position: 1 }],
    ['stage', { stage: 'searching', attempt: 1 }],
    ['stage', { stage: 'writing', attempt: 2 }],
    ['answer', sufficientAnswer],
  ];

  it('reports the queue and the stages, then returns the answer', async () => {
    const { client, call } = clientWith(events(...STREAM));
    const seen: Progress[] = [];

    const answer = await client.ask('A question', { onProgress: (progress) => seen.push(progress) });

    expect(answer).toEqual(sufficientAnswer);
    expect(seen).toEqual([
      { kind: 'queued', position: 2 },
      { kind: 'queued', position: 1 },
      { kind: 'stage', stage: 'searching', attempt: 1 },
      { kind: 'stage', stage: 'writing', attempt: 2 },
    ]);
    expect(call(0)[0]).toBe('/api/ask/events');
    expect(new Headers(call(0)[1].headers).get('Accept')).toBe('text/event-stream');
  });

  it('asks through the plain route when the caller wants no progress', async () => {
    const { client, call } = clientWith(json(sufficientAnswer));

    await client.ask('A question');

    expect(call(0)[0]).toBe('/api/ask');
  });

  it('ignores a stage and an event it does not know', async () => {
    const { client } = clientWith(
      events(['stage', { stage: 'translating', attempt: 1 }], ['heartbeat', { n: 1 }], ['answer', sufficientAnswer]),
    );
    const onProgress = vi.fn();

    expect(await client.ask('A question', { onProgress })).toEqual(sufficientAnswer);
    expect(onProgress).not.toHaveBeenCalled();
    expect(parseProgress('stage', { stage: 'translating' })).toBeNull();
  });

  it('turns an error event into the error the plain route would have given', async () => {
    const { client } = clientWith(
      events(
        ['stage', { stage: 'searching', attempt: 1 }],
        ['error', { status: 502, error: { code: 'invalid_model_output', message: 'Unusable.', request_id: 'req-9' } }],
      ),
    );

    const error = await failure(client.ask('A question', { onProgress: () => undefined }));

    expect(error).toMatchObject({ code: 'generation_failed', status: 502, requestId: 'req-9' });
  });

  it('treats a stream that ends without an answer as a network failure, never as an answer', async () => {
    const { client } = clientWith(events(['stage', { stage: 'writing', attempt: 1 }]));

    const error = await failure(client.ask('A question', { onProgress: () => undefined }));

    expect(error.code).toBe('network_error');
  });

  it('reads a refusal before work starts as an ordinary error', async () => {
    const { client } = clientWith(failed('busy', 503, { 'Retry-After': '7' }));

    const error = await failure(client.ask('A question', { onProgress: () => undefined }));

    expect(error).toMatchObject({ code: 'busy', retryAfterS: 7 });
  });

  it('does not mistake a missing conversation for a missing route', async () => {
    const { client, fetchMock } = clientWith(failed('conversation_not_found', 404));

    const error = await failure(client.ask('A question', { conversationId: 'gone', onProgress: () => undefined }));

    expect(error.code).toBe('not_found');
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it('falls back to the plain route on a backend without the events route, and remembers', async () => {
    const { client, call, fetchMock } = clientWith(
      json({ detail: 'Not Found' }, 404),
      json(sufficientAnswer),
      json(sufficientAnswer),
    );
    const onProgress = vi.fn();

    expect(await client.ask('First', { onProgress })).toEqual(sufficientAnswer);
    await client.ask('Second', { onProgress });

    expect(fetchMock.mock.calls.map((_, index) => call(index)[0])).toEqual(['/api/ask/events', '/api/ask', '/api/ask']);
    expect(onProgress).not.toHaveBeenCalled();
  });

  it('refuses an answer event that is not a valid answer', async () => {
    const { client } = clientWith(events(['answer', { answer: 'Text only' }]));

    const error = await failure(client.ask('A question', { onProgress: () => undefined }));

    expect(error.code).toBe('invalid_response');
  });
});
