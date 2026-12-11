import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createHttpClient } from './api/httpClient';
import { createMockClient, MOCK_STUDENT_EMAIL, type MockClient } from './api/mock/mockClient';
import { AssistantApiError, type AssistantClient } from './api/types';
import { RESET_FLAG } from './pages/SignInPage';
import { Root } from './Root';
import { clearSession, loadSession } from './session';

const PASSWORD = 'correct horse battery';
const NEW_ADDRESS = 'newcomer@example.edu';

function at(address: string) {
  window.history.replaceState(null, '', address);
}

async function open(client: AssistantClient, address = '/') {
  at(address);
  const view = render(<Root client={client} />);
  await waitFor(() => expect(screen.queryByText('Checking your sign-in…')).not.toBeInTheDocument());
  return { user: userEvent.setup(), view };
}

const signedOut = (passwords: Record<string, string> = {}) => createMockClient({ delayMs: 0, signedIn: false, passwords });
const button = (name: string | RegExp) => screen.getByRole('button', { name });

async function fill(user: ReturnType<typeof userEvent.setup>, email: string, password?: string) {
  await user.type(screen.getByLabelText('Email address'), email);
  if (password !== undefined) await user.type(screen.getByLabelText('Password'), password);
}

beforeEach(() => {
  clearSession();
  window.localStorage.removeItem(RESET_FLAG);
  at('/');
});

afterEach(() => vi.restoreAllMocks());

describe('signing in with a password', () => {
  it('signs in with the right address and password, and keeps the session', async () => {
    const { user } = await open(signedOut({ [MOCK_STUDENT_EMAIL]: PASSWORD }));

    await fill(user, MOCK_STUDENT_EMAIL, PASSWORD);
    await user.click(button('Sign in'));

    expect(await screen.findByLabelText('Your question')).toBeInTheDocument();
    await waitFor(() => expect(window.location.pathname).toBe('/'));
    expect(loadSession()?.token).toBeTruthy();
  });

  it.each([
    ['the wrong password', MOCK_STUDENT_EMAIL, 'not the password'],
    ['an address with no account', 'nobody@example.edu', PASSWORD],
    ['an address that has not set a password', 'admin@example.edu', PASSWORD],
  ])('says the same thing for %s', async (_case, email, password) => {
    const { user } = await open(signedOut({ [MOCK_STUDENT_EMAIL]: PASSWORD }));

    await fill(user, email, password);
    await user.click(button('Sign in'));

    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent('That address and password don’t match');
    expect(alert).toHaveTextContent('use an emailed link');
    expect(screen.queryByLabelText('Your question')).not.toBeInTheDocument();
    expect(loadSession()).toBeNull();
  });

  it('asks for both fields before asking the backend', async () => {
    const client = signedOut();
    const start = vi.spyOn(client, 'startPasswordSession');
    const { user } = await open(client);

    await user.click(button('Sign in'));

    expect(screen.getByLabelText('Email address')).toHaveAttribute('aria-invalid', 'true');
    expect(screen.getByLabelText('Password')).toHaveAttribute('aria-invalid', 'true');
    expect(screen.getByText('Enter your password.')).toBeInTheDocument();
    expect(start).not.toHaveBeenCalled();
  });

  it('says how long to wait after too many attempts', async () => {
    const client = signedOut();
    vi.spyOn(client, 'startPasswordSession').mockRejectedValue(new AssistantApiError('rate_limited', '', 429, undefined, 300));
    const { user } = await open(client);

    await fill(user, MOCK_STUDENT_EMAIL, PASSWORD);
    await user.click(button('Sign in'));

    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent('Too many attempts');
    expect(alert).toHaveTextContent('Wait about 5 minutes and try again.');
  });

  it('counts a new password up to the length it needs', async () => {
    const { user } = await open(signedOut());
    await user.click(button('Create an account'));
    expect(screen.getByText(/At least 10 characters/)).toBeInTheDocument();

    await user.type(screen.getByLabelText('Password'), 'seven ch');
    expect(screen.getByText('8 of 10 characters so far.')).toBeInTheDocument();

    await user.type(screen.getByLabelText('Password'), 'ars');
    expect(screen.getByText('Long enough.')).toBeInTheDocument();
  });

  it('offers the other ways in from the form: a link, a reset, and a new account', async () => {
    const { user } = await open(signedOut());
    const ways = screen.getByRole('group', { name: 'Other ways in' });
    expect(within(ways).getByRole('button', { name: 'Email me a link instead' })).toBeInTheDocument();
    expect(within(ways).getByRole('button', { name: 'Create an account' })).toBeInTheDocument();

    await user.click(button('Forgot password?'));
    expect(screen.getByRole('heading', { name: 'Reset your password' })).toBeInTheDocument();
    expect(screen.queryByLabelText('Password')).not.toBeInTheDocument();
  });

  it('shows and hides the password on request', async () => {
    const { user } = await open(signedOut());
    await fill(user, MOCK_STUDENT_EMAIL, PASSWORD);

    expect(screen.getByLabelText('Password')).toHaveAttribute('type', 'password');
    await user.click(button('Show password'));
    expect(screen.getByLabelText('Password')).toHaveAttribute('type', 'text');
    await user.click(button('Hide password'));
    expect(screen.getByLabelText('Password')).toHaveAttribute('type', 'password');
  });

  it('falls back to links alone on a server that has no password routes', async () => {
    const client = signedOut();
    vi.spyOn(client, 'startPasswordSession').mockRejectedValue(new AssistantApiError('unknown', 'Not Found', 404));
    const { user } = await open(client);

    await fill(user, MOCK_STUDENT_EMAIL, PASSWORD);
    await user.click(button('Sign in'));

    expect(await screen.findByText('This server signs in by emailed link only.')).toBeInTheDocument();
    expect(screen.queryByLabelText('Password')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Create an account' })).not.toBeInTheDocument();
    // The address typed is kept, and a link can be asked for at once.
    expect(screen.getByLabelText('Email address')).toHaveValue(MOCK_STUDENT_EMAIL);
    await user.click(button('Email me a sign-in link'));
    expect(await screen.findByRole('heading', { name: 'Check your inbox' })).toBeInTheDocument();
  });
});

describe('creating an account', () => {
  async function signUp(client: MockClient, email: string, password: string) {
    const opened = await open(client);
    await opened.user.click(button('Create an account'));
    await fill(opened.user, email, password);
    await opened.user.click(button('Create account'));
    return opened;
  }

  it('holds the password until the emailed link confirms the address', async () => {
    const client = signedOut();
    const { view } = await signUp(client, NEW_ADDRESS, PASSWORD);

    expect(await screen.findByRole('heading', { name: 'Check your inbox' })).toBeInTheDocument();
    expect(screen.getByText(/to confirm the address and sign in/)).toBeInTheDocument();
    // Not yet: the address is not known to be theirs.
    await expect(client.startPasswordSession(NEW_ADDRESS, PASSWORD)).rejects.toMatchObject({ code: 'invalid_credentials' });

    const link = client.lastSignInLink()!;
    view.unmount();
    await open(client, link);

    expect(await screen.findByLabelText('Your question')).toBeInTheDocument();
    expect((await client.me()).has_password).toBe(true);
    await client.endSession();
    await expect(client.startPasswordSession(NEW_ADDRESS, PASSWORD)).resolves.toMatchObject({ user: { email: NEW_ADDRESS } });
  });

  it('refuses a short password before asking the backend', async () => {
    const client = signedOut();
    const register = vi.spyOn(client, 'register');
    await signUp(client, NEW_ADDRESS, 'too short');

    expect(screen.getByText('Use at least 10 characters.')).toBeInTheDocument();
    expect(screen.getByLabelText('Password')).toHaveAttribute('aria-invalid', 'true');
    expect(register).not.toHaveBeenCalled();
  });

  it('says the same thing for an address that has an account, and leaves its password alone', async () => {
    const client = signedOut({ [MOCK_STUDENT_EMAIL]: PASSWORD });
    await signUp(client, MOCK_STUDENT_EMAIL, 'someone else’s choice');

    expect(await screen.findByRole('heading', { name: 'Check your inbox' })).toBeInTheDocument();
    // Even with the link opened, the password that was there stands.
    await client.startSession(client.lastSignInLink()!.split('#token=')[1]);
    await client.endSession();
    await expect(client.startPasswordSession(MOCK_STUDENT_EMAIL, 'someone else’s choice')).rejects.toMatchObject({
      code: 'invalid_credentials',
    });
    await expect(client.startPasswordSession(MOCK_STUDENT_EMAIL, PASSWORD)).resolves.toBeTruthy();
  });

  it('does not let a sign-up set the password of an address that has signed in before', async () => {
    const client = signedOut();
    await client.requestSignInLink(MOCK_STUDENT_EMAIL);
    await client.startSession(client.lastSignInLink()!.split('#token=')[1]);
    await client.endSession();

    await client.register(MOCK_STUDENT_EMAIL, PASSWORD);
    await client.startSession(client.lastSignInLink()!.split('#token=')[1]);

    expect((await client.me()).has_password).toBe(false);
  });

  it('counts a password in characters, as the server does', async () => {
    const client = signedOut();
    // Nine characters, one of them an emoji that is two units long.
    await expect(client.register(NEW_ADDRESS, 'abcdefgh🙂')).rejects.toMatchObject({ code: 'weak_password' });
    await expect(client.register(NEW_ADDRESS, 'abcdefghi🙂')).resolves.toBeUndefined();
  });

  it('shows the server’s refusal of a password', async () => {
    const client = signedOut();
    vi.spyOn(client, 'register').mockRejectedValue(new AssistantApiError('weak_password', '', 422));
    await signUp(client, NEW_ADDRESS, PASSWORD);

    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent('That password can’t be used');
    expect(alert).toHaveTextContent('Use between 10 and 128 characters.');
  });
});

describe('a forgotten password', () => {
  it('sends a link that signs in and leads to choosing a new password, without the old one', async () => {
    const client = signedOut({ [MOCK_STUDENT_EMAIL]: PASSWORD });
    const { user, view } = await open(client);

    await user.click(button('Forgot password?'));
    await fill(user, MOCK_STUDENT_EMAIL);
    await user.click(button('Email me a reset link'));
    expect(await screen.findByText(/you will be asked for a new password/)).toBeInTheDocument();

    const link = client.lastSignInLink()!;
    view.unmount();
    const again = await open(client, link);

    expect(await screen.findByRole('heading', { name: 'Change your password' })).toBeInTheDocument();
    await waitFor(() => expect(window.location.pathname).toBe('/account'));
    expect(screen.queryByLabelText('Current password')).not.toBeInTheDocument();

    await again.user.type(screen.getByLabelText('New password'), 'a brand new password');
    await again.user.click(button('Change password'));

    expect(await screen.findByText('Your password is set')).toBeInTheDocument();
    await client.endSession();
    await expect(client.startPasswordSession(MOCK_STUDENT_EMAIL, 'a brand new password')).resolves.toBeTruthy();
    await expect(client.startPasswordSession(MOCK_STUDENT_EMAIL, PASSWORD)).rejects.toMatchObject({ code: 'invalid_credentials' });
  });

  it('opens the assistant, not the Account page, for an ordinary sign-in link', async () => {
    const client = signedOut();
    await client.requestSignInLink(MOCK_STUDENT_EMAIL);

    await open(client, client.lastSignInLink()!);

    expect(await screen.findByLabelText('Your question')).toBeInTheDocument();
    await waitFor(() => expect(window.location.pathname).toBe('/'));
  });
});

describe('the Account page', () => {
  const account = () => screen.getByRole('region', { name: 'Account' });

  it('lets someone who signs in by link set a first password', async () => {
    const client = createMockClient({ delayMs: 0 });
    const { user } = await open(client, '/account');

    expect(await within(account()).findByRole('heading', { name: 'Set a password' })).toBeInTheDocument();
    expect(screen.queryByLabelText('Current password')).not.toBeInTheDocument();

    await user.type(screen.getByLabelText('New password'), PASSWORD);
    await user.click(button('Set password'));

    expect(await screen.findByText('Your password is set')).toBeInTheDocument();
    // The page now knows there is a password to change.
    expect(within(account()).getByRole('heading', { name: 'Change your password' })).toBeInTheDocument();
    expect(screen.getByLabelText('Current password')).toBeInTheDocument();
  });

  it('asks for the current password to change one, and says when it is wrong', async () => {
    const client = createMockClient({ delayMs: 0, passwords: { [MOCK_STUDENT_EMAIL]: PASSWORD } });
    const { user } = await open(client, '/account');

    await user.type(await screen.findByLabelText('Current password'), 'not it');
    await user.type(screen.getByLabelText('New password'), 'a brand new password');
    await user.click(button('Change password'));

    expect(await screen.findByRole('alert')).toHaveTextContent('The current password is not right.');
    // A refused change is not a lost session.
    expect(screen.getByRole('region', { name: 'Account' })).toBeInTheDocument();

    await user.clear(screen.getByLabelText('Current password'));
    await user.type(screen.getByLabelText('Current password'), PASSWORD);
    await user.type(screen.getByLabelText('New password'), 'a brand new password');
    await user.click(button('Change password'));

    expect(await screen.findByText('Your password is set')).toBeInTheDocument();
  });

  it('refuses a short new password before asking the backend', async () => {
    const client = createMockClient({ delayMs: 0 });
    const set = vi.spyOn(client, 'setPassword');
    const { user } = await open(client, '/account');

    await user.type(await screen.findByLabelText('New password'), 'short');
    await user.click(button('Set password'));

    expect(screen.getByText('Use at least 10 characters.')).toBeInTheDocument();
    expect(set).not.toHaveBeenCalled();
  });

  it('says so when the server has sign-in switched off and so has no password to set', async () => {
    const client = createMockClient({ delayMs: 0 });
    vi.spyOn(client, 'setPassword').mockRejectedValue(new AssistantApiError('unknown', 'Not Found', 404));
    const { user } = await open(client, '/account');

    await user.type(await screen.findByLabelText('New password'), PASSWORD);
    await user.click(button('Set password'));

    expect(await screen.findByRole('alert')).toHaveTextContent('This server has sign-in switched off');
  });

  it('is not offered by a backend that signs in by link only', async () => {
    const client = createMockClient({ delayMs: 0 });
    const me = await client.me();
    vi.spyOn(client, 'me').mockResolvedValue({ ...me, has_password: null });

    await open(client, '/account');

    expect(await screen.findByText('There is no page at this address')).toBeInTheDocument();
    expect(screen.queryByRole('link', { name: 'Account' })).not.toBeInTheDocument();
  });
});

describe('password routes of the HTTP adapter', () => {
  type Call = [string, RequestInit];
  const json = (body: unknown, status = 200) =>
    new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
  const SESSION = {
    token: 'session-1',
    expires_at: '2026-12-17T10:00:00Z',
    user: { id: 'u1', email: 'student@example.edu', name: null, role: 'student', has_password: true },
  };

  function clientWith(...responses: Response[]) {
    const queue = [...responses];
    const fetchMock = vi.fn(async () => queue.shift() ?? json({}, 500));
    const client = createHttpClient({ fetch: fetchMock as unknown as typeof fetch, getToken: () => 'token-1' });
    return { client, call: (index = 0) => fetchMock.mock.calls[index] as unknown as Call };
  }

  it('registers, signs in and sets a password at the agreed paths', async () => {
    const { client, call } = clientWith(
      new Response('', { status: 202 }),
      json(SESSION),
      new Response(null, { status: 204 }),
      new Response(null, { status: 204 }),
    );

    await client.register(' student@example.edu ', PASSWORD);
    expect(await client.startPasswordSession('student@example.edu', PASSWORD)).toEqual(SESSION);
    await client.setPassword('a brand new password', PASSWORD);
    await client.setPassword('a brand new password');

    expect([call(0)[0], call(0)[1].method]).toEqual(['/api/auth/register', 'POST']);
    expect(JSON.parse(call(0)[1].body as string)).toEqual({ email: 'student@example.edu', password: PASSWORD });
    expect([call(1)[0], call(1)[1].method]).toEqual(['/api/auth/password-sessions', 'POST']);
    expect(JSON.parse(call(1)[1].body as string)).toEqual({ email: 'student@example.edu', password: PASSWORD });
    expect([call(2)[0], call(2)[1].method]).toEqual(['/api/me/password', 'PUT']);
    expect(JSON.parse(call(2)[1].body as string)).toEqual({ password: 'a brand new password', current_password: PASSWORD });
    expect(JSON.parse(call(3)[1].body as string)).toEqual({ password: 'a brand new password' });
  });

  it.each([
    ['invalid_credentials', 401],
    ['weak_password', 422],
  ] as const)('reads the %s refusal', async (code, status) => {
    const { client } = clientWith(json({ error: { code, message: 'No.' } }, status));

    await expect(client.startPasswordSession('student@example.edu', PASSWORD)).rejects.toMatchObject({ code, status });
  });
});
