import { act, render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { createHttpClient } from './api/httpClient';
import { createMockClient, MOCK_REJECTED_TOKEN, type MockClient } from './api/mock/mockClient';
import { parseConnectors } from './api/parse';
import { AssistantApiError } from './api/types';
import { App } from './App';
import { Connections } from './components/Connections';

const GOOD = { site: 'https://team.atlassian.net', email: 'ada@example.edu', token: 'tok-123' };

async function open(client: MockClient, listed = true) {
  render(<Connections client={client} />);
  if (listed) await screen.findByRole('region', { name: 'Connected tools' });
  else await act(async () => new Promise((done) => setTimeout(done, 20)));
  return userEvent.setup();
}

async function fill(user: ReturnType<typeof userEvent.setup>, values: Partial<typeof GOOD>) {
  if (values.site) await user.type(screen.getByLabelText('Jira site'), values.site);
  if (values.email) await user.type(screen.getByLabelText('Email'), values.email);
  if (values.token) await user.type(screen.getByLabelText('API token'), values.token);
}

afterEach(() => vi.restoreAllMocks());

describe('connected tools on the Account page', () => {
  it('shows nothing when the server has no connectors, or cannot say', async () => {
    await open(createMockClient({ delayMs: 0, jiraAuth: 'credentials', connectors: false }), false);
    expect(screen.queryByRole('region', { name: 'Connected tools' })).not.toBeInTheDocument();

    const client = createMockClient({ delayMs: 0, jiraAuth: 'credentials' });
    vi.spyOn(client, 'listConnectors').mockRejectedValue(new AssistantApiError('storage_unavailable', 'x', 503));
    await open(client, false);
    expect(screen.queryByRole('region', { name: 'Connected tools' })).not.toBeInTheDocument();
  });

  it('connects with the fields the server lists, keeps the token out of sight, and then forgets what was typed', async () => {
    const client = createMockClient({ delayMs: 0, jiraAuth: 'credentials' });
    const connect = vi.spyOn(client, 'connect');
    const user = await open(client);

    expect(screen.getByText('Not connected')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Connect Jira' }));
    const form = screen.getByRole('form', { name: 'Connect Jira' });
    expect(screen.getByLabelText('API token')).toHaveAttribute('type', 'password');
    expect(screen.getByLabelText('API token')).toHaveAttribute('autocomplete', 'off');
    expect(screen.getByLabelText('Jira site')).toHaveAttribute('type', 'text');

    await fill(user, { ...GOOD, site: `  ${GOOD.site} ` });
    await user.click(within(form).getByRole('button', { name: 'Connect' }));

    expect(await screen.findByText('Jira is connected as Ada Student.')).toBeInTheDocument();
    expect(connect).toHaveBeenCalledWith('jira', GOOD, expect.anything());
    expect(screen.getByText('Connected')).toBeInTheDocument();
    // The form is gone, and with it the token.
    expect(screen.queryByLabelText('API token')).not.toBeInTheDocument();
    expect(document.body.innerHTML).not.toContain(GOOD.token);
  });

  it('asks for every field before sending anything', async () => {
    const client = createMockClient({ delayMs: 0, jiraAuth: 'credentials' });
    const connect = vi.spyOn(client, 'connect');
    const user = await open(client);
    await user.click(screen.getByRole('button', { name: 'Connect Jira' }));
    await fill(user, { site: GOOD.site });
    await user.click(screen.getByRole('button', { name: 'Connect' }));

    expect(screen.getByText('Email is needed.')).toBeInTheDocument();
    expect(screen.getByText('API token is needed.')).toBeInTheDocument();
    expect(screen.getByLabelText('Email')).toHaveAttribute('aria-invalid', 'true');
    expect(connect).not.toHaveBeenCalled();
  });

  it.each([
    [{ ...GOOD, token: MOCK_REJECTED_TOKEN }, /Jira refused those details.*Nothing was saved/],
    [{ ...GOOD, site: 'https://example.com' }, /not in the form Jira expects/],
  ])('says why a connection was refused and keeps the form', async (values, message) => {
    const user = await open(createMockClient({ delayMs: 0, jiraAuth: 'credentials' }));
    await user.click(screen.getByRole('button', { name: 'Connect Jira' }));
    await fill(user, values);
    await user.click(screen.getByRole('button', { name: 'Connect' }));

    expect(await screen.findByRole('alert')).toHaveTextContent(message);
    expect(screen.getByLabelText('Jira site')).toHaveValue(values.site);
    expect(screen.getByText('Not connected')).toBeInTheDocument();
  });

  it('says how long to wait after too many tries, and when the service cannot be reached', async () => {
    const client = createMockClient({ delayMs: 0, jiraAuth: 'credentials' });
    const connect = vi.spyOn(client, 'connect');
    const user = await open(client);
    await user.click(screen.getByRole('button', { name: 'Connect Jira' }));
    await fill(user, GOOD);

    connect.mockRejectedValueOnce(new AssistantApiError('rate_limited', 'x', 429, undefined, 420));
    await user.click(screen.getByRole('button', { name: 'Connect' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Too many tries. Wait 7 minutes and try again.');

    connect.mockRejectedValueOnce(new AssistantApiError('connector_unavailable', 'x', 503));
    await user.click(screen.getByRole('button', { name: 'Connect' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Jira could not be reached. Nothing was saved; try again shortly.');
  });

  it('disconnects, and says that nothing changed in the service', async () => {
    const client = createMockClient({ delayMs: 0, jiraAuth: 'credentials', connected: true });
    const user = await open(client);
    expect(screen.getByText('Connected').closest('p')).toHaveTextContent(/^Connected as Ada Student · since /);

    await user.click(screen.getByRole('button', { name: 'Disconnect Jira' }));

    expect(await screen.findByText('Jira is disconnected. Nothing was changed in Jira itself.')).toBeInTheDocument();
    expect(screen.getByText('Not connected')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Connect Jira' })).toBeInTheDocument();
  });

  it('closing the form drops what was typed', async () => {
    const user = await open(createMockClient({ delayMs: 0, jiraAuth: 'credentials' }));
    await user.click(screen.getByRole('button', { name: 'Connect Jira' }));
    await fill(user, GOOD);
    await user.click(screen.getByRole('button', { name: 'Cancel' }));
    await user.click(screen.getByRole('button', { name: 'Connect Jira' }));
    expect(screen.getByLabelText('API token')).toHaveValue('');
  });
});

describe('connecting and the assistant', () => {
  it('proposes an action only once the user is connected, and cancels pending ones on disconnect', async () => {
    const client = createMockClient({ delayMs: 0, jiraAuth: 'credentials' });
    const ask = 'Create these backlog items in Jira project DEMO';
    const id = (await client.createConversation()).id;

    expect((await client.ask(ask, { conversationId: id })).proposed_action).toBeUndefined();
    await client.connect('jira', GOOD);
    const action = (await client.ask(ask, { conversationId: id })).proposed_action!;
    expect(action.status).toBe('pending');

    await client.disconnect('jira');
    expect((await client.getAction(action.id)).status).toBe('cancelled');
    await expect(client.confirmAction(action.id)).rejects.toMatchObject({ code: 'action_not_pending' });
  });

  it('does not show the section on the Ask page', async () => {
    render(<App client={createMockClient({ delayMs: 0, jiraAuth: 'credentials' })} />);
    await act(async () => {});
    expect(screen.queryByRole('region', { name: 'Connected tools' })).not.toBeInTheDocument();
  });
});

describe('reading connectors from the backend', () => {
  const jira = {
    name: 'jira', title: 'Jira', connected: true, account: 'Ada Student', connected_at: '2026-12-13T09:12:00Z',
    fields: [{ name: 'site', label: 'Jira site', secret: false }, { name: 'token', label: 'API token', secret: true }],
  };

  it('reads the list and refuses one it cannot use', () => {
    expect(parseConnectors({ connectors: [jira] })).toMatchObject([jira]);
    expect(parseConnectors({ connectors: [] })).toEqual([]);
    expect(() => parseConnectors({ connectors: [{ ...jira, fields: null }] })).toThrow(AssistantApiError);
    expect(() => parseConnectors({})).toThrow(AssistantApiError);
  });

  it('uses the connector routes, and treats a server without them as offering none', async () => {
    const calls: Array<[string, string, unknown]> = [];
    let listStatus = 200;
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const path = String(input).replace(/^https?:\/\/[^/]+/, '');
      calls.push([init?.method ?? 'GET', path, init?.body ? JSON.parse(String(init.body)) : undefined]);
      const json = (status: number, value: unknown) =>
        new Response(JSON.stringify(value), { status, headers: { 'Content-Type': 'application/json' } });
      if (init?.method === 'DELETE') return new Response(null, { status: 204 });
      if (init?.method === 'PUT') {
        return json(422, { error: { code: 'connector_rejected_credentials', message: 'x', request_id: 'r' } });
      }
      return listStatus === 200 ? json(200, { connectors: [jira] }) : json(404, { detail: 'Not Found' });
    }));
    const client = createHttpClient({ baseUrl: 'http://api.test' });

    expect(await client.listConnectors()).toMatchObject([jira]);
    await expect(client.connect('jira', GOOD)).rejects.toMatchObject({ code: 'connector_rejected_credentials', status: 422 });
    await client.disconnect('jira');
    listStatus = 404;
    expect(await client.listConnectors()).toEqual([]);

    expect(calls.slice(0, 3)).toEqual([
      ['GET', '/connectors', undefined],
      ['PUT', '/connectors/jira/credentials', { credentials: GOOD }],
      ['DELETE', '/connectors/jira/credentials', undefined],
    ]);
    vi.unstubAllGlobals();
  });
});
