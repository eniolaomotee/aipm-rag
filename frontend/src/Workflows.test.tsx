import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { createHttpClient } from './api/httpClient';
import { createMockClient, type MockClient } from './api/mock/mockClient';
import { WORKFLOW_NOTICE } from './api/mock/scrum';
import { AssistantApiError, type ConversationDetail } from './api/types';
import { App } from './App';

async function open(client: MockClient, resume?: ConversationDetail) {
  render(<App client={client} resume={resume} />);
  await act(async () => {});
  return userEvent.setup();
}

const strip = () => screen.getByRole('region', { name: /Step \d+ of \d+/ });
const noStrip = () => expect(screen.queryByRole('region', { name: /Step \d+ of \d+/ })).not.toBeInTheDocument();

async function reply(user: ReturnType<typeof userEvent.setup>, text: string) {
  await user.type(screen.getByLabelText('Your reply'), text);
  await user.click(screen.getByRole('button', { name: 'Reply' }));
}

afterEach(() => vi.restoreAllMocks());

describe('guided activities on the Ask page', () => {
  it('offers the activities the backend lists, and none when it lists none', async () => {
    await open(createMockClient({ delayMs: 0 }));
    const offered = await screen.findByRole('region', { name: 'Guided activities' });
    expect(within(offered).getAllByRole('button').map((button) => button.textContent)).toEqual([
      expect.stringContaining('Sprint planning'),
      expect.stringContaining('Daily stand-up'),
      expect.stringContaining('Sprint review'),
      expect.stringContaining('Sprint retrospective'),
      expect.stringContaining('User story'),
      expect.stringContaining('Schedule and critical path'),
    ]);
    expect(within(offered).getByRole('button', { name: /Sprint planning/ })).toHaveTextContent('4 questions');
  });

  it('shows no activities when the backend has them off', async () => {
    await open(createMockClient({ delayMs: 0, workflows: false }));
    await act(async () => {});
    expect(screen.queryByRole('region', { name: 'Guided activities' })).not.toBeInTheDocument();
  });

  it('starts one in a new conversation and shows the step, the question and the way out', async () => {
    const client = createMockClient({ delayMs: 0 });
    const askSpy = vi.spyOn(client, 'ask');
    const createSpy = vi.spyOn(client, 'createConversation');
    const user = await open(client);

    await user.click(await screen.findByRole('button', { name: /Daily stand-up/ }));

    // The starter is the user's turn, and the conversation was made first.
    expect(await screen.findByRole('heading', { name: 'Help me prepare my stand-up update.' })).toBeInTheDocument();
    expect(createSpy).toHaveBeenCalledTimes(1);
    expect(askSpy).toHaveBeenCalledWith(
      'Help me prepare my stand-up update.',
      expect.objectContaining({ workflow: 'daily_standup', conversationId: expect.any(String) }),
    );

    const state = await waitFor(strip);
    expect(state).toHaveTextContent('Daily stand-up');
    expect(state).toHaveTextContent('Step 1 of 3');
    expect(within(state).getByText('What did you finish since the last stand-up?')).toBeInTheDocument();
    expect(within(state).getByRole('button', { name: 'Leave' })).toBeInTheDocument();
    // While it is in progress no other activity is offered, and the first question carries no notice.
    expect(screen.queryByRole('region', { name: /guided activit/i })).not.toBeInTheDocument();
    expect(screen.queryByText(WORKFLOW_NOTICE)).not.toBeInTheDocument();
  });

  it('takes replies step by step, marks the result as not from the documents, and then is over', async () => {
    const client = createMockClient({ delayMs: 0 });
    const askSpy = vi.spyOn(client, 'ask');
    const user = await open(client);
    await user.click(await screen.findByRole('button', { name: /Daily stand-up/ }));
    await waitFor(strip);

    await reply(user, 'Finished the login page');
    await waitFor(() => expect(strip()).toHaveTextContent('Step 2 of 3'));
    // A reply is sent without naming the workflow.
    expect(askSpy.mock.lastCall?.[1]?.workflow).toBeUndefined();
    expect(screen.getAllByRole('note').at(-1)).toHaveTextContent(WORKFLOW_NOTICE);

    await reply(user, 'The password reset');
    await waitFor(() => expect(strip()).toHaveTextContent('Step 3 of 3'));
    await reply(user, 'Nothing');

    expect(await screen.findByText(/Here is your stand-up update/)).toBeInTheDocument();
    noStrip();
    // No sources are shown for any of it.
    expect(screen.queryByRole('region', { name: 'Sources' })).not.toBeInTheDocument();
    // The field is for questions again, and the activities are offered again.
    expect(screen.getByLabelText('Your follow-up question')).toBeInTheDocument();
    expect(screen.getByRole('region', { name: 'Start a guided activity' })).toBeInTheDocument();
  }, 20_000);

  it('keeps the step when the user asks a question of their own', async () => {
    const user = await open(createMockClient({ delayMs: 0 }));
    await user.click(await screen.findByRole('button', { name: /Sprint retrospective/ }));
    await waitFor(strip);

    await reply(user, 'What is a retrospective for?');

    expect(await screen.findByRole('region', { name: 'Sources' })).toBeInTheDocument();
    expect(strip()).toHaveTextContent('Step 1 of 3');
  });

  it('leaves on request without asking anything', async () => {
    const client = createMockClient({ delayMs: 0 });
    const askSpy = vi.spyOn(client, 'ask');
    const leaveSpy = vi.spyOn(client, 'leaveWorkflow');
    const user = await open(client);
    await user.click(await screen.findByRole('button', { name: /User story/ }));
    await waitFor(strip);

    await user.click(within(strip()).getByRole('button', { name: 'Leave' }));

    noStrip();
    expect(leaveSpy).toHaveBeenCalledTimes(1);
    expect(askSpy).toHaveBeenCalledTimes(1);
    expect(screen.getByLabelText('Your follow-up question')).toBeInTheDocument();
  });

  it('says so and keeps the activity when leaving could not be done', async () => {
    const client = createMockClient({ delayMs: 0 });
    vi.spyOn(client, 'leaveWorkflow').mockRejectedValue(new AssistantApiError('storage_unavailable', 'x', 503));
    const user = await open(client);
    await user.click(await screen.findByRole('button', { name: /User story/ }));
    await waitFor(strip);

    await user.click(within(strip()).getByRole('button', { name: 'Leave' }));

    expect(await screen.findByRole('alert')).toHaveTextContent('The activity could not be left.');
    expect(strip()).toHaveTextContent('Step 1 of 3');
  });

  it('treats a leave that failed but was carried out as done', async () => {
    const client = createMockClient({ delayMs: 0 });
    const leave = client.leaveWorkflow.bind(client);
    // The request times out on the page, yet the server did leave.
    vi.spyOn(client, 'leaveWorkflow').mockImplementation(async (id) => {
      await leave(id);
      throw new AssistantApiError('timeout', 'x');
    });
    const user = await open(client);
    await user.click(await screen.findByRole('button', { name: /User story/ }));
    await waitFor(strip);

    await user.click(within(strip()).getByRole('button', { name: 'Leave' }));
    await act(async () => {});

    noStrip();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('drops a late leave failure once another activity has been started', async () => {
    const client = createMockClient({ delayMs: 0 });
    let failLeave: (error: Error) => void = () => {};
    vi.spyOn(client, 'leaveWorkflow').mockImplementation(
      () => new Promise<void>((_resolve, reject) => (failLeave = reject)),
    );
    const user = await open(client);
    await user.click(await screen.findByRole('button', { name: /User story/ }));
    await waitFor(strip);
    await user.click(within(strip()).getByRole('button', { name: 'Leave' }));

    await user.click(await screen.findByRole('button', { name: /Daily stand-up/ }));
    await waitFor(() => expect(strip()).toHaveTextContent('Daily stand-up'));
    await act(async () => failLeave(new AssistantApiError('timeout', 'x')));

    expect(strip()).toHaveTextContent('Daily stand-up');
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('picks up where a reopened conversation stands', async () => {
    const client = createMockClient({ delayMs: 0 });
    const { id } = await client.createConversation();
    await client.ask('Help me plan a sprint.', { conversationId: id, workflow: 'sprint_planning' });
    await client.ask('Ship the sign-in flow', { conversationId: id });

    await open(client, await client.getConversation(id));

    expect(strip()).toHaveTextContent('Sprint planning');
    expect(strip()).toHaveTextContent('Step 2 of 4');
    expect(screen.getByLabelText('Your reply')).toBeInTheDocument();
  });

  it('explains a workflow that is no longer offered', async () => {
    const client = createMockClient({ delayMs: 0 });
    vi.spyOn(client, 'ask').mockRejectedValue(new AssistantApiError('workflow_not_found', 'x', 404));
    const user = await open(client);
    await user.click(await screen.findByRole('button', { name: /User story/ }));

    const alert = await screen.findByRole('alert');
    expect(within(alert).getByRole('heading', { name: 'That guided activity isn’t available' })).toBeInTheDocument();
    expect(within(alert).queryByRole('button', { name: 'Ask again' })).not.toBeInTheDocument();
  });
});

describe('guided activities over HTTP', () => {
  function respond(status: number, body?: unknown) {
    return Promise.resolve(
      new Response(body === undefined ? null : JSON.stringify(body), {
        status,
        headers: { 'Content-Type': 'application/json' },
      }),
    );
  }

  it('reads the list, treats a backend without the route as offering none, and leaves with DELETE', async () => {
    const fetchMock = vi.fn<typeof fetch>();
    vi.stubGlobal('fetch', fetchMock);
    const client = createHttpClient({ baseUrl: '/api' });
    const workflow = { name: 'user_story', title: 'User story', description: 'd', starter: 's', steps: 3 };

    fetchMock.mockImplementationOnce(() => respond(200, { workflows: [workflow] }));
    expect(await client.listWorkflows()).toEqual([workflow]);
    expect(fetchMock.mock.lastCall?.[0]).toBe('/api/workflows');

    fetchMock.mockImplementationOnce(() => respond(404, { error: { code: 'not_found', message: 'x' } }));
    expect(await client.listWorkflows()).toEqual([]);

    fetchMock.mockImplementationOnce(() => respond(204));
    await client.leaveWorkflow('abc');
    expect(fetchMock.mock.lastCall?.[0]).toBe('/api/conversations/abc/workflow');
    expect(fetchMock.mock.lastCall?.[1]?.method).toBe('DELETE');

    vi.unstubAllGlobals();
  });
});
