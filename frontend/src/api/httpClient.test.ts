import { describe, expect, it, vi } from 'vitest';
import {
  BUSY_RETRY_FALLBACK_S,
  createHttpClient,
  DEFAULT_HEALTH_TIMEOUT_MS,
  DEFAULT_READY_TIMEOUT_MS,
  retryAfterSeconds,
} from './httpClient';
import { declinedAnswer } from './mock/fixtures';
import { sufficientAnswer } from './mock/fixtures';
import { AssistantApiError } from './types';

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
}

function clientReturning(response: Response | Error) {
  const fetchMock = vi.fn(async () => {
    if (response instanceof Error) throw response;
    return response;
  });
  return { client: createHttpClient({ fetch: fetchMock as unknown as typeof fetch }), fetchMock };
}

async function failure(promise: Promise<unknown>): Promise<AssistantApiError> {
  const error = await promise.then(
    () => null,
    (caught) => caught,
  );
  expect(error).toBeInstanceOf(AssistantApiError);
  return error as AssistantApiError;
}

describe('ask', () => {
  it('posts the question and returns the parsed answer', async () => {
    const { client, fetchMock } = clientReturning(jsonResponse(sufficientAnswer));

    const answer = await client.ask('What does a project charter contain?', { k: 3 });

    expect(answer).toEqual(sufficientAnswer);
    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe('/api/ask');
    expect(init.method).toBe('POST');
    expect(JSON.parse(init.body as string)).toEqual({ question: 'What does a project charter contain?', k: 3 });
  });

  it('leaves k out when the caller does not set it, so the backend default applies', async () => {
    const { client, fetchMock } = clientReturning(jsonResponse(sufficientAnswer));

    await client.ask('A question');

    const [, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(JSON.parse(init.body as string)).toEqual({ question: 'A question' });
  });

  it('prefixes the base URL without doubling the slash', async () => {
    const fetchMock = vi.fn(async () => jsonResponse(sufficientAnswer));
    const client = createHttpClient({ baseUrl: 'http://api.test/', fetch: fetchMock as unknown as typeof fetch });

    await client.ask('A question');

    expect((fetchMock.mock.calls[0] as unknown as [string])[0]).toBe('http://api.test/ask');
  });

  // The codes in the backend's `_FAILURES` table and `describe_failure`.
  it.each([
    ['invalid_question', 422, 'invalid_input'],
    ['invalid_request', 422, 'invalid_request'],
    ['busy', 503, 'busy'],
    ['retrieval_unavailable', 503, 'retrieval_failed'],
    ['model_unavailable', 503, 'model_unavailable'],
    ['invalid_citation', 502, 'generation_failed'],
    ['invalid_model_output', 502, 'generation_failed'],
    ['generation_failed', 502, 'generation_failed'],
    ['configuration_error', 500, 'configuration_error'],
    ['internal_error', 500, 'internal_error'],
  ] as const)('maps the backend code %s (%i) to %s', async (backendCode, status, code) => {
    const { client } = clientReturning(
      jsonResponse({ error: { code: backendCode, message: 'What happened.', request_id: 'abc123' } }, status),
    );

    const error = await failure(client.ask('A question'));

    expect(error.code).toBe(code);
    expect(error.message).toBe('What happened.');
    expect(error.status).toBe(status);
    expect(error.requestId).toBe('abc123');
  });

  it('claims nothing specific for an error it does not recognise', async () => {
    // For example a proxy's own page, or a code added to the backend later.
    const plain = clientReturning(new Response('Bad Gateway', { status: 502 }));
    expect((await failure(plain.client.ask('A question'))).code).toBe('unknown');

    const strange = clientReturning(jsonResponse({ error: { code: 'something_new', message: 'x' } }, 500));
    expect((await failure(strange.client.ask('A question'))).code).toBe('unknown');

    const unprocessable = clientReturning(jsonResponse({ detail: [{ msg: 'field required' }] }, 422));
    expect((await failure(unprocessable.client.ask('A question'))).code).toBe('invalid_input');
  });

  // Vite's proxy answers a bare 500 when it cannot connect; other proxies a
  // bare 502, 503 or 504. The backend itself never sends an empty error.
  it.each([500, 502, 503, 504])('reports an empty-bodied %i as a gateway failure', async (status) => {
    const { client } = clientReturning(new Response('', { status, headers: { 'Content-Type': 'text/plain' } }));

    const error = await failure(client.ask('A question'));

    expect(error.code).toBe('gateway_error');
    expect(error.status).toBe(status);
  });

  it('does not treat a structured backend 5xx as a connection or gateway failure', async () => {
    for (const [code, status, expected] of [
      ['model_unavailable', 503, 'model_unavailable'],
      ['retrieval_unavailable', 503, 'retrieval_failed'],
      ['internal_error', 500, 'internal_error'],
      ['configuration_error', 500, 'configuration_error'],
    ] as const) {
      const { client } = clientReturning(jsonResponse({ error: { code, message: 'm', request_id: 'r' } }, status));
      const error = await failure(client.ask('A question'));

      expect(error.code).toBe(expected);
      expect(error.code).not.toBe('network_error');
      expect(error.code).not.toBe('gateway_error');
    }
  });

  it('does not treat an empty 4xx as a gateway failure', async () => {
    const { client } = clientReturning(new Response('', { status: 404 }));
    expect((await failure(client.ask('A question'))).code).toBe('unknown');
  });

  // A failure says nothing about the documents, whatever its body looks like.
  it.each([500, 502, 503, 504])(
    'never reads a %i as "not enough evidence", even with a declined answer in its body',
    async (status) => {
      const { client } = clientReturning(jsonResponse(declinedAnswer, status));

      const outcome = await client.ask('A question').then(
        (answer) => ({ answer }),
        (error: unknown) => ({ error }),
      );

      expect(outcome).not.toHaveProperty('answer');
      expect((outcome as { error: AssistantApiError }).error).toBeInstanceOf(AssistantApiError);
      expect((outcome as { error: AssistantApiError }).error.status).toBe(status);
    },
  );

  it('accepts the example response in the backend’s docs/api.md', async () => {
    const documented = {
      answer:
        'The paper introduces four stages of meeting management: planning, preparation, process management, and follow-up.',
      sources: [
        {
          chunk_id: 50,
          document_id: 'pm-general/got-to-have-meeting',
          document_title: 'GotToHaveMeeting.pdf',
          page: 2,
          chunk_index: 1,
          version_number: 1,
          source_type: 'general',
          collection: 'general',
          attribution: 'Copyright ©2005 …',
          usage_conditions: 'Source-stated terms: …',
        },
      ],
      insufficient_context: false,
      evidence_level: 'sufficient',
      limitation: null,
      retrieved_chunk_ids: [50, 54, 55, 63, 68],
      rejected_citations: [],
    };
    const { client } = clientReturning(jsonResponse(documented));

    expect(await client.ask('A question')).toEqual(documented);
  });

  describe('busy', () => {
    const busy = (headers: Record<string, string> = {}) =>
      new Response(JSON.stringify({ error: { code: 'busy', message: 'Busy.', request_id: 'r1' } }), {
        status: 503,
        headers: { 'Content-Type': 'application/json', ...headers },
      });

    it('carries the wait the backend asked for in Retry-After', async () => {
      const { client } = clientReturning(busy({ 'Retry-After': '10' }));

      const error = await failure(client.ask('A question'));

      expect(error.code).toBe('busy');
      expect(error.retryAfterS).toBe(10);
    });

    it('falls back to a safe wait when the header is missing or unreadable', async () => {
      const missing = await failure(clientReturning(busy()).client.ask('A question'));
      expect(missing.retryAfterS).toBe(BUSY_RETRY_FALLBACK_S);

      const garbage = await failure(clientReturning(busy({ 'Retry-After': 'soon' })).client.ask('A question'));
      expect(garbage.retryAfterS).toBe(BUSY_RETRY_FALLBACK_S);
    });

    it('sets no wait on other errors, even if a header is present', async () => {
      const { client } = clientReturning(
        new Response(JSON.stringify({ error: { code: 'model_unavailable', message: 'm', request_id: 'r' } }), {
          status: 503,
          headers: { 'Retry-After': '30' },
        }),
      );

      expect((await failure(client.ask('A question'))).retryAfterS).toBeUndefined();
    });

    it('reads seconds or a date, and keeps the wait within bounds', () => {
      const now = Date.parse('2026-12-09T10:00:00Z');

      expect(retryAfterSeconds('10')).toBe(10);
      expect(retryAfterSeconds(' 7 ')).toBe(7);
      expect(retryAfterSeconds('Wed, 09 Dec 2026 10:00:20 GMT', now)).toBe(20);
      // Never zero (a tight retry loop), never absurdly long.
      expect(retryAfterSeconds('0')).toBe(1);
      expect(retryAfterSeconds('Wed, 09 Dec 2026 09:00:00 GMT', now)).toBe(1);
      expect(retryAfterSeconds('86400')).toBe(120);
      expect(retryAfterSeconds(null)).toBe(BUSY_RETRY_FALLBACK_S);
      expect(retryAfterSeconds('')).toBe(BUSY_RETRY_FALLBACK_S);
      expect(retryAfterSeconds('-5')).toBe(BUSY_RETRY_FALLBACK_S);
      expect(retryAfterSeconds('1.5')).toBe(BUSY_RETRY_FALLBACK_S);
    });
  });

  it('reports a backend the development proxy cannot reach as a network error', async () => {
    const { client } = clientReturning(
      jsonResponse(
        { error: { code: 'backend_unreachable', message: 'The development server could not reach the backend.', request_id: '' } },
        502,
      ),
    );

    const error = await failure(client.ask('A question'));

    expect(error.code).toBe('network_error');
    expect(error.requestId).toBeUndefined();
  });

  it('reports an unreachable backend as a network error', async () => {
    const { client } = clientReturning(new TypeError('Failed to fetch'));

    expect((await failure(client.ask('A question'))).code).toBe('network_error');
  });

  it('refuses a 200 response that is not a valid answer', async () => {
    const notJson = clientReturning(new Response('<html>', { status: 200 }));
    expect((await failure(notJson.client.ask('A question'))).code).toBe('invalid_response');

    const missingField = clientReturning(jsonResponse({ answer: 'Text only' }));
    expect((await failure(missingField.client.ask('A question'))).code).toBe('invalid_response');

    const contradictory = clientReturning(jsonResponse({ ...sufficientAnswer, insufficient_context: true }));
    expect((await failure(contradictory.client.ask('A question'))).code).toBe('invalid_response');
  });

  it('gives up after the timeout', async () => {
    const neverAnswers = vi.fn(
      (_url: string, init?: RequestInit) =>
        new Promise<Response>((_resolve, reject) => {
          init?.signal?.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError')));
        }),
    );
    const client = createHttpClient({ timeoutMs: 10, fetch: neverAnswers as unknown as typeof fetch });

    expect((await failure(client.ask('A question'))).code).toBe('timeout');
  });

  it('passes a cancellation through as an abort, not as an error to show', async () => {
    const neverAnswers = vi.fn(
      (_url: string, init?: RequestInit) =>
        new Promise<Response>((_resolve, reject) => {
          init?.signal?.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError')));
        }),
    );
    const client = createHttpClient({ fetch: neverAnswers as unknown as typeof fetch });
    const controller = new AbortController();

    const pending = client.ask('A question', { signal: controller.signal });
    controller.abort();

    await expect(pending).rejects.toMatchObject({ name: 'AbortError' });
  });
});

describe('health', () => {
  const READY = {
    status: 'ready',
    checks: { database: { ok: true }, model: { ok: true } },
    corpus: { documents: 42, chunks: 193 },
    model: 'gemma4:e2b-it-qat',
  };
  const notReady = (checks: unknown) => jsonResponse({ status: 'not_ready', checks, corpus: null, model: 'm' }, 503);
  const neverAnswers = (init?: RequestInit) =>
    new Promise<Response>((_resolve, reject) => {
      init?.signal?.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError')));
    });

  type Reply = Response | Error | ((init?: RequestInit) => Promise<Response>);

  /** A backend whose two routes are answered separately. */
  function backend(routes: { health?: Reply; ready?: Reply }, options: Parameters<typeof createHttpClient>[0] = {}) {
    const calls: string[] = [];

    const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
      calls.push(url);
      const reply = url.endsWith('/health')
        ? (routes.health ?? jsonResponse({ status: 'ok' }))
        : (routes.ready ?? jsonResponse(READY));

      if (reply instanceof Error) throw reply;
      if (typeof reply === 'function') return reply(init);
      return reply;
    });

    return { client: createHttpClient({ ...options, fetch: fetchMock as unknown as typeof fetch }), calls };
  }

  it('checks liveness first, then readiness, and is ok when both pass', async () => {
    const { client, calls } = backend({});
    const onAlive = vi.fn();

    expect(await client.health(undefined, onAlive)).toEqual({ status: 'ok' });
    expect(calls).toEqual(['/api/health', '/api/ready']);
    expect(onAlive).toHaveBeenCalledTimes(1);
  });

  it('says the backend is alive before the slow readiness check has answered', async () => {
    let respond: (response: Response) => void = () => {};
    const { client } = backend({ ready: () => new Promise<Response>((resolve) => (respond = resolve)) });
    const onAlive = vi.fn();

    const pending = client.health(undefined, onAlive);
    await vi.waitFor(() => expect(onAlive).toHaveBeenCalledTimes(1));

    respond(jsonResponse(READY));
    expect(await pending).toEqual({ status: 'ok' });
  });

  it('does not ask for readiness, or load the model, when nothing is listening', async () => {
    const down = backend({ health: new TypeError('Failed to fetch') });
    const onAlive = vi.fn();

    expect(await down.client.health(undefined, onAlive)).toEqual({ status: 'unavailable', problem: 'unreachable' });
    expect(down.calls).toEqual(['/api/health']);
    expect(onAlive).not.toHaveBeenCalled();

    // What the development proxy writes when the backend is not running.
    const proxied = backend({
      health: jsonResponse({ error: { code: 'backend_unreachable', message: 'x', request_id: '' } }, 502),
    });
    expect(await proxied.client.health()).toEqual({ status: 'unavailable', problem: 'unreachable' });
    expect(proxied.calls).toEqual(['/api/health']);
  });

  it.each([500, 502, 503, 504])('reports an empty-bodied %i from liveness as a gateway failure', async (status) => {
    const { client, calls } = backend({ health: new Response('', { status }) });

    expect(await client.health()).toEqual({ status: 'unavailable', problem: 'gateway' });
    expect(calls).toEqual(['/api/health']);
  });

  it('gives up on liveness within seconds, not after the long readiness wait', async () => {
    const { client, calls } = backend({ health: neverAnswers }, { healthTimeoutMs: 20 });

    expect(await client.health()).toEqual({ status: 'unavailable', problem: 'unreachable' });
    expect(calls).toEqual(['/api/health']);
    expect(DEFAULT_HEALTH_TIMEOUT_MS).toBeLessThanOrEqual(10_000);
  });

  it('goes on to readiness when the backend is up but has no liveness route', async () => {
    const { client, calls } = backend({
      health: jsonResponse({ error: { code: 'not_found', message: 'Not Found', request_id: 'r' } }, 404),
    });

    expect(await client.health()).toEqual({ status: 'ok' });
    expect(calls).toEqual(['/api/health', '/api/ready']);
  });

  // The reasons in the backend's docs/api.md, word for word.
  it.each([
    ['the model server cannot be reached', 'model_unreachable'],
    ['the model is not installed', 'model_not_installed'],
    ['the model server could not load the model', 'model_cannot_load'],
    ['the model did not load in time', 'model_load_timeout'],
    ["the 'ollama' package is not installed", 'model_client_missing'],
  ] as const)('reports the model reason "%s" as %s', async (reason, problem) => {
    const { client } = backend({ ready: notReady({ database: { ok: true }, model: { ok: false, reason } }) });

    expect(await client.health()).toEqual({ status: 'unavailable', problem });
  });

  it.each([
    ['the database cannot be read', 'database'],
    ['no approved document is searchable', 'no_documents'],
  ] as const)('reports the database reason "%s" as %s', async (reason, problem) => {
    const { client } = backend({ ready: notReady({ database: { ok: false, reason }, model: { ok: true } }) });

    expect(await client.health()).toEqual({ status: 'unavailable', problem });
  });

  it('passes on a reason it has no wording for, in the backend’s own words', async () => {
    const future = backend({
      ready: notReady({ database: { ok: true }, model: { ok: false, reason: 'the model is being updated' } }),
    });
    expect(await future.client.health()).toEqual({
      status: 'unavailable',
      problem: 'not_ready',
      detail: 'the model is being updated',
    });

    // A check added to the backend later.
    const newCheck = backend({
      ready: notReady({ database: { ok: true }, model: { ok: true }, licence: { ok: false, reason: 'expired' } }),
    });
    expect(await newCheck.client.health()).toEqual({ status: 'unavailable', problem: 'not_ready', detail: 'expired' });

    // No reason at all, or one that is not text.
    const silent = backend({ ready: notReady({ database: { ok: true }, model: { ok: false } }) });
    expect(await silent.client.health()).toEqual({ status: 'unavailable', problem: 'not_ready' });

    const odd = backend({ ready: notReady({ database: { ok: true }, model: { ok: false, reason: 42 } }) });
    expect(await odd.client.health()).toEqual({ status: 'unavailable', problem: 'not_ready' });
  });

  it('names the database first when both checks fail', async () => {
    const { client } = backend({
      ready: notReady({
        database: { ok: false, reason: 'the database cannot be read' },
        model: { ok: false, reason: 'the model is not installed' },
      }),
    });

    expect(await client.health()).toEqual({ status: 'unavailable', problem: 'database' });
  });

  it('is unknown when the backend has no readiness route', async () => {
    const { client } = backend({ ready: new Response('', { status: 404 }) });
    expect(await client.health()).toEqual({ status: 'unknown' });
  });

  it('claims no particular reason for a readiness failure it cannot read', async () => {
    const failed = backend({
      ready: jsonResponse({ error: { code: 'internal_error', message: 'x', request_id: 'abc' } }, 500),
    });
    expect(await failed.client.health()).toEqual({ status: 'unavailable', problem: 'not_ready' });

    const html = backend({ ready: new Response('<html>Service Unavailable</html>', { status: 503 }) });
    expect(await html.client.health()).toEqual({ status: 'unavailable', problem: 'not_ready' });

    const empty = backend({ ready: new Response('', { status: 503 }) });
    expect(await empty.client.health()).toEqual({ status: 'unavailable', problem: 'gateway' });
  });

  it('waits for a model that is loading, well past the time a quick check would take', async () => {
    vi.useFakeTimers();

    try {
      // Answers only when told to, like a backend that is loading its model.
      let respond: (response: Response) => void = () => {};
      const { client } = backend({
        ready: (init) =>
          new Promise<Response>((resolve, reject) => {
            respond = resolve;
            init?.signal?.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError')));
          }),
      });

      const pending = client.health();
      // The backend may take its whole 180 s limit before it answers.
      await vi.advanceTimersByTimeAsync(185_000);
      respond(jsonResponse(READY));

      expect(await pending).toEqual({ status: 'ok' });
      expect(DEFAULT_READY_TIMEOUT_MS).toBeGreaterThan(180_000);
    } finally {
      vi.useRealTimers();
    }
  });

  it('gives up on a readiness check that never answers, and says so', async () => {
    const { client } = backend({ ready: neverAnswers }, { readyTimeoutMs: 20 });

    expect(await client.health()).toEqual({ status: 'unavailable', problem: 'check_timeout' });
  });

  it.each(['health', 'ready'] as const)('passes a check cancelled during %s through as an abort', async (route) => {
    const { client } = backend({ [route]: neverAnswers });
    const controller = new AbortController();

    const pending = client.health(controller.signal);
    await new Promise((resolve) => setTimeout(resolve, 0));
    controller.abort();

    await expect(pending).rejects.toMatchObject({ name: 'AbortError' });
  });
});
