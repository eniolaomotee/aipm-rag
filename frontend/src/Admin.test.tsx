import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createMockClient, MOCK_ADMIN_EMAIL, MOCK_STUDENT_EMAIL, type MockClient } from './api/mock/mockClient';
import { AssistantApiError, type AssistantClient } from './api/types';
import { createHttpClient } from './api/httpClient';
import { parseAdminMetrics } from './api/parse';
import { formatDuration, formatShare, formatUptime } from './lib/format';
import { Root } from './Root';
import { clearSession } from './session';

async function open(client: AssistantClient, address = '/admin') {
  window.history.replaceState(null, '', address);
  render(<Root client={client} />);
  await waitFor(() => expect(screen.queryByText('Checking your sign-in…')).not.toBeInTheDocument());
  return userEvent.setup();
}

const adminMock = () => createMockClient({ delayMs: 0, role: 'admin' });
const invites = () => within(screen.getByRole('list', { name: 'Invites' })).getAllByRole('listitem');
/** The entries themselves, not the sources listed inside each. */
const ratings = () => Array.from(screen.getByRole('list', { name: 'Ratings' }).children) as HTMLElement[];

/** Two rated answers: one helpful, one not, the second with a reason. */
async function withRatings(client: MockClient) {
  const conversation = await client.createConversation();
  const first = await client.ask('What does a project charter contain?', { conversationId: conversation.id });
  await client.setFeedback(first.message_id!, 'up');
  const second = await client.ask('Explain that more simply', { conversationId: conversation.id });
  await client.setFeedback(second.message_id!, 'down', 'It left out the sponsor.');
}

beforeEach(() => clearSession());
afterEach(() => vi.restoreAllMocks());

describe('who sees the admin page', () => {
  it('offers it to an admin', async () => {
    await open(adminMock());

    expect(screen.getByRole('link', { name: 'Admin' })).toHaveAttribute('aria-current', 'page');
    expect(await screen.findByRole('heading', { name: 'Who can sign in' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'What people said about answers' })).toBeInTheDocument();
  });

  it('neither offers it to a student nor has a page for them at its address', async () => {
    const client = createMockClient({ delayMs: 0 });
    const list = vi.spyOn(client, 'listInvites');

    await open(client);

    expect(screen.queryByRole('link', { name: 'Admin' })).not.toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'There is no page at this address' })).toBeInTheDocument();
    expect(list).not.toHaveBeenCalled();
  });
});

describe('invites', () => {
  it('lists who is invited, their role, and whether they have signed in', async () => {
    await open(adminMock());

    await waitFor(() => expect(invites()).toHaveLength(2));
    const admin = screen.getByRole('heading', { name: new RegExp(MOCK_ADMIN_EMAIL) }).closest('li')!;

    expect(admin).toHaveTextContent('· admin');
    expect(screen.getByRole('heading', { name: MOCK_STUDENT_EMAIL }).closest('li')).toHaveTextContent(/has not signed in yet|last signed in/);
  });

  it('invites an address, shows it first, and says that no email was sent', async () => {
    const client = adminMock();
    const user = await open(client);
    await waitFor(() => expect(invites()).toHaveLength(2));

    expect(screen.getByText(/No email is sent by inviting/)).toBeInTheDocument();
    await user.type(screen.getByLabelText('Invite an email address'), 'new@example.edu');
    await user.click(screen.getByRole('button', { name: 'Invite' }));

    expect(await screen.findByText('new@example.edu can now sign in.')).toBeInTheDocument();
    expect(within(invites()[0]).getByRole('heading')).toHaveTextContent('new@example.edu');
    expect(screen.getByLabelText('Invite an email address')).toHaveValue('');
    expect((await client.listInvites()).items.some((invite) => invite.email === 'new@example.edu')).toBe(true);
  });

  it('refuses text that is not an address without asking the backend', async () => {
    const client = adminMock();
    const create = vi.spyOn(client, 'createInvite');
    const user = await open(client);

    await user.type(screen.getByLabelText('Invite an email address'), 'nobody');
    await user.click(screen.getByRole('button', { name: 'Invite' }));

    expect(screen.getByText('Enter an email address, such as name@example.edu.')).toBeInTheDocument();
    expect(create).not.toHaveBeenCalled();
  });

  it('says an address is already invited and changes nothing', async () => {
    const user = await open(adminMock());
    await waitFor(() => expect(invites()).toHaveLength(2));

    await user.type(screen.getByLabelText('Invite an email address'), MOCK_STUDENT_EMAIL);
    await user.click(screen.getByRole('button', { name: 'Invite' }));

    expect(await screen.findByRole('alert')).toHaveTextContent('That address is already invited. Nothing was changed.');
    expect(invites()).toHaveLength(2);
    // What was typed is kept, to be corrected.
    expect(screen.getByLabelText('Invite an email address')).toHaveValue(MOCK_STUDENT_EMAIL);
  });

  it('revokes only after being asked twice, then shows the invite as revoked with no way to revoke again', async () => {
    const client = adminMock();
    const revoke = vi.spyOn(client, 'revokeInvite');
    const user = await open(client);
    await waitFor(() => expect(invites()).toHaveLength(2));

    await user.click(screen.getByRole('button', { name: `Revoke ${MOCK_STUDENT_EMAIL}` }));
    await user.click(screen.getByRole('button', { name: 'Keep it' }));
    expect(revoke).not.toHaveBeenCalled();

    await user.click(screen.getByRole('button', { name: `Revoke ${MOCK_STUDENT_EMAIL}` }));
    await user.click(screen.getByRole('button', { name: `Yes, revoke ${MOCK_STUDENT_EMAIL}` }));

    const row = screen.getByRole('heading', { name: MOCK_STUDENT_EMAIL }).closest('li')!;
    await waitFor(() => expect(row).toHaveTextContent('This address cannot sign in until it is invited again.'));
    expect(screen.queryByRole('button', { name: `Revoke ${MOCK_STUDENT_EMAIL}` })).not.toBeInTheDocument();
    expect(revoke).toHaveBeenCalledTimes(1);

    await client.requestSignInLink(MOCK_STUDENT_EMAIL);
    expect(client.lastSignInLink()).toBeNull();
  });

  it('says so when an invite could not be revoked, and leaves it in force', async () => {
    const client = adminMock();
    vi.spyOn(client, 'revokeInvite').mockRejectedValue(new AssistantApiError('storage_unavailable', '', 503));
    const user = await open(client);
    await waitFor(() => expect(invites()).toHaveLength(2));

    await user.click(screen.getByRole('button', { name: `Revoke ${MOCK_STUDENT_EMAIL}` }));
    await user.click(screen.getByRole('button', { name: /^Yes, revoke/ }));

    expect(await screen.findByText(/The invite was not revoked/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: `Revoke ${MOCK_STUDENT_EMAIL}` })).toBeInTheDocument();
  });

  it('shows a failure to load as a failure, not as nobody invited', async () => {
    const client = adminMock();
    vi.spyOn(client, 'listInvites').mockRejectedValue(new AssistantApiError('storage_unavailable', '', 503));

    await open(client);

    expect(await screen.findByText('The invites couldn’t be loaded')).toBeInTheDocument();
    expect(screen.queryByText('Nobody has been invited yet.')).not.toBeInTheDocument();
  });
});

describe('feedback', () => {
  it('says when nothing has been rated', async () => {
    await open(adminMock());

    expect(await screen.findByText('No answer has been rated yet.')).toBeInTheDocument();
  });

  it('shows each rating with its question, reason and the answer it is about, newest first', async () => {
    const client = adminMock();
    await withRatings(client);
    const user = await open(client);

    await waitFor(() => expect(ratings()).toHaveLength(2));
    const [newest, older] = ratings();

    expect(newest).toHaveTextContent('Not helpful');
    expect(within(newest).getByRole('heading')).toHaveTextContent('Explain that more simply');
    expect(newest).toHaveTextContent('It left out the sponsor.');
    expect(older).toHaveTextContent('Helpful');
    expect(older).toHaveTextContent('No reason was given.');

    await user.click(within(newest).getByText('The answer that was rated'));
    expect(within(newest).getByText(/\(chunk \d+\)/)).toBeVisible();
  });

  it('shows what was searched for when it differs from the question', async () => {
    const client = adminMock();
    await withRatings(client);
    await open(client);
    await waitFor(() => expect(ratings()).toHaveLength(2));
    const [entry] = (await client.listAdminFeedback({ rating: 'down' })).items;

    // The mock rewrites a follow-up before searching, as the backend does.
    expect(entry.retrieval_query).not.toBe(entry.question);
    expect(ratings()[0]).toHaveTextContent(`Searched for: ${entry.retrieval_query}`);
    expect(ratings()[1]).not.toHaveTextContent('Searched for');
  });

  it('never says who gave a rating', async () => {
    const client = adminMock();
    await withRatings(client);
    await open(client);
    await waitFor(() => expect(ratings()).toHaveLength(2));

    const text = screen.getByRole('list', { name: 'Ratings' }).textContent!;
    expect(text).not.toContain('@');
  });

  it('filters by rating, asking the backend for that rating', async () => {
    const client = adminMock();
    await withRatings(client);
    const list = vi.spyOn(client, 'listAdminFeedback');
    const user = await open(client);
    await waitFor(() => expect(ratings()).toHaveLength(2));

    await user.click(screen.getByRole('button', { name: 'Not helpful' }));

    await waitFor(() => expect(ratings()).toHaveLength(1));
    expect(list).toHaveBeenLastCalledWith(expect.objectContaining({ rating: 'down' }));
    expect(ratings()[0]).toHaveTextContent('It left out the sponsor.');
  });

  it('shows a failure to load as a failure, not as nothing rated', async () => {
    const client = adminMock();
    vi.spyOn(client, 'listAdminFeedback').mockRejectedValue(new AssistantApiError('storage_unavailable', '', 503));

    await open(client);

    expect(await screen.findByText('The ratings couldn’t be loaded')).toBeInTheDocument();
    expect(screen.queryByText('No answer has been rated yet.')).not.toBeInTheDocument();
  });
});

describe('how the assistant is doing', () => {
  const figures = () => screen.getByRole('region', { name: 'How the assistant is doing' });
  const figure = (label: string) => within(figures()).getByText(label).closest('div')!;

  /** The example from the backend's monitoring notes. */
  const REPORTED = {
    uptime_s: 5400,
    answers: { total: 212, declined: 31, follow_ups: 48 },
    cache: { hit: 60, miss: 104, off: 48, entries: 97, given_from_entries: 60 },
    errors: { rate_limited: 4, busy: 1, model_unavailable: 2 },
    model_failures: { ProviderThrottled: 2 },
    left_the_queue: 3,
    timings: {
      total: { count: 152, median_ms: 38200, p95_ms: 71400, max_ms: 90300 },
      queue: { count: 152, median_ms: 0, p95_ms: 21000, max_ms: 44000 },
      search: { count: 152, median_ms: 900, p95_ms: 2100, max_ms: 4800 },
      generate: { count: 152, median_ms: 36800, p95_ms: 52000, max_ms: 61000 },
      from_cache: { count: 60, median_ms: 12, p95_ms: 30, max_ms: 41 },
    },
    queue: { answering: 2, waiting: 0, max_concurrent: 2, max_waiting: 8 },
    feedback: { up: 80, down: 9, down_share: 0.101, last_7_days: { up: 80, down: 9, down_share: 0.101 } },
  };

  function reporting(body: unknown) {
    const client = adminMock();
    vi.spyOn(client, 'getAdminMetrics').mockImplementation(async () => parseAdminMetrics(body));
    return client;
  }

  it('sets out the counts, the queue, the ratings and the cache', async () => {
    await open(reporting(REPORTED));

    await within(figures()).findByText('Answers given');
    expect(figures()).toHaveTextContent('Counted since the server last started, 1 h 30 min ago.');
    expect(figure('Answers given')).toHaveTextContent('212');
    expect(figure('Answers given')).toHaveTextContent('48 of them to follow-up questions');
    expect(figure('Declined')).toHaveTextContent('31');
    expect(figure('Declined')).toHaveTextContent('15% of answers');
    expect(figure('Answering now')).toHaveTextContent('2of 2 at once · 0 waiting of 8 places');
    expect(figure('Students turned away')).toHaveTextContent('5');
    expect(figure('Students turned away')).toHaveTextContent('1 by a full queue, 4 by their own limit');
    expect(figure('Ratings, all time')).toHaveTextContent('80 helpful · 9 not');
    expect(figure('Ratings, all time')).toHaveTextContent('10% not helpful · last 7 days: 80 helpful, 9 not');
    expect(figure('Answers from the cache')).toHaveTextContent('37%');
    expect(figure('Answers from the cache')).toHaveTextContent('60 of 164 questions that could use it · 97 answers kept');
  });

  it('gives the time each stage takes in units a person reads', async () => {
    await open(reporting(REPORTED));

    const table = await within(figures()).findByRole('table', { name: 'How long answers take, by stage' });
    const cells = (name: string) =>
      within(within(table).getByRole('rowheader', { name }).closest('tr')!)
        .getAllByRole('cell')
        .map((cell) => cell.textContent);

    expect(cells('Whole answer')).toEqual(['38.2 s', '1 min 11 s', '1 min 30 s', '152']);
    expect(cells('Waiting in the queue')).toEqual(['0 ms', '21 s', '44 s', '152']);
    expect(cells('Searching the documents')).toEqual(['900 ms', '2.1 s', '4.8 s', '152']);
    expect(cells('Answers given from the cache')).toEqual(['12 ms', '30 ms', '41 ms', '60']);
  });

  it('says what went wrong: a long queue, each error, the provider, and people who left', async () => {
    await open(reporting(REPORTED));

    const problems = (await within(figures()).findByRole('heading', { name: 'What went wrong' })).nextElementSibling!;
    expect(problems).toHaveTextContent('Waiting is long. The slowest 1 in 20 waited 21 s in the queue');
    expect(problems).toHaveTextContent('4 requests turned away for asking too often rate_limited');
    expect(problems).toHaveTextContent('1 request turned away because the queue was full busy');
    expect(problems).toHaveTextContent('2 times the model provider failed with ProviderThrottled');
    expect(problems).toHaveTextContent('3 people closed the page while waiting in the queue');
  });

  it('says so when nothing went wrong and nothing has been timed', async () => {
    await open(adminMock());

    expect(await within(figures()).findByText('No answer has been timed since the server started.')).toBeInTheDocument();
    expect(within(figures()).getByText('No request has failed or been turned away since the server started.')).toBeInTheDocument();
    expect(figure('Ratings, all time')).toHaveTextContent('No ratings yet');
    expect(figure('Answers from the cache')).toHaveTextContent('None yet');
  });

  it('shows a part the server did not report as not reported, never as zero', async () => {
    await open(reporting({ uptime_s: 30, feedback: null, timings: { total: { count: 'many' } }, something_new: { a: 1 } }));

    await within(figures()).findByText('Answers given');
    expect(figure('Answers given')).toHaveTextContent('Not reported');
    expect(figure('Answering now')).toHaveTextContent('Not reported');
    expect(figure('Answers from the cache')).toHaveTextContent('Not reported');
    expect(figure('Ratings, all time')).toHaveTextContent('Not reported');
    expect(figure('Ratings, all time')).toHaveTextContent('The application database could not be read');
    expect(figures()).toHaveTextContent('30 seconds ago');
  });

  it('fetches again on request, and keeps the old figures, marked as old, if that fails', async () => {
    const client = reporting(REPORTED);
    const user = await open(client);
    await within(figures()).findByText('Answers given');

    // The one spy set up above: the page holds on to the function it was given.
    const request = vi.mocked(client.getAdminMetrics);
    request.mockRejectedValueOnce(new AssistantApiError('network_error', ''));
    await user.click(within(figures()).getByRole('button', { name: 'Refresh' }));

    expect(await within(figures()).findByText(/These figures could not be refreshed and are from/)).toBeInTheDocument();
    expect(figure('Answers given')).toHaveTextContent('212');

    request.mockImplementation(async () =>
      parseAdminMetrics({ ...REPORTED, answers: { total: 213, declined: 31, follow_ups: 48 } }),
    );
    await user.click(within(figures()).getByRole('button', { name: 'Refresh' }));

    await waitFor(() => expect(figure('Answers given')).toHaveTextContent('213'));
    expect(within(figures()).queryByText(/could not be refreshed/)).not.toBeInTheDocument();
  });

  it('shows a failure to load as a failure, and leaves the rest of the page working', async () => {
    const client = adminMock();
    vi.spyOn(client, 'getAdminMetrics').mockRejectedValue(new AssistantApiError('unknown', '', 500));

    await open(client);

    expect(await within(figures()).findByText('The figures couldn’t be loaded')).toBeInTheDocument();
    await waitFor(() => expect(invites()).toHaveLength(2));
  });

  it('counts what the mock holds', async () => {
    const client = adminMock();
    await withRatings(client);

    const metrics = await client.getAdminMetrics();

    expect(metrics.answers).toEqual({ total: 2, declined: 0, follow_ups: 1 });
    expect(metrics.feedback).toMatchObject({ up: 1, down: 1, down_share: 0.5 });
    expect(parseAdminMetrics(JSON.parse(JSON.stringify(metrics)))).toEqual(metrics);
    await expect(createMockClient({ delayMs: 0 }).getAdminMetrics()).rejects.toMatchObject({ code: 'forbidden' });
  });

  it('is asked for at /admin/metrics with the session token', async () => {
    const fetchMock = vi.fn(async () => new Response(JSON.stringify(REPORTED), { status: 200, headers: { 'Content-Type': 'application/json' } }));
    const client = createHttpClient({ fetch: fetchMock as unknown as typeof fetch, getToken: () => 'token-1' });

    const metrics = await client.getAdminMetrics();

    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe('/api/admin/metrics');
    expect(new Headers(init.headers).get('Authorization')).toBe('Bearer token-1');
    expect(metrics.timings.generate).toEqual({ count: 152, median_ms: 36800, p95_ms: 52000, max_ms: 61000 });
    expect(metrics.errors).toEqual({ rate_limited: 4, busy: 1, model_unavailable: 2 });
  });
});

describe('durations and shares in words', () => {
  it.each([
    [0, '0 ms'],
    [999, '999 ms'],
    [1000, '1 s'],
    [38200, '38.2 s'],
    [60000, '1 min'],
    [90300, '1 min 30 s'],
  ])('writes %i ms as %s', (ms, words) => expect(formatDuration(ms)).toBe(words));

  it.each([
    [40, '40 seconds'],
    [1500, '25 minutes'],
    [3600, '1 h'],
    [5400, '1 h 30 min'],
    [273600, '3 days 4 h'],
  ])('writes %i seconds of running as %s', (seconds, words) => expect(formatUptime(seconds)).toBe(words));

  it.each([
    [0, '0%'],
    [0.001, 'under 1%'],
    [0.101, '10%'],
    [1, '100%'],
  ])('writes the share %f as %s', (share, words) => expect(formatShare(share)).toBe(words));
});
