import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createHttpClient } from './api/httpClient';
import { createMockClient, MOCK_OAUTH_CODE, type MockClient } from './api/mock/mockClient';
import { parseConnector } from './api/parse';
import { AssistantApiError } from './api/types';
import { Connections, leaveToApprove } from './components/Connections';
import { ConnectorCallbackPage } from './pages/ConnectorCallbackPage';
import { Root } from './Root';
import { connectorCallbackName, ownPath } from './router';
import { clearSession } from './session';

const json = (status: number, body: unknown) =>
  new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });

/** Start a connection in the mock and give back what Atlassian would send the browser back with. */
async function approved(client: MockClient, returnTo?: string): Promise<string> {
  const start = await client.startConnection('jira', returnTo);
  return start.authorize_url.slice(start.authorize_url.indexOf('?'));
}

beforeEach(() => window.history.replaceState(null, '', '/account'));
afterEach(() => vi.restoreAllMocks());

describe('connecting Jira by signing in to it', () => {
  it('has no form: Connect asks the server where to go and sends the browser there, unchanged', async () => {
    const client = createMockClient({ delayMs: 0 });
    const start = vi.spyOn(client, 'startConnection').mockResolvedValue({
      authorize_url: 'https://auth.atlassian.com/authorize?state=abc&x=1',
      expires_at: '2026-12-16T09:22:00Z',
    });
    const leave = vi.fn(() => true);
    render(<Connections client={client} leave={leave} />);
    const user = userEvent.setup();

    await user.click(await screen.findByRole('button', { name: 'Connect Jira' }));

    await waitFor(() => expect(leave).toHaveBeenCalledWith('https://auth.atlassian.com/authorize?state=abc&x=1'));
    expect(start).toHaveBeenCalledWith('jira', '/account', expect.anything());
    expect(screen.queryByRole('form')).not.toBeInTheDocument();
    expect(screen.queryByLabelText('API token')).not.toBeInTheDocument();
    expect(screen.getByText(/No password or token is typed here/)).toBeInTheDocument();
  });

  it('says so, and connects nothing, when the server refuses to start or the address is not one to go to', async () => {
    const client = createMockClient({ delayMs: 0 });
    const start = vi.spyOn(client, 'startConnection').mockRejectedValue(new AssistantApiError('rate_limited', 'x', 429, 'r', 120));
    const leave = vi.fn(() => false);
    render(<Connections client={client} leave={leave} />);
    const user = userEvent.setup();

    await user.click(await screen.findByRole('button', { name: 'Connect Jira' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Too many tries. Wait 2 minutes and try again.');
    expect(leave).not.toHaveBeenCalled();

    start.mockResolvedValue({ authorize_url: 'http://not-https.example/authorize', expires_at: 'x' });
    await user.click(screen.getByRole('button', { name: 'Connect Jira' }));
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent("Jira's sign-in page could not be opened. Nothing was connected."));
  });

  it('only leaves for an https address or a path on this site', () => {
    const assign = vi.fn();
    vi.stubGlobal('location', { ...window.location, origin: window.location.origin, assign });

    expect(leaveToApprove('http://auth.example/authorize')).toBe(false);
    expect(leaveToApprove('javascript:alert(1)')).toBe(false);
    expect(assign).not.toHaveBeenCalled();
    expect(leaveToApprove('https://auth.atlassian.com/authorize?state=abc')).toBe(true);
    expect(assign).toHaveBeenCalledWith('https://auth.atlassian.com/authorize?state=abc');
    vi.unstubAllGlobals();
  });

  it('shows the site in use, and after disconnecting says how to withdraw the approval at Atlassian', async () => {
    const client = createMockClient({ delayMs: 0, connected: true });
    render(<Connections client={client} leave={() => true} />);
    const user = userEvent.setup();

    expect(await screen.findByText(/Team site/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Connect again to Jira' })).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Disconnect Jira' }));
    expect(await screen.findByText(/this site has forgotten its access.*remove the app under connected apps in your Atlassian account/)).toBeInTheDocument();
    expect(screen.getByText('Not connected')).toBeInTheDocument();
  });
});

describe('coming back from Atlassian', () => {
  it('hands the code and state over once, then returns to where the user started', async () => {
    const client = createMockClient({ delayMs: 0 });
    const search = await approved(client, '/schedule');
    const finish = vi.spyOn(client, 'finishConnection');
    window.history.replaceState(null, '', `/connectors/jira/callback${search}`);

    const { rerender } = render(<ConnectorCallbackPage client={client} name="jira" search={search} />);
    rerender(<ConnectorCallbackPage client={client} name="jira" search={search} />);

    await waitFor(() => expect(window.location.pathname).toBe('/schedule'));
    expect(finish).toHaveBeenCalledTimes(1);
    expect(finish).toHaveBeenCalledWith('jira', MOCK_OAUTH_CODE, expect.stringMatching(/^mock-state-/));
    expect((await client.listConnectors())[0]).toMatchObject({ connected: true, site: { name: 'Team site' } });
  });

  it('calls nothing and says it was cancelled when the user declined', async () => {
    const client = createMockClient({ delayMs: 0 });
    const finish = vi.spyOn(client, 'finishConnection');

    render(<ConnectorCallbackPage client={client} name="jira" search="?error=access_denied&state=mock-state-1" />);

    expect(await screen.findByRole('heading', { name: 'Jira was not connected' })).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Back to Account' })).toHaveAttribute('href', '/account');
    expect(finish).not.toHaveBeenCalled();
  });

  it('asks which site when the account reaches several, and connects with the one picked', async () => {
    const client = createMockClient({ delayMs: 0, jiraSites: 2 });
    const search = await approved(client);
    const choose = vi.spyOn(client, 'chooseConnectorSite');
    render(<ConnectorCallbackPage client={client} name="jira" search={search} />);
    const user = userEvent.setup();

    expect(await screen.findByRole('heading', { name: 'Which Jira site?' })).toBeInTheDocument();
    await user.click(screen.getByRole('radio', { name: /Team site 2/ }));
    await user.click(screen.getByRole('button', { name: 'Use this site' }));

    await waitFor(() => expect(window.location.pathname).toBe('/account'));
    expect(choose).toHaveBeenCalledWith('jira', 'mock-site-2');
  });

  it('keeps the choice open when the site picked cannot be reached', async () => {
    const client = createMockClient({ delayMs: 0, jiraSites: 2 });
    const search = await approved(client);
    vi.spyOn(client, 'chooseConnectorSite').mockRejectedValue(new AssistantApiError('connector_unavailable', 'x', 503));
    window.history.replaceState(null, '', '/connectors/jira/callback');
    render(<ConnectorCallbackPage client={client} name="jira" search={search} />);
    const user = userEvent.setup();

    await user.click(await screen.findByRole('button', { name: 'Use this site' }));

    expect(await screen.findByRole('alert')).toHaveTextContent('That site could not be reached, so nothing changed.');
    expect(screen.getByRole('button', { name: 'Use this site' })).toBeEnabled();
    expect(window.location.pathname).toBe('/connectors/jira/callback');
  });

  it('treats a reload after success as success, by asking the server whether it connected', async () => {
    const client = createMockClient({ delayMs: 0 });
    const search = await approved(client);
    await client.finishConnection('jira', MOCK_OAUTH_CODE, new URLSearchParams(search).get('state')!);
    window.history.replaceState(null, '', '/connectors/jira/callback');

    // A new page load: the state has been used, so the server refuses it.
    render(<ConnectorCallbackPage client={client} name="jira" search={`${search}&reload=1`.replace('mock-code', MOCK_OAUTH_CODE)} />);

    await waitFor(() => expect(window.location.pathname).toBe('/account'));
  });

  it('says the approval can no longer be used when it is stale and nothing is connected', async () => {
    const client = createMockClient({ delayMs: 0 });
    render(<ConnectorCallbackPage client={client} name="jira" search="?code=x&state=never-issued" />);

    expect(await screen.findByRole('heading', { name: 'That approval can no longer be used' })).toBeInTheDocument();
    expect(screen.getByRole('alert')).toHaveTextContent('Nothing was connected. Start again from the Account page.');
  });

  it('never returns to an address that is not a path on this site', async () => {
    const client = createMockClient({ delayMs: 0 });
    const search = await approved(client);
    const state = new URLSearchParams(search).get('state')!;
    const real = await client.finishConnection('jira', MOCK_OAUTH_CODE, state);
    vi.spyOn(client, 'finishConnection').mockResolvedValue({ ...real, return_to: '//evil.example/x' });
    window.history.replaceState(null, '', '/connectors/jira/callback');

    render(<ConnectorCallbackPage client={client} name="jira" search="?code=c2&state=s2" />);

    await waitFor(() => expect(window.location.pathname).toBe('/account'));
  });
});

describe('the whole way round, in the app', () => {
  it('goes from Connect on the Account page, through the return page, back to Account, connected', async () => {
    clearSession();
    window.history.replaceState(null, '', '/account');
    render(<Root client={createMockClient({ delayMs: 0 })} />);
    const user = userEvent.setup();

    await user.click(await screen.findByRole('button', { name: 'Connect Jira' }));

    expect(await screen.findByText('Connected')).toBeInTheDocument();
    expect(window.location.pathname).toBe('/account');
    expect(window.location.search).toBe('');
    expect(screen.getByText(/Team site/)).toBeInTheDocument();
  });

  it('has no page at the return address for someone signed out', async () => {
    clearSession();
    window.history.replaceState(null, '', '/connectors/jira/callback?code=c&state=s');
    render(<Root client={createMockClient({ delayMs: 0, signedIn: false })} />);

    await waitFor(() => expect(window.location.pathname).toBe('/sign-in'));
  });
});

describe('the pieces underneath', () => {
  it('recognises the callback address and what counts as a path on this site', () => {
    expect(connectorCallbackName('/connectors/jira/callback')).toBe('jira');
    expect(connectorCallbackName('/connectors/jira')).toBeNull();
    expect(connectorCallbackName('/connectors/../callback')).toBeNull();

    expect(ownPath('/schedule')).toBe('/schedule');
    for (const bad of ['//evil.example', 'https://evil.example', '/a\\b', 'schedule', '', null, `/${'a'.repeat(200)}`]) {
      expect(ownPath(bad)).toBeNull();
    }
  });

  it('reads a connector from a server with sign-in, and from one from before it', () => {
    const base = { name: 'jira', title: 'Jira', connected: true, account: 'Ada', connected_at: null, fields: [] };
    expect(parseConnector({ ...base, auth: 'oauth', site: { id: '1', name: 'Team', url: 'https://team.atlassian.net' } })).toMatchObject({
      auth: 'oauth',
      site: { id: '1', name: 'Team', url: 'https://team.atlassian.net' },
    });
    expect(parseConnector(base)).toMatchObject({ auth: 'credentials', site: null });
  });

  it('calls the four routes as the contract gives them', async () => {
    const connector = { name: 'jira', title: 'Jira', connected: false, account: null, connected_at: null, fields: [], auth: 'oauth', site: null };
    const site = { id: 's1', name: 'Team site', url: 'https://team.atlassian.net' };
    const calls: [string, string, unknown][] = [];
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = new URL(String(input));
      calls.push([init?.method ?? 'GET', url.pathname, init?.body ? JSON.parse(String(init.body)) : undefined]);
      if (url.pathname.endsWith('/oauth/start')) return json(200, { authorize_url: 'https://auth.atlassian.com/authorize?state=s', expires_at: '2026-12-16T09:22:00Z' });
      if (url.pathname.endsWith('/oauth/callback')) {
        return calls.filter((call) => call[1].endsWith('/oauth/callback')).length === 1
          ? json(200, { connector, return_to: '/schedule' })
          : json(422, { error: { code: 'oauth_state_invalid', message: 'Used.' } });
      }
      if (url.pathname.endsWith('/sites')) return json(200, { sites: [site] });
      return json(200, { ...connector, connected: true, site });
    });
    const client = createHttpClient({ baseUrl: 'http://api.test' });

    expect((await client.startConnection('jira', '/schedule')).authorize_url).toBe('https://auth.atlassian.com/authorize?state=s');
    await client.startConnection('jira');
    expect(await client.finishConnection('jira', 'c', 's')).toEqual({ connector, return_to: '/schedule' });
    await expect(client.finishConnection('jira', 'c', 's')).rejects.toMatchObject({ code: 'oauth_state_invalid', status: 422 });
    expect(await client.listConnectorSites('jira')).toEqual([site]);
    expect(await client.chooseConnectorSite('jira', 's1')).toMatchObject({ connected: true, site });

    expect(calls).toEqual([
      ['POST', '/connectors/jira/oauth/start', { return_to: '/schedule' }],
      ['POST', '/connectors/jira/oauth/start', undefined],
      ['POST', '/connectors/jira/oauth/callback', { code: 'c', state: 's' }],
      ['POST', '/connectors/jira/oauth/callback', { code: 'c', state: 's' }],
      ['GET', '/connectors/jira/sites', undefined],
      ['PUT', '/connectors/jira/site', { id: 's1' }],
    ]);
  });
});
