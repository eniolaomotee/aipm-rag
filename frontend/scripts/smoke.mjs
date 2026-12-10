#!/usr/bin/env node
/**
 * A smoke test of a running backend, from the frontend's point of view.
 *
 * It calls the routes the interface depends on and checks the parts of each
 * reply the interface reads. It is not a substitute for the backend's own
 * tests: it answers "would the page work against this server right now?".
 *
 *   npm run smoke                                  # http://127.0.0.1:8000
 *   npm run smoke -- --base http://127.0.0.1:8080
 *   AIPM_TOKEN=<session token> npm run smoke       # as a signed-in user
 *   npm run smoke -- --ask                         # also ask one question (slow: calls the model)
 *
 * Nothing is left behind: the conversation it creates with --ask is deleted.
 * Exit status: 0 when nothing failed, 1 otherwise.
 */

const args = process.argv.slice(2);
const option = (name) => {
  const index = args.indexOf(name);
  return index === -1 ? undefined : args[index + 1];
};

const base = (option('--base') ?? process.env.AIPM_API_URL ?? 'http://127.0.0.1:8000').replace(/\/+$/, '');
const token = process.env.AIPM_TOKEN;
const withAsk = args.includes('--ask');

const results = [];
const record = (status, name, detail = '') => {
  results.push(status);
  console.log(`${status.padEnd(4)}  ${name}${detail ? `  (${detail})` : ''}`);
};

async function call(method, path, { body, auth = true, timeoutMs = 15_000 } = {}) {
  const headers = { Accept: 'application/json' };
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  if (auth && token) headers.Authorization = `Bearer ${token}`;

  const response = await fetch(`${base}${path}`, {
    method,
    headers,
    body: body === undefined ? undefined : JSON.stringify(body),
    signal: AbortSignal.timeout(timeoutMs),
  });

  const text = await response.text();
  let json;
  try {
    json = JSON.parse(text);
  } catch {
    json = undefined;
  }
  return { status: response.status, json, headers: response.headers };
}

const code = (reply) => reply.json?.error?.code;

/** Run one check. `expect` returns nothing when satisfied, or a sentence saying what is wrong. */
async function check(name, run) {
  try {
    const outcome = await run();
    if (outcome?.skip) record('SKIP', name, outcome.skip);
    else if (outcome?.fail) record('FAIL', name, outcome.fail);
    else record('PASS', name, outcome?.note);
  } catch (error) {
    record('FAIL', name, error.name === 'TimeoutError' ? 'no reply in time' : error.message);
  }
}

console.log(`Backend: ${base}${token ? ' (with a session token)' : ' (no token)'}\n`);

await check('GET /health answers without a token', async () => {
  const reply = await call('GET', '/health', { auth: false, timeoutMs: 5_000 });
  if (reply.status !== 200 || reply.json?.status !== 'ok') return { fail: `status ${reply.status}` };
});

if (results.includes('FAIL')) {
  console.log('\nNothing answers at that address, so the other checks were not run.');
  process.exit(1);
}

let signedIn = false;
let authDisabled = false;

await check('GET /me says who the caller is', async () => {
  const reply = await call('GET', '/me');

  if (reply.status === 401 && code(reply) === 'unauthenticated') {
    return token ? { fail: 'the token was refused' } : { note: 'refused without a token, as it should be' };
  }
  if (reply.status !== 200) return { fail: `status ${reply.status} ${code(reply) ?? ''}` };

  const { id, email, role } = reply.json ?? {};
  if (typeof id !== 'string' || typeof email !== 'string' || !['student', 'admin'].includes(role)) {
    return { fail: 'the user is not shaped as the page expects' };
  }
  signedIn = true;
  return { note: `${role}` };
});

await check('POST /auth/links answers the same for any address', async () => {
  // An address nobody has: nothing can be sent to it.
  const reply = await call('POST', '/auth/links', { auth: false, body: { email: 'smoke-test@invalid.example' } });

  if (reply.status === 404) {
    authDisabled = true;
    return { skip: 'no sign-in routes: sign-in is disabled or not built on this server' };
  }
  if (reply.status === 429) return { note: 'rate limited, which is also a valid reply' };
  if (reply.status !== 202) return { fail: `status ${reply.status} ${code(reply) ?? ''}` };
});

await check('POST /auth/sessions refuses a made-up link as invalid_link', async () => {
  if (authDisabled) return { skip: 'no sign-in routes' };
  const reply = await call('POST', '/auth/sessions', { auth: false, body: { token: 'not-a-real-link-token' } });

  if (reply.status === 429) return { note: 'rate limited' };
  if (reply.status !== 401 || code(reply) !== 'invalid_link') return { fail: `status ${reply.status} ${code(reply) ?? ''}` };
});

const needsSignIn = () => (signedIn ? null : { skip: 'not signed in: set AIPM_TOKEN, or run the server with sign-in disabled' });

await check('GET /documents lists the library', async () => {
  const skipped = needsSignIn();
  if (skipped) return skipped;

  const reply = await call('GET', '/documents?limit=1');
  if (reply.status !== 200 || !Array.isArray(reply.json?.documents)) return { fail: `status ${reply.status} ${code(reply) ?? ''}` };
  if (!('next_cursor' in reply.json)) return { fail: 'no next_cursor' };
});

await check('GET /conversations lists the caller’s conversations', async () => {
  const skipped = needsSignIn();
  if (skipped) return skipped;

  const reply = await call('GET', '/conversations?limit=1');
  if (reply.status !== 200 || !Array.isArray(reply.json?.conversations)) return { fail: `status ${reply.status} ${code(reply) ?? ''}` };
});

await check('GET /admin/metrics reports figures to an admin, and refuses a student', async () => {
  const skipped = needsSignIn();
  if (skipped) return skipped;

  const reply = await call('GET', '/admin/metrics');
  if (reply.status === 403 && code(reply) === 'forbidden') return { note: 'refused: this session is a student' };
  if (reply.status === 404) return { skip: 'no such route on this server' };
  if (reply.status !== 200) return { fail: `status ${reply.status} ${code(reply) ?? ''}` };

  const { answers, queue, timings } = reply.json ?? {};
  if (typeof answers?.total !== 'number') return { fail: 'no answers.total' };
  if (typeof queue?.answering !== 'number' || typeof queue?.waiting !== 'number') return { fail: 'no queue.answering or queue.waiting' };
  if (typeof timings !== 'object' || timings === null) return { fail: 'no timings' };
  return { note: `${answers.total} answers since the server started` };
});

await check('A question is answered in a conversation, rated, and the conversation deleted', async () => {
  if (!withAsk) return { skip: 'pass --ask to run it; it calls the model' };
  const skipped = needsSignIn();
  if (skipped) return skipped;

  const created = await call('POST', '/conversations', { body: {} });
  if (created.status !== 201) return { fail: `creating: status ${created.status} ${code(created) ?? ''}` };
  const id = created.json.id;

  try {
    const answered = await call('POST', '/ask', {
      body: { question: 'What does a project charter contain?', conversation_id: id },
      timeoutMs: 600_000,
    });
    if (answered.status !== 200) return { fail: `asking: status ${answered.status} ${code(answered) ?? ''}` };

    const answer = answered.json;
    for (const field of ['answer', 'sources', 'insufficient_context', 'evidence_level', 'retrieved_chunk_ids', 'retrieval_query']) {
      if (!(field in answer)) return { fail: `the answer has no ${field}` };
    }
    if (answer.conversation_id !== id || typeof answer.message_id !== 'string') return { fail: 'the answer was not stored in the conversation' };

    const rated = await call('PUT', `/messages/${answer.message_id}/feedback`, { body: { rating: 'up' } });
    if (rated.status !== 200 || rated.json?.rating !== 'up') return { fail: `rating: status ${rated.status} ${code(rated) ?? ''}` };

    return { note: `evidence: ${answer.evidence_level}, ${answer.sources.length} source(s)` };
  } finally {
    await call('DELETE', `/conversations/${id}`).catch(() => undefined);
  }
});

const failed = results.filter((status) => status === 'FAIL').length;
const skipped = results.filter((status) => status === 'SKIP').length;
console.log(`\n${results.length - failed - skipped} passed, ${failed} failed, ${skipped} skipped.`);
process.exit(failed ? 1 : 0);
