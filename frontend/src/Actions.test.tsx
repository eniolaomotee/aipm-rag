import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { createHttpClient } from './api/httpClient';
import { createMockClient, type MockClient } from './api/mock/mockClient';
import { parseAction, parseAnswer } from './api/parse';
import { AssistantApiError, type ConnectorAction } from './api/types';
import { App } from './App';
import { ActionCard, type ActionClient } from './components/ActionCard';

const ASK = 'Create these backlog items in Jira project demo';

async function propose(client: MockClient) {
  render(<App client={client} />);
  await act(async () => {});
  const user = userEvent.setup();
  await user.type(screen.getByRole('textbox'), ASK);
  await user.keyboard('{Enter}');
  const card = await screen.findByRole('region', { name: 'Create 3 issues in Jira project DEMO' });
  return { user, card };
}

const action: ConnectorAction = {
  id: 'a1',
  connector: 'jira',
  operation: 'create_issues',
  summary: 'Create 1 issue in Jira project DEMO',
  details: { project: 'DEMO', items: [{ type: 'Story', summary: 'Sign in', description: '' }] },
  status: 'pending',
  result: null,
  conversation_id: null,
  message_id: null,
  created_at: '2026-12-14T09:00:00Z',
  expires_at: new Date(Date.now() + 30 * 60_000).toISOString(),
};

function stub(over: Partial<ActionClient> = {}): ActionClient {
  return {
    getAction: vi.fn(async () => action),
    confirmAction: vi.fn(async () => ({ ...action, status: 'done' as const, result: { summary: 'Created 1 issue', data: [] } })),
    cancelAction: vi.fn(async () => ({ ...action, status: 'cancelled' as const })),
    ...over,
  };
}

afterEach(() => vi.restoreAllMocks());

describe('an action a connector proposes', () => {
  it('shows exactly what will be sent, and what was read, before anything runs', async () => {
    const client = createMockClient({ delayMs: 0, connected: true });
    const confirm = vi.spyOn(client, 'confirmAction');
    const { card } = await propose(client);

    expect(within(card).getByText('Project')).toBeInTheDocument();
    expect(within(card).getByText('DEMO')).toBeInTheDocument();
    const items = within(within(card).getByRole('list', { name: 'What will be sent' })).getAllByRole('listitem');
    expect(items).toHaveLength(3);
    expect(items[0]).toHaveTextContent('Story');
    expect(items[0]).toHaveTextContent('As a student, I can sign in with my email');
    expect(items[0]).toHaveTextContent('A link is emailed; no password is needed.');
    expect(within(card).getByText(/Nothing is changed in Jira until you confirm/)).toBeInTheDocument();
    expect(within(card).queryByText(/offer ends/)).not.toBeInTheDocument();
    expect(screen.getByRole('list', { name: 'Read from your connected tools' })).toHaveTextContent(
      'Read from JiraListed 2 projects the account can see',
    );
    // Not a document answer: no sources, and nothing has run.
    expect(screen.queryByRole('region', { name: 'Sources' })).not.toBeInTheDocument();
    expect(confirm).not.toHaveBeenCalled();
  });

  it('runs on Confirm, once, and links to what was created', async () => {
    const client = createMockClient({ delayMs: 0, connected: true });
    const confirm = vi.spyOn(client, 'confirmAction');
    const { user, card } = await propose(client);

    await user.click(within(card).getByRole('button', { name: 'Confirm' }));

    expect(await within(card).findByText('Created 3 issues in Jira project DEMO')).toBeInTheDocument();
    const made = within(within(card).getByRole('list', { name: 'What was changed' })).getAllByRole('link');
    expect(made.map((link) => link.getAttribute('href'))).toEqual([
      'https://example.atlassian.net/browse/DEMO-1',
      'https://example.atlassian.net/browse/DEMO-2',
      'https://example.atlassian.net/browse/DEMO-3',
    ]);
    expect(made[0]).toHaveAttribute('rel', 'noopener noreferrer');
    expect(within(card).queryByRole('button', { name: 'Confirm' })).not.toBeInTheDocument();
    expect(within(card).queryByRole('button', { name: 'Cancel' })).not.toBeInTheDocument();
    expect(confirm).toHaveBeenCalledTimes(1);
  });

  it('cancels without changing anything', async () => {
    const client = createMockClient({ delayMs: 0, connected: true });
    const confirm = vi.spyOn(client, 'confirmAction');
    const { user, card } = await propose(client);

    await user.click(within(card).getByRole('button', { name: 'Cancel' }));

    expect(await within(card).findByText('Cancelled. Nothing was changed in Jira.')).toBeInTheDocument();
    expect(within(card).queryByRole('button', { name: 'Confirm' })).not.toBeInTheDocument();
    expect(confirm).not.toHaveBeenCalled();
  });

  it('says what was created when the service stopped part way', async () => {
    const { user, card } = await propose(createMockClient({ delayMs: 0, connected: true, actionOutcome: 'partial' }));
    await user.click(within(card).getByRole('button', { name: 'Confirm' }));

    expect(await within(card).findByText(/This was not completed/)).toBeInTheDocument();
    expect(within(card).getByText(/1 item was created before it stopped/)).toBeInTheDocument();
    expect(within(card).getByRole('link', { name: /DEMO-1/ })).toBeInTheDocument();
    expect(within(card).queryByRole('button', { name: 'Confirm' })).not.toBeInTheDocument();
  });

  it('tells the user to check the service when the outcome is not known', async () => {
    const { user, card } = await propose(createMockClient({ delayMs: 0, connected: true, actionOutcome: 'outcome_unknown' }));
    await user.click(within(card).getByRole('button', { name: 'Confirm' }));
    expect(await within(card).findByText(/It is not known whether this was done. Check Jira before asking again/)).toBeInTheDocument();
  });

  it('treats a request to create things as an ordinary question when nothing is connected', async () => {
    render(<App client={createMockClient({ delayMs: 0 })} />);
    await act(async () => {});
    const user = userEvent.setup();
    await user.type(screen.getByRole('textbox'), ASK);
    await user.keyboard('{Enter}');
    expect(await screen.findByRole('heading', { name: ASK })).toBeInTheDocument();
    await waitFor(() => expect(screen.getByRole('region', { name: 'Sources' })).toBeInTheDocument());
    expect(screen.queryByRole('button', { name: 'Confirm' })).not.toBeInTheDocument();
  });
});

describe('the action card', () => {
  it('shows where a stored action stands now, not as it was proposed', async () => {
    const done = { ...action, status: 'done' as const, result: { summary: 'Created 1 issue', data: [{ key: 'DEMO-9', url: 'https://x.atlassian.net/browse/DEMO-9' }] } };
    render(<ActionCard action={action} client={stub({ getAction: vi.fn(async () => done) })} />);

    expect(await screen.findByText('Created 1 issue')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Confirm' })).not.toBeInTheDocument();
  });

  it('after a confirmation that failed on the way, asks where the action stands before saying so', async () => {
    const done = { ...action, status: 'done' as const, result: { summary: 'Created 1 issue', data: [] } };
    const getAction = vi.fn().mockResolvedValueOnce(action).mockResolvedValueOnce(done);
    const client = stub({ getAction, confirmAction: vi.fn().mockRejectedValue(new AssistantApiError('timeout', 'x')) });
    render(<ActionCard action={action} client={client} />);
    await act(async () => {});

    await userEvent.setup().click(screen.getByRole('button', { name: 'Confirm' }));

    // The server did run it: the result is shown, and no error.
    expect(await screen.findByText('Created 1 issue')).toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('keeps the buttons and says why when a confirmation did not reach the server', async () => {
    const client = stub({ confirmAction: vi.fn().mockRejectedValue(new AssistantApiError('network_error', 'x')) });
    render(<ActionCard action={action} client={client} />);
    await act(async () => {});

    await userEvent.setup().click(screen.getByRole('button', { name: 'Confirm' }));

    expect(await screen.findByRole('alert')).toHaveTextContent(/^It could not be confirmed: /);
    expect(screen.getByRole('button', { name: 'Confirm' })).toBeEnabled();
  });

  it('shows the true status when the action was already dealt with elsewhere', async () => {
    const cancelled = { ...action, status: 'cancelled' as const };
    const getAction = vi.fn().mockResolvedValueOnce(action).mockResolvedValueOnce(cancelled);
    const client = stub({ getAction, confirmAction: vi.fn().mockRejectedValue(new AssistantApiError('action_not_pending', 'x', 409)) });
    render(<ActionCard action={action} client={client} />);
    await act(async () => {});

    await userEvent.setup().click(screen.getByRole('button', { name: 'Confirm' }));

    expect(await screen.findByText('Cancelled. Nothing was changed in Jira.')).toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('stops offering an action whose time has passed', async () => {
    const late = { ...action, expires_at: new Date(Date.now() - 1000).toISOString() };
    render(<ActionCard action={late} client={stub({ getAction: vi.fn(async () => late) })} />);
    expect(await screen.findByText(/This offer ended without being confirmed/)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Confirm' })).not.toBeInTheDocument();
  });

  it('does not make a link of an address that is not https', () => {
    const done = {
      ...action,
      status: 'done' as const,
      result: { summary: 'Created 2 issues', data: [{ key: 'DEMO-1', url: 'javascript:alert(1)' }, { key: 'DEMO-2', url: 'http://x.test/DEMO-2' }] },
    };
    render(<ActionCard action={done} />);
    expect(screen.getByText('DEMO-1')).toBeInTheDocument();
    expect(screen.queryByRole('link')).not.toBeInTheDocument();
  });

  it('links to the one thing an operation on one thing changed', () => {
    const moved = {
      ...action,
      operation: 'move_issue',
      summary: 'Move DEMO-4 to Done',
      details: { issue: 'DEMO-4', status: 'Done' },
      status: 'done' as const,
      result: { summary: 'Moved DEMO-4 to Done', data: { key: 'DEMO-4', url: 'https://x.atlassian.net/browse/DEMO-4' } },
    };
    render(<ActionCard action={moved} />);
    expect(screen.getByText('Issue')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: /DEMO-4/ })).toHaveAttribute('href', 'https://x.atlassian.net/browse/DEMO-4');
  });

  it('offers nothing to press when the backend has no action routes', () => {
    render(<ActionCard action={action} />);
    expect(screen.getByRole('button', { name: 'Confirm' })).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Cancel' })).toBeDisabled();
  });
});

describe('reading actions from the backend', () => {
  const body = {
    id: '4c2e', connector: 'jira', operation: 'create_issues', summary: 'Create 2 issues in project DEMO',
    details: { project: 'DEMO', items: [] }, status: 'pending', result: null,
    conversation_id: '6f1c', message_id: 'a2', created_at: '2026-12-13T09:20:00Z', expires_at: '2026-12-13T09:50:00Z',
  };
  const answer = {
    basis: 'connectors', answer: 'I can do this.', sources: [], insufficient_context: false, evidence_level: 'none',
    limitation: null, retrieved_chunk_ids: [], rejected_citations: [],
    connector_reads: [{ connector: 'jira', operation: 'list_issues', summary: 'Listed 12 open issues in project DEMO' }],
    proposed_action: body,
  };

  it('keeps the action and the reads of an answer', () => {
    const parsed = parseAnswer(answer);
    expect(parsed.proposed_action).toEqual(body);
    expect(parsed.connector_reads).toHaveLength(1);
    expect(parseAnswer({ ...answer, proposed_action: null, connector_reads: [] }).proposed_action).toBeUndefined();
  });

  it('refuses an action it could not show in full', () => {
    expect(() => parseAction({ ...body, status: 'paused' })).toThrow(AssistantApiError);
    expect(() => parseAction({ ...body, details: 'two issues' })).toThrow(AssistantApiError);
    expect(() => parseAction({ ...body, summary: '' })).toThrow(AssistantApiError);
    expect(() => parseAnswer({ ...answer, proposed_action: { ...body, details: null } })).toThrow(AssistantApiError);
  });

  it('confirms and cancels through the action routes, and reports one that is no longer pending', async () => {
    const calls: string[] = [];
    const fetchStub = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const path = String(input).replace(/^https?:\/\/[^/]+/, '');
      calls.push(`${init?.method} ${path}`);
      if (path.endsWith('/cancel')) {
        return new Response(JSON.stringify({ error: { code: 'action_not_pending', message: 'x', request_id: 'r' } }), {
          status: 409, headers: { 'Content-Type': 'application/json' },
        });
      }
      return new Response(JSON.stringify({ ...body, status: 'done', result: { summary: 'ok', data: [] } }), {
        status: 200, headers: { 'Content-Type': 'application/json' },
      });
    });
    vi.stubGlobal('fetch', fetchStub);
    const client = createHttpClient({ baseUrl: 'http://api.test' });

    expect((await client.confirmAction('4c 2e')).status).toBe('done');
    await client.getAction('4c2e');
    await expect(client.cancelAction('4c2e')).rejects.toMatchObject({ code: 'action_not_pending', status: 409 });
    expect(calls).toEqual(['POST /actions/4c%202e/confirm', 'GET /actions/4c2e', 'POST /actions/4c2e/cancel']);
    vi.unstubAllGlobals();
  });
});
