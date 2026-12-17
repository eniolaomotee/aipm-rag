import { act, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createHttpClient } from './api/httpClient';
import { sufficientAnswer } from './api/mock/fixtures';
import { createMockClient, MOCK_ADMIN_EMAIL, MOCK_STUDENT_EMAIL, type MockClient } from './api/mock/mockClient';
import { parseInvitePage, parseSession } from './api/parse';
import { AssistantApiError, looksLikeEmail, type AssistantClient } from './api/types';
import { Root } from './Root';
import { linkTokenFrom, normalise } from './router';
import { clearSession, loadSession, saveSession } from './session';

function at(address: string) {
  window.history.replaceState(null, '', address);
}

async function open(client: AssistantClient, address = '/') {
  at(address);
  render(<Root client={client} />);
  // The first thing the page does is find out who is signed in.
  await waitFor(() => expect(screen.queryByText('Checking your sign-in…')).not.toBeInTheDocument());
  return userEvent.setup();
}

/** Ask the mock for a link for `email`, as the sign-in page would, and return where it points. */
async function linkFor(client: MockClient, email: string): Promise<string> {
  await client.requestSignInLink(email);
  return client.lastSignInLink()!;
}

const signedOutMock = () => createMockClient({ delayMs: 0, signedIn: false });

beforeEach(() => {
  clearSession();
  at('/');
});

afterEach(() => vi.restoreAllMocks());

describe('signing in', () => {
  it('shows the sign-in page, and nothing of the assistant, to someone who is not signed in', async () => {
    await open(signedOutMock());

    expect(screen.getByRole('heading', { name: 'Sign in' })).toBeInTheDocument();
    expect(screen.queryByLabelText('Your question')).not.toBeInTheDocument();
    await waitFor(() => expect(window.location.pathname).toBe('/sign-in'));
    // Arriving signed out is ordinary: no talk of an ended session.
    expect(screen.queryByText(/Your sign-in has ended/)).not.toBeInTheDocument();
  });

  it('asks for a link and says the same thing whether or not the address is invited', async () => {
    const client = signedOutMock();
    const user = await open(client);
    const said: string[] = [];

    for (const email of [MOCK_STUDENT_EMAIL, 'stranger@example.org']) {
      await user.type(screen.getByLabelText('Email address'), email);
      await user.click(screen.getByRole('button', { name: 'Email me a link instead' }));
      await user.click(screen.getByRole('button', { name: 'Email me a sign-in link' }));

      const heading = await screen.findByRole('heading', {
        name: 'Check your inbox',
      });
      expect(heading).toHaveFocus();
      // Everything but the mock's own helper line, which a real page does not have.
      const panel = heading.closest('section')!.cloneNode(true) as HTMLElement;
      panel.querySelector('.sign-in__mock')?.remove();
      said.push(panel.textContent!.replace(email, '<address>'));

      await user.click(screen.getByRole('button', { name: 'Use a different address' }));
    }

    expect(said[0]).toBe(said[1]);
  });

  it('refuses text that is not an email address without asking the backend', async () => {
    const client = signedOutMock();
    const request = vi.spyOn(client, 'requestSignInLink');
    const user = await open(client);

    await user.type(screen.getByLabelText('Email address'), 'not an address');
    await user.click(screen.getByRole('button', { name: 'Email me a link instead' }));
    await user.click(screen.getByRole('button', { name: 'Email me a sign-in link' }));

    expect(screen.getByText('Enter an email address, such as name@example.edu.')).toBeInTheDocument();
    expect(screen.getByLabelText('Email address')).toHaveAttribute('aria-invalid', 'true');
    expect(request).not.toHaveBeenCalled();
  });

  it('says how long to wait when too many links have been asked for', async () => {
    const client = createMockClient({
      delayMs: 0,
      signedIn: false,
      scenario: 'rate_limited',
    });
    const user = await open(client);

    await user.type(screen.getByLabelText('Email address'), MOCK_STUDENT_EMAIL);
    await user.click(screen.getByRole('button', { name: 'Email me a link instead' }));
    await user.click(screen.getByRole('button', { name: 'Email me a sign-in link' }));

    expect(
      await screen.findByRole('heading', {
        name: 'Too many links have been asked for',
      }),
    ).toHaveFocus();
    expect(screen.getByText(/Wait about 20 minutes and try again/)).toBeInTheDocument();
  });

  it('signs in from an emailed link, keeps the session, and takes the token out of the address', async () => {
    const client = signedOutMock();
    const link = await linkFor(client, MOCK_STUDENT_EMAIL);

    await open(client, link);

    expect(await screen.findByLabelText('Your question')).toBeInTheDocument();
    expect(screen.getByText(MOCK_STUDENT_EMAIL)).toBeInTheDocument();
    expect(window.location.pathname).toBe('/');
    expect(window.location.hash).toBe('');
    expect(loadSession()?.token).toMatch(/^mock-session/);
  });

  it('accepts the link on the sign-in page itself as well as on its own path', async () => {
    const client = signedOutMock();
    const link = (await linkFor(client, MOCK_STUDENT_EMAIL)).replace('/sign-in/verify', '/sign-in');

    await open(client, link);

    expect(await screen.findByLabelText('Your question')).toBeInTheDocument();
  });

  it('exchanges a link once, however often the page renders', async () => {
    const client = signedOutMock();
    const start = vi.spyOn(client, 'startSession');
    const link = await linkFor(client, MOCK_STUDENT_EMAIL);
    at(link);

    const { rerender } = render(<Root client={client} />);
    rerender(<Root client={client} />);
    await screen.findByLabelText('Your question');

    expect(start).toHaveBeenCalledTimes(1);
  });

  it('says a used link cannot be used, and offers a new one', async () => {
    const client = signedOutMock();
    const link = await linkFor(client, MOCK_STUDENT_EMAIL);
    await client.startSession(linkTokenFrom(link.slice(link.indexOf('#')))!);
    await client.endSession();

    await open(client, link);

    expect(await screen.findByText(/That sign-in link can’t be used/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Email me a link instead' })).toBeInTheDocument();
    expect(window.location.hash).toBe('');
    expect(loadSession()).toBeNull();
  });

  it('marks an admin as one', async () => {
    const client = signedOutMock();

    await open(client, await linkFor(client, MOCK_ADMIN_EMAIL));

    expect(await screen.findByText(/· admin/)).toBeInTheDocument();
  });
});

describe('being signed in', () => {
  it('opens the assistant directly when the backend knows the caller', async () => {
    await open(createMockClient({ delayMs: 0 }));

    expect(screen.getByLabelText('Your question')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Sign out' })).toBeInTheDocument();
  });

  it('signs out: the backend is told, the session is forgotten and the sign-in page says so', async () => {
    const client = createMockClient({ delayMs: 0 });
    const end = vi.spyOn(client, 'endSession');
    saveSession({ token: 'kept', expires_at: '2999-01-01T00:00:00Z' });
    const user = await open(client);

    await user.click(screen.getByRole('button', { name: 'Sign out' }));

    expect(await screen.findByText('You are signed out.')).toBeInTheDocument();
    expect(end).toHaveBeenCalledTimes(1);
    expect(loadSession()).toBeNull();
    expect(window.location.pathname).toBe('/sign-in');
  });

  it('signs out here even when the backend cannot be told', async () => {
    const client = createMockClient({ delayMs: 0 });
    vi.spyOn(client, 'endSession').mockRejectedValue(new AssistantApiError('network_error', ''));
    const user = await open(client);

    await user.click(screen.getByRole('button', { name: 'Sign out' }));

    expect(await screen.findByText('You are signed out.')).toBeInTheDocument();
  });

  it('goes back to the sign-in page when any request says the session has ended', async () => {
    const client = createMockClient({ delayMs: 0 });
    saveSession({ token: 'kept', expires_at: '2999-01-01T00:00:00Z' });
    const user = await open(client);
    // The page's own requests on opening have finished; the next one is the question.
    await screen.findByRole('region', { name: 'Guided activities' });
    client.setScenario('signed_out');

    await user.type(screen.getByLabelText('Your question'), 'A question');
    await user.click(screen.getByRole('button', { name: 'Ask' }));

    expect(await screen.findByText('Your sign-in has ended. Sign in again to carry on.')).toBeInTheDocument();
    expect(loadSession()).toBeNull();
  });

  it('says the session has ended when the stored one is refused on opening', async () => {
    saveSession({ token: 'stale', expires_at: '2999-01-01T00:00:00Z' });

    await open(signedOutMock());

    expect(screen.getByText('Your sign-in has ended. Sign in again to carry on.')).toBeInTheDocument();
  });

  it('signs out when the session’s own time is up', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const client = signedOutMock();
      const link = await linkFor(client, MOCK_STUDENT_EMAIL);
      // The session below is made up, so the mock itself would refuse the page's opening request.
      vi.spyOn(client, 'listWorkflows').mockResolvedValue([]);
      vi.spyOn(client, 'startSession').mockResolvedValue({
        token: 'short',
        expires_at: new Date(Date.now() + 60_000).toISOString(),
        user: {
          id: 'u1',
          email: MOCK_STUDENT_EMAIL,
          name: null,
          role: 'student',
          has_password: null,
        },
      });
      await open(client, link);
      expect(await screen.findByLabelText('Your question')).toBeInTheDocument();

      await act(async () => {
        vi.advanceTimersByTime(61_000);
      });

      expect(screen.getByText('Your sign-in has ended. Sign in again to carry on.')).toBeInTheDocument();
    } finally {
      vi.useRealTimers();
    }
  });

  it('keeps a conversation while another address is looked at', async () => {
    const client = createMockClient({ delayMs: 0 });
    const user = await open(client);
    await user.type(screen.getByLabelText('Your question'), 'A question');
    await user.click(screen.getByRole('button', { name: 'Ask' }));
    await screen.findByRole('button', { name: 'Copy with sources' });

    act(() => {
      window.history.pushState(null, '', '/nowhere');
      window.dispatchEvent(new PopStateEvent('popstate'));
    });
    expect(screen.getByRole('heading', { name: 'There is no page at this address' })).toBeInTheDocument();

    await user.click(screen.getByRole('link', { name: 'Go to the assistant' }));

    expect(window.location.pathname).toBe('/');
    expect(screen.getByRole('heading', { name: 'A question' })).toBeVisible();
  });
});

describe('backends without sign-in, and failures', () => {
  it('lets everyone in, naming nobody, when the client only answers questions', async () => {
    const client: AssistantClient = {
      kind: 'http',
      ask: vi.fn(async () => sufficientAnswer),
      health: vi.fn(async () => ({ status: 'ok' as const })),
    };

    await open(client);

    expect(screen.getByLabelText('Your question')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Sign out' })).not.toBeInTheDocument();
  });

  it('lets everyone in when the backend has no route that says who is signed in', async () => {
    const client = createMockClient({ delayMs: 0 });
    vi.spyOn(client, 'me').mockRejectedValue(new AssistantApiError('unknown', '', 404));

    await open(client);

    expect(screen.getByLabelText('Your question')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Sign out' })).not.toBeInTheDocument();
  });

  it('does not call a backend it cannot reach "signed out", and tries again on request', async () => {
    const client = createMockClient({ delayMs: 0 });
    const me = vi.spyOn(client, 'me').mockRejectedValueOnce(new AssistantApiError('network_error', ''));
    const user = await open(client);

    expect(screen.getByRole('alert')).toHaveTextContent('The assistant can’t be reached');
    expect(screen.queryByRole('heading', { name: 'Sign in' })).not.toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Try again' }));

    expect(await screen.findByLabelText('Your question')).toBeInTheDocument();
    expect(me).toHaveBeenCalledTimes(2);
  });

  it('tells an account that is no longer allowed so', async () => {
    const client = createMockClient({ delayMs: 0 });
    vi.spyOn(client, 'me').mockRejectedValue(new AssistantApiError('forbidden', '', 403));

    await open(client);

    expect(screen.getByText('This account is no longer allowed to use the assistant.')).toBeInTheDocument();
  });
});

describe('the session kept by the browser', () => {
  it('returns what was saved, and nothing once its time has passed', () => {
    saveSession({ token: 't1', expires_at: '2030-01-01T00:00:00Z' });

    expect(loadSession(Date.parse('2029-12-31T00:00:00Z'))).toEqual({
      token: 't1',
      expiresAt: '2030-01-01T00:00:00Z',
    });
    expect(loadSession(Date.parse('2030-01-01T00:00:01Z'))).toBeNull();
    // Looking at an ended session removes it.
    expect(window.localStorage.getItem('aipm.session')).toBeNull();
  });

  it('treats something unreadable in storage as no session', () => {
    window.localStorage.setItem('aipm.session', '{"token": 5}');
    expect(loadSession()).toBeNull();

    window.localStorage.setItem('aipm.session', 'not json');
    expect(loadSession()).toBeNull();
  });
});

describe('paths and links', () => {
  it('reads the token of a sign-in link from the fragment', () => {
    expect(linkTokenFrom('#token=abc123')).toBe('abc123');
    expect(linkTokenFrom('#other=1&token=abc')).toBe('abc');
    expect(linkTokenFrom('')).toBeNull();
    expect(linkTokenFrom('#token=')).toBeNull();
  });

  it('treats a path with and without a trailing slash as one page', () => {
    expect(normalise('/history/')).toBe('/history');
    expect(normalise('/')).toBe('/');
  });

  it.each([
    ['name@example.edu', true],
    ['  name@example.edu  ', true],
    ['name@example', false],
    ['name example@x.org', false],
    ['@example.edu', false],
    ['', false],
  ])('judges whether %j has the shape of an address', (text, expected) => {
    expect(looksLikeEmail(text)).toBe(expected);
  });
});

describe('sign-in routes of the HTTP adapter', () => {
  function json(body: unknown, status = 200): Response {
    return new Response(JSON.stringify(body), {
      status,
      headers: { 'Content-Type': 'application/json' },
    });
  }

  type Call = [string, RequestInit];
  const SESSION = {
    token: 'session-1',
    expires_at: '2099-01-01T10:00:00Z',
    user: {
      id: 'u1',
      email: 'student@example.edu',
      name: null,
      role: 'student',
      has_password: false,
    },
  };

  function clientWith(...responses: Response[]) {
    const queue = [...responses];
    const fetchMock = vi.fn(async () => queue.shift() ?? json({}, 500));
    const client = createHttpClient({
      fetch: fetchMock as unknown as typeof fetch,
      getToken: () => 'old-token',
    });
    return {
      client,
      call: (index = 0) => fetchMock.mock.calls[index] as unknown as Call,
    };
  }

  it('asks for a link without a token, with the address trimmed, and reads nothing from the reply', async () => {
    const { client, call } = clientWith(new Response('', { status: 202 }));

    await expect(client.requestSignInLink('  student@example.edu ')).resolves.toBeUndefined();

    expect(call()[0]).toBe('/api/auth/links');
    expect(call()[1].method).toBe('POST');
    expect(JSON.parse(call()[1].body as string)).toEqual({
      email: 'student@example.edu',
    });
    expect(new Headers(call()[1].headers).has('Authorization')).toBe(false);
  });

  it('exchanges a link for a session without sending an earlier token', async () => {
    const { client, call } = clientWith(json(SESSION));

    expect(await client.startSession('link-token')).toEqual(SESSION);
    expect(call()[0]).toBe('/api/auth/sessions');
    expect(JSON.parse(call()[1].body as string)).toEqual({
      token: 'link-token',
    });
    expect(new Headers(call()[1].headers).has('Authorization')).toBe(false);
  });

  it('reads a link that cannot be used as that, not as an ended session', async () => {
    const { client } = clientWith(json({ error: { code: 'invalid_link', message: 'No.', request_id: 'r1' } }, 401));

    await expect(client.startSession('used')).rejects.toMatchObject({
      code: 'invalid_link',
      status: 401,
    });
  });

  it('refuses a session without a token', () => {
    expect(() => parseSession({ ...SESSION, token: '' })).toThrow(AssistantApiError);
  });

  it('ends the session with its token', async () => {
    const { client, call } = clientWith(new Response(null, { status: 204 }));

    await client.endSession();

    expect(call()).toMatchObject(['/api/auth/sessions/current', { method: 'DELETE' }]);
    expect(new Headers(call()[1].headers).get('Authorization')).toBe('Bearer old-token');
  });

  it('lists, creates and revokes invites', async () => {
    const invite = {
      id: 'i1',
      email: 'new@example.edu',
      role: 'student',
      created_at: '2026-12-10T09:00:00Z',
      revoked_at: null,
      last_sign_in_at: null,
    };
    const { client, call } = clientWith(
      json({ invites: [invite], next_cursor: null }),
      json(invite, 201),
      new Response(null, { status: 204 }),
    );

    expect(await client.listInvites({ limit: 50 })).toEqual({
      items: [invite],
      nextCursor: null,
    });
    expect(await client.createInvite(' new@example.edu ')).toEqual(invite);
    await client.revokeInvite('i1');

    expect(call(0)[0]).toBe('/api/admin/invites?limit=50');
    expect(JSON.parse(call(1)[1].body as string)).toEqual({
      email: 'new@example.edu',
    });
    expect(call(2)).toMatchObject(['/api/admin/invites/i1', { method: 'DELETE' }]);
  });
});

describe('sign-in in the mock adapter', () => {
  it('makes a link only for an invited address, and lets it be used once', async () => {
    const client = signedOutMock();

    await client.requestSignInLink('stranger@example.org');
    expect(client.lastSignInLink()).toBeNull();

    const link = await linkFor(client, MOCK_STUDENT_EMAIL);
    const token = linkTokenFrom(link.slice(link.indexOf('#')))!;
    const session = await client.startSession(token);

    expect(parseSession(JSON.parse(JSON.stringify(session)))).toEqual(session);
    expect((await client.me()).email).toBe(MOCK_STUDENT_EMAIL);
    await expect(client.startSession(token)).rejects.toMatchObject({
      code: 'invalid_link',
    });
  });

  it('refuses everything until signed in, and again after signing out', async () => {
    const client = signedOutMock();

    await expect(client.me()).rejects.toMatchObject({
      code: 'unauthenticated',
    });
    await expect(client.ask('A question')).rejects.toMatchObject({
      code: 'unauthenticated',
    });

    const link = await linkFor(client, MOCK_STUDENT_EMAIL);
    await client.startSession(linkTokenFrom(link.slice(link.indexOf('#')))!);
    await expect(client.ask('A question')).resolves.toBeTruthy();

    await client.endSession();
    await expect(client.listConversations()).rejects.toMatchObject({
      code: 'unauthenticated',
    });
  });

  it('lets an admin invite and revoke, and a revoked address gets no link', async () => {
    const client = createMockClient({ delayMs: 0, role: 'admin' });

    const invite = await client.createInvite('New@Example.edu');
    const listed = await client.listInvites();

    expect(invite.email).toBe('new@example.edu');
    expect(
      parseInvitePage({
        invites: JSON.parse(JSON.stringify(listed.items)),
        next_cursor: listed.nextCursor,
      }),
    ).toEqual(listed);
    await expect(client.createInvite('new@example.edu')).rejects.toMatchObject({
      code: 'invite_exists',
    });

    await client.revokeInvite(invite.id);
    await client.requestSignInLink('new@example.edu');

    expect(client.lastSignInLink()).toBeNull();
    expect((await client.listInvites()).items.find((entry) => entry.id === invite.id)?.revoked_at).not.toBeNull();
  });

  it('accepts a link, and knows who is signed in, after the page has been loaded afresh', async () => {
    const kept = new Map<string, string>();
    const store = {
      getItem: (key: string) => kept.get(key) ?? null,
      setItem: (key: string, value: string) => void kept.set(key, value),
    };

    const before = createMockClient({ delayMs: 0, signedIn: false, store });
    const link = await linkFor(before, MOCK_ADMIN_EMAIL);

    // Opening the link reloads the page: a new mock, with only what was kept.
    const after = createMockClient({ delayMs: 0, signedIn: false, store });
    const token = linkTokenFrom(link.slice(link.indexOf('#')))!;
    expect((await after.startSession(token)).user.role).toBe('admin');
    await expect(after.startSession(token)).rejects.toMatchObject({
      code: 'invalid_link',
    });

    // And a later reload, with the browser still holding its session.
    const later = createMockClient({ delayMs: 0, signedIn: true, store });
    expect(await later.me()).toMatchObject({
      email: MOCK_ADMIN_EMAIL,
      role: 'admin',
    });
  });

  it('keeps invites from a student', async () => {
    const client = createMockClient({ delayMs: 0 });

    await expect(client.listInvites()).rejects.toMatchObject({
      code: 'forbidden',
    });
    await expect(client.createInvite('x@example.edu')).rejects.toMatchObject({
      code: 'forbidden',
    });
  });
});
