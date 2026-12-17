import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { MOCK_MESSAGE, toolAskedFor, type MockTool } from './api/mock/actions';
import { createMockClient, MOCK_OAUTH_CODE, type MockClient } from './api/mock/mockClient';
import type { ConnectorAction } from './api/types';
import { App } from './App';
import { ActionCard, eventWhen } from './components/ActionCard';
import { Connections } from './components/Connections';
import { ConnectorCallbackPage } from './pages/ConnectorCallbackPage';
import { Root } from './Root';
import { clearSession } from './session';

const ALL: MockTool[] = ['slack', 'google_calendar', 'teams'];

const row = (title: string) => screen.getByRole('heading', { name: title }).closest('li')!;

async function ask(client: MockClient, question: string, summary: string | RegExp) {
  render(<App client={client} />);
  await act(async () => {});
  const user = userEvent.setup();
  await user.type(screen.getByRole('textbox'), question);
  await user.keyboard('{Enter}');
  return { user, card: await screen.findByRole('region', { name: summary }) };
}

const base: ConnectorAction = {
  id: 'a1',
  connector: 'teams',
  operation: 'post_message',
  summary: 'Post a message of 5 characters to the Teams channel “General”',
  details: { team: 'T-1', channel: '19:abc@thread.tacv2', channel_name: 'General', text: 'Hello' },
  status: 'pending',
  result: null,
  conversation_id: null,
  message_id: null,
  created_at: '2026-12-17T09:00:00Z',
  expires_at: new Date(Date.now() + 30 * 60_000).toISOString(),
};

beforeEach(() => {
  clearSession();
  window.history.replaceState(null, '', '/account');
});
afterEach(() => vi.restoreAllMocks());

describe('the other tools on the Account page', () => {
  it('lists only Jira unless the server has more switched on', async () => {
    render(<Connections client={createMockClient({ delayMs: 0 })} leave={() => true} />);
    await screen.findByRole('heading', { name: 'Jira' });
    expect(screen.queryByRole('heading', { name: 'Slack' })).not.toBeInTheDocument();
  });

  it('offers each by sign-in, with no form, and connects one without touching the others', async () => {
    const client = createMockClient({ delayMs: 0, tools: ALL });
    const start = vi.spyOn(client, 'startConnection');
    const leave = vi.fn(() => true);
    render(<Connections client={client} leave={leave} />);
    const user = userEvent.setup();

    for (const title of ['Slack', 'Google Calendar', 'Microsoft Teams']) {
      expect(within(await screen.findByRole('heading', { name: title }).then(() => row(title))).getByText('Not connected')).toBeInTheDocument();
    }
    await user.click(screen.getByRole('button', { name: 'Connect Google Calendar' }));

    await waitFor(() => expect(leave).toHaveBeenCalledWith(expect.stringMatching(/^\/connectors\/google_calendar\/callback\?code=/)));
    expect(start).toHaveBeenCalledWith('google_calendar', '/account', expect.anything());
    expect(screen.queryByRole('form')).not.toBeInTheDocument();
  });

  it.each([
    ['slack', 'Slack', 'Ada Student in PM Course', /remove the app under Manage apps in your Slack workspace/],
    ['google_calendar', 'Google Calendar', 'ada@example.edu', /Third-party apps & services in your Google Account/],
    ['teams', 'Microsoft Teams', 'Ada Student', /App permissions in your Microsoft account/],
  ] as const)('goes the whole way round for %s: Connect, back from the service, connected at once, then disconnected', async (name, title, account, withdraw) => {
    render(<Root client={createMockClient({ delayMs: 0, tools: [name] })} />);
    const user = userEvent.setup();

    await user.click(await screen.findByRole('button', { name: `Connect ${title}` }));

    // No site to choose: straight back to Account, connected.
    await waitFor(() => expect(within(row(title)).getByText('Connected')).toBeInTheDocument());
    expect(window.location.pathname).toBe('/account');
    expect(row(title)).toHaveTextContent(`Connected as ${account}`);
    expect(screen.queryByRole('heading', { name: /Which .* site/ })).not.toBeInTheDocument();
    expect(within(row('Jira')).getByText('Not connected')).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: `Disconnect ${title}` }));
    expect(await screen.findByText(withdraw)).toBeInTheDocument();
    expect(within(row(title)).getByText('Not connected')).toBeInTheDocument();
  });

  it('connects again, to another account, by going through the service once more', async () => {
    const client = createMockClient({ delayMs: 0, tools: ['slack'], toolsConnected: true });
    const start = vi.spyOn(client, 'startConnection');
    const leave = vi.fn(() => true);
    render(<Connections client={client} leave={leave} />);
    const user = userEvent.setup();

    await user.click(await screen.findByRole('button', { name: 'Connect again to Slack' }));

    await waitFor(() => expect(leave).toHaveBeenCalled());
    expect(start).toHaveBeenCalledWith('slack', '/account', expect.anything());
  });
});

describe('coming back from Slack, Google or Microsoft', () => {
  it('says a permission may have been left out when the approval is refused, and connects nothing', async () => {
    const client = createMockClient({ delayMs: 0, tools: ALL });
    const start = await client.startConnection('google_calendar');
    const search = start.authorize_url.slice(start.authorize_url.indexOf('?')).replace(MOCK_OAUTH_CODE, 'unticked');

    render(<ConnectorCallbackPage client={client} name="google_calendar" search={search} />);

    expect(await screen.findByRole('heading', { name: 'Google Calendar did not accept the approval' })).toBeInTheDocument();
    expect(screen.getByRole('alert')).toHaveTextContent('A permission may have been left out');
    expect((await client.listConnectors()).find((one) => one.name === 'google_calendar')).toMatchObject({ connected: false });
  });

  it('refuses an approval started for another tool', async () => {
    const client = createMockClient({ delayMs: 0, tools: ALL });
    const start = await client.startConnection('slack');
    const state = new URL(start.authorize_url, 'http://x').searchParams.get('state')!;

    await expect(client.finishConnection('teams', MOCK_OAUTH_CODE, state)).rejects.toMatchObject({ code: 'oauth_state_invalid' });
  });

  it('has no sites to list or choose for them, as the contract says', async () => {
    const client = createMockClient({ delayMs: 0, tools: ALL, toolsConnected: true });
    await expect(client.listConnectorSites('slack')).rejects.toMatchObject({ code: 'not_found', status: 404 });
    await expect(client.chooseConnectorSite('teams', 'x')).rejects.toMatchObject({ code: 'not_found', status: 404 });
    await expect(client.connect('slack', { token: 'x' })).rejects.toMatchObject({ code: 'connector_uses_oauth', status: 409 });
  });
});

describe('what the assistant proposes for them', () => {
  it('tells which tool a question asks to change', () => {
    expect(toolAskedFor('Post the sprint goal to Slack')).toBe('slack');
    expect(toolAskedFor('Send this update to our Teams channel')).toBe('teams');
    expect(toolAskedFor('Add the sprint ceremonies to my calendar')).toBe('google_calendar');
    expect(toolAskedFor('Create these items in Jira project DEMO')).toBe('jira');
    expect(toolAskedFor('What is a sprint?')).toBeNull();
  });

  it('proposes nothing for a tool that is not connected', async () => {
    const client = createMockClient({ delayMs: 0, tools: ALL });
    const answer = await client.ask('Post the sprint goal to Slack');
    expect(answer.proposed_action ?? null).toBeNull();
  });

  it('shows a Slack message word for word with its channel, and after Confirm says it was posted', async () => {
    const client = createMockClient({ delayMs: 0, tools: ALL, toolsConnected: true });
    const { user, card } = await ask(client, 'Post the sprint plan to Slack', /Post a message of \d+ characters to Slack channel C0123ABCD/);

    expect(within(card).getByText('Waiting for you · Slack')).toBeInTheDocument();
    expect(within(card).getByText(MOCK_MESSAGE)).toBeInTheDocument();
    expect(within(card).getByText('The message, word for word')).toBeInTheDocument();
    expect(within(card).getByText('Channel').nextElementSibling).toHaveTextContent('C0123ABCD');
    // The text is shown once, as the message, not again as a fact.
    expect(within(card).queryByText('Text')).not.toBeInTheDocument();
    expect(screen.getByText('Listed 8 Slack channels')).toBeInTheDocument();

    await user.click(within(card).getByRole('button', { name: 'Confirm' }));
    expect(await within(card).findByText('Posted a message to Slack channel C0123ABCD')).toBeInTheDocument();
    expect(within(card).getByText(MOCK_MESSAGE)).toBeInTheDocument();
  });

  it('names the Teams channel before its IDs, and links to the message once posted', async () => {
    const client = createMockClient({ delayMs: 0, tools: ALL, toolsConnected: true });
    const { user, card } = await ask(client, 'Send the sprint plan to Teams', /to the Teams channel “General”/);

    const terms = within(card).getAllByRole('term').map((term) => term.textContent);
    expect(terms).toEqual(['Channel', 'Team ID', 'Channel ID']);
    expect(within(card).getByText('Channel').nextElementSibling).toHaveTextContent('General');
    expect(within(card).getByText(MOCK_MESSAGE)).toBeInTheDocument();

    await user.click(within(card).getByRole('button', { name: 'Confirm' }));
    const link = await within(card).findByRole('link', { name: /General/ });
    expect(link).toHaveAttribute('href', 'https://teams.microsoft.com/l/message/mock');
  });

  it('lists calendar events with their day and times, and links each once created', async () => {
    const client = createMockClient({ delayMs: 0, tools: ALL, toolsConnected: true });
    const { user, card } = await ask(client, 'Add the sprint ceremonies to my calendar', 'Create 2 events in Google Calendar, from 2026-12-21 to 2026-12-31');

    const events = within(within(card).getByRole('list', { name: 'What will be sent' })).getAllByRole('listitem');
    expect(events).toHaveLength(2);
    expect(events[0]).toHaveTextContent('Sprint 2 planning');
    expect(events[0]).toHaveTextContent('Mon, 21 Dec 2026, 10:00 to 11:00 (1 hour)');
    expect(events[0]).toHaveTextContent('Agree the sprint goal and what is taken on.');
    expect(events[1]).toHaveTextContent('Thu, 31 Dec 2026, 15:30 to 16:15 (45 minutes)');
    // The raw arguments are not repeated beside the line that reads them.
    expect(events[0]).not.toHaveTextContent('Minutes:');
    expect(within(card).getByText(/calendar’s own time zone. No guests are added and nobody is notified/)).toBeInTheDocument();

    await user.click(within(card).getByRole('button', { name: 'Confirm' }));
    expect(await within(card).findByText('Created 2 events in Google Calendar')).toBeInTheDocument();
    const made = within(within(card).getByRole('list', { name: 'What was changed' })).getAllByRole('link');
    expect(made.map((link) => link.getAttribute('href'))).toEqual([
      'https://www.google.com/calendar/event?eid=mock1',
      'https://www.google.com/calendar/event?eid=mock2',
    ]);
  });

  it('says which event was created when Google stops part way', async () => {
    const client = createMockClient({ delayMs: 0, tools: ALL, toolsConnected: true, actionOutcome: 'partial' });
    const { user, card } = await ask(client, 'Add the sprint ceremonies to my calendar', /Create 2 events/);

    await user.click(within(card).getByRole('button', { name: 'Confirm' }));

    expect(await within(card).findByText(/This was not completed/)).toBeInTheDocument();
    expect(within(card).getByText(/1 item was created before it stopped, so do not ask for it again/)).toBeInTheDocument();
    expect(within(within(card).getByRole('list', { name: 'What was created before it stopped' })).getByRole('link')).toHaveTextContent('2026-12-21 10:00');
  });

  it('says a message was not posted when the service cannot be reached, with nothing listed as made', async () => {
    const client = createMockClient({ delayMs: 0, tools: ALL, toolsConnected: true, actionOutcome: 'failed' });
    const { user, card } = await ask(client, 'Post the sprint plan to Slack', /Slack channel/);

    await user.click(within(card).getByRole('button', { name: 'Confirm' }));

    expect(await within(card).findByText(/This was not completed. The service could not be reached./)).toBeInTheDocument();
    expect(within(card).queryByRole('list', { name: 'What was changed' })).not.toBeInTheDocument();
  });
});

describe('reading the details of an action', () => {
  it('works out when an event ends, and leaves alone what is not in the documented form', () => {
    expect(eventWhen('2026-12-16', '10:00', 60)).toBe('Wed, 16 Dec 2026, 10:00 to 11:00 (1 hour)');
    expect(eventWhen('2026-12-16', '09:15', 135)).toBe('Wed, 16 Dec 2026, 09:15 to 11:30 (2 hours 15 minutes)');
    expect(eventWhen('2026-12-16', '23:30', 60)).toBe('Wed, 16 Dec 2026, 23:30 to 00:30 the next day (1 hour)');
    for (const bad of [['16/12/2026', '10:00', 60], ['2026-12-16', '10am', 60], ['2026-12-16', '10:00', '60'], ['2026-12-16', '25:00', 60], ['2026-12-16', '10:00', 0]] as const) {
      expect(eventWhen(bad[0], bad[1], bad[2])).toBeNull();
    }
  });

  it('shows an event as given when its date or time cannot be read, leaving nothing out', () => {
    const odd: ConnectorAction = {
      ...base,
      connector: 'google_calendar',
      operation: 'create_events',
      summary: 'Create 1 event in Google Calendar',
      details: { events: [{ title: 'Review', date: 'next Tuesday', start: '10:00', minutes: 30, description: '' }] },
    };
    render(<ActionCard action={odd} />);

    const item = within(screen.getByRole('list', { name: 'What will be sent' })).getByRole('listitem');
    expect(item).toHaveTextContent('Date: next Tuesday · Start: 10:00 · Minutes: 30');
  });

  it('keeps a long message whole, line breaks and all, and treats it as text', () => {
    const text = `First line\n<b>not bold</b> @channel\n${'x'.repeat(2990)}`;
    render(<ActionCard action={{ ...base, details: { ...base.details, text } }} />);

    const quote = screen.getByText((_content, element) => element?.tagName === 'BLOCKQUOTE');
    expect(quote.textContent).toBe(text);
    expect(quote.querySelector('b')).toBeNull();
  });

  it('still shows a Jira action exactly as before', () => {
    const jira: ConnectorAction = {
      ...base,
      connector: 'jira',
      operation: 'create_issues',
      summary: 'Create 1 issue in Jira project DEMO',
      details: { project: 'DEMO', items: [{ type: 'Story', summary: 'Sign in', description: 'By email.' }] },
    };
    render(<ActionCard action={jira} />);

    expect(screen.getByText('Project').nextElementSibling).toHaveTextContent('DEMO');
    const item = within(screen.getByRole('list', { name: 'What will be sent' })).getByRole('listitem');
    expect(item).toHaveTextContent('StorySign inBy email.');
    expect(screen.queryByText('The message, word for word')).not.toBeInTheDocument();
  });
});
