import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createMockClient, MOCK_ADMIN_EMAIL, MOCK_STUDENT_EMAIL, type MockClient } from './api/mock/mockClient';
import { AssistantApiError, type AssistantClient } from './api/types';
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
