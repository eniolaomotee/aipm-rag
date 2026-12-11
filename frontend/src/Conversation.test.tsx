import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { sufficientAnswer } from './api/mock/fixtures';
import { createMockClient, type MockClient } from './api/mock/mockClient';
import { AssistantApiError, type Progress } from './api/types';
import { App } from './App';
import { answerAsText, THANKS_MS } from './components/AnswerActions';
import { ProgressSteps } from './components/ProgressSteps';

/**
 * The page with a client that offers conversations, feedback and progress:
 * the mock adapter, which obeys the planned contract.
 */

async function open(client: MockClient) {
  render(<App client={client} />);
  await act(async () => {});
  return userEvent.setup();
}

async function ask(user: ReturnType<typeof userEvent.setup>, question: string, label = 'Your question') {
  await user.type(screen.getByLabelText(label), question);
  await user.click(screen.getByRole('button', { name: 'Ask' }));
}

/** The question has been answered: its heading is up and nothing is loading any more. */
async function answerTo(question: string | RegExp) {
  await waitFor(() => {
    expect(screen.queryByRole('button', { name: 'Stop waiting' })).not.toBeInTheDocument();
    expect(screen.getByRole('heading', { name: question })).toBeInTheDocument();
  });
}

afterEach(() => vi.restoreAllMocks());

describe('follow-up questions', () => {
  it('asks the first question in a new conversation and the next as a follow-up in it', async () => {
    const client = createMockClient({ delayMs: 0 });
    const askSpy = vi.spyOn(client, 'ask');
    const user = await open(client);

    await ask(user, 'What does a project charter contain?');
    await answerTo('What does a project charter contain?');

    // The field is ready for the next question and says what it will be.
    const field = screen.getByLabelText('Your follow-up question');
    expect(field).toHaveValue('');

    await ask(user, 'Explain that more simply', 'Your follow-up question');
    await answerTo('Explain that more simply');

    const [first, second] = askSpy.mock.calls.map(([, options]) => options?.conversationId);
    expect(first).toBeTruthy();
    expect(second).toBe(first);
    expect((await client.getConversation(first!)).message_count).toBe(4);
  });

  it('says what the documents were searched for when a follow-up was rewritten', async () => {
    const client = createMockClient({ delayMs: 0 });
    const user = await open(client);

    await ask(user, 'What does a project charter contain?');
    await answerTo('What does a project charter contain?');
    expect(screen.queryByText(/The documents were searched for/)).not.toBeInTheDocument();

    await ask(user, 'Explain that more simply', 'Your follow-up question');
    await answerTo('Explain that more simply');

    expect(screen.getByText(/The documents were searched for/)).toHaveTextContent('What does a project charter contain?');
  });

  it('lists the turns of the conversation and starts a new one on request', async () => {
    const client = createMockClient({ delayMs: 0 });
    const createSpy = vi.spyOn(client, 'createConversation');
    const user = await open(client);

    await ask(user, 'First question');
    await answerTo('First question');
    await ask(user, 'Second question', 'Your follow-up question');
    await answerTo('Second question');

    const thread = screen.getByRole('log', { name: 'Conversation' });
    expect(within(thread).getAllByRole('heading', { level: 2 }).map((heading) => heading.textContent)).toEqual([
      'First question',
      'Second question',
    ]);

    await user.click(within(screen.getByRole('group', { name: 'This conversation' })).getByRole('button', { name: 'Start a new conversation' }));

    expect(screen.queryByRole('log', { name: 'Conversation' })).not.toBeInTheDocument();
    expect(screen.getByLabelText('Your question')).toHaveValue('');

    await ask(user, 'Third question');
    await answerTo('Third question');
    expect(createSpy).toHaveBeenCalledTimes(2);
  });

  it('does not put a reopened turn back into the question field', async () => {
    const client = createMockClient({ delayMs: 0 });
    const user = await open(client);

    await ask(user, 'First question');
    await answerTo('First question');
    await ask(user, 'Second question', 'Your follow-up question');
    await answerTo('Second question');

    await user.click(screen.getByRole('button', { name: 'Rate, copy or inspect this answer: First question' }));

    expect(screen.getByRole('heading', { name: 'First question' })).toBeInTheDocument();
    expect(screen.getByLabelText('Your follow-up question')).toHaveValue('');
  });

  it('answers each question on its own when the backend has no conversations yet', async () => {
    const client = createMockClient({ delayMs: 0 });
    // What today's backend says about a route it has not built.
    vi.spyOn(client, 'createConversation').mockRejectedValue(new AssistantApiError('unknown', '', 404));
    const askSpy = vi.spyOn(client, 'ask');
    const user = await open(client);

    await ask(user, 'A question');
    await answerTo('A question');

    expect(askSpy.mock.calls[0][1]?.conversationId).toBeUndefined();
    expect(screen.getByText(/Each question is answered on its own/)).toBeInTheDocument();
    // Nothing was stored, so there is nothing to rate.
    expect(screen.queryByRole('group', { name: 'Rate this answer' })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Copy with sources' })).toBeInTheDocument();
  });

  it('shows a failure to start the conversation as that failure, not as an answer', async () => {
    const client = createMockClient({ delayMs: 0, scenario: 'storage_unavailable' });
    const user = await open(client);

    await ask(user, 'A question');

    expect(await screen.findByRole('heading', { name: 'Your conversations can’t be saved right now' })).toBeInTheDocument();
  });
});

describe('progress', () => {
  function renderSteps(progress: Progress) {
    render(<ProgressSteps progress={progress} />);
    return screen.getAllByRole('listitem').map((item) => item.textContent);
  }

  it('marks the stages before the current one as done and those after as not started', () => {
    expect(renderSteps({ kind: 'stage', stage: 'writing', attempt: 1 })).toEqual([
      'Searching the documents (done)',
      'Reading the passages found (done)',
      'Writing the answer (in progress)',
      'Checking the sources (not started)',
    ]);
    expect(screen.getByText(/Writing the answer/).closest('li')).toHaveAttribute('aria-current', 'step');
  });

  it('says how many questions are ahead while waiting, and that no stage has started', () => {
    const steps = renderSteps({ kind: 'queued', position: 3 });

    expect(screen.getByText('Waiting for a free slot. 2 questions are ahead of yours.')).toBeInTheDocument();
    expect(steps.every((step) => step?.endsWith('(not started)'))).toBe(true);
  });

  it('says "next in line" at the front of the queue', () => {
    renderSteps({ kind: 'queued', position: 1 });

    expect(screen.getByText('You are next in line.')).toBeInTheDocument();
  });

  it('says so when the model is being asked again', () => {
    renderSteps({ kind: 'stage', stage: 'reading', attempt: 2 });

    expect(screen.getByText(/first attempt could not be used.*This is attempt 2\./)).toBeInTheDocument();
  });

  it('shows the stage the backend reports while a question is being answered', async () => {
    const client = createMockClient({ delayMs: 0 });
    let release!: () => void;
    vi.spyOn(client, 'ask').mockImplementation(async (_question, options) => {
      options?.onProgress?.({ kind: 'queued', position: 2 });
      await new Promise<void>((resolve) => (release = resolve));
      options?.onProgress?.({ kind: 'stage', stage: 'checking_citations', attempt: 1 });
      await new Promise<void>((resolve) => (release = resolve));
      return structuredClone(sufficientAnswer);
    });
    const user = await open(client);

    await ask(user, 'A question');

    expect(await screen.findByText('Waiting for a free slot. 1 question is ahead of yours.')).toBeInTheDocument();
    expect(screen.getByText(/gives up your place in line/)).toBeInTheDocument();

    await act(async () => release());
    expect(screen.getByText(/Checking the sources/).closest('li')).toHaveAttribute('aria-current', 'step');
    expect(screen.queryByText(/Waiting for a free slot/)).not.toBeInTheDocument();

    await act(async () => release());
    await answerTo('A question');
    expect(screen.queryByText(/Checking the sources/)).not.toBeInTheDocument();
  });

  it('makes the asker wait out the per-person limit, in minutes', async () => {
    const client = createMockClient({ delayMs: 0, scenario: 'rate_limited' });
    const user = await open(client);

    await ask(user, 'A question');

    expect(await screen.findByRole('heading', { name: 'You have asked as many questions as allowed for now' })).toBeInTheDocument();
    expect(screen.getByText('The service asked for a wait of about 20 minutes before the next try.')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Ask again in 20 min' })).toBeDisabled();
  });
});

describe('rating an answer', () => {
  async function answered(client: MockClient) {
    const user = await open(client);
    await ask(user, 'What does a project charter contain?');
    await answerTo('What does a project charter contain?');
    return user;
  }

  it('saves "helpful", thanks briefly, and then takes the rating off the page', async () => {
    const client = createMockClient({ delayMs: 0 });
    const setSpy = vi.spyOn(client, 'setFeedback');
    const user = await answered(client);

    await user.click(screen.getByRole('button', { name: 'Helpful' }));

    expect(await screen.findByText('Thanks for your feedback.')).toBeInTheDocument();
    expect(screen.queryByText('Was this answer helpful?')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Helpful' })).not.toBeInTheDocument();
    expect(setSpy).toHaveBeenCalledWith(expect.stringContaining('mock-message'), 'up', undefined);

    await waitFor(() => expect(screen.queryByText('Thanks for your feedback.')).not.toBeInTheDocument(), {
      timeout: THANKS_MS + 1500,
    });
    expect(screen.getByRole('button', { name: 'Copy with sources' })).toBeInTheDocument();
  });

  it('asks why after "not helpful" and saves the reason with the rating', async () => {
    const client = createMockClient({ delayMs: 0 });
    const setSpy = vi.spyOn(client, 'setFeedback');
    const user = await answered(client);

    await user.click(screen.getByRole('button', { name: 'Not helpful' }));
    await user.type(await screen.findByLabelText('What was wrong with it? (optional)'), 'It left out the stakeholders.');
    await user.click(screen.getByRole('button', { name: 'Save reason' }));

    expect(await screen.findByText('Thanks for your feedback.')).toBeInTheDocument();
    expect(screen.queryByText('Was this answer helpful?')).not.toBeInTheDocument();
    expect(setSpy).toHaveBeenLastCalledWith(expect.any(String), 'down', 'It left out the stakeholders.');
  });

  it('removes "not helpful" when it is pressed again', async () => {
    const client = createMockClient({ delayMs: 0 });
    const clearSpy = vi.spyOn(client, 'clearFeedback');
    const user = await answered(client);

    await user.click(screen.getByRole('button', { name: 'Not helpful' }));
    await waitFor(() => expect(screen.getByRole('button', { name: 'Not helpful' })).toHaveAttribute('aria-pressed', 'true'));
    await user.click(screen.getByRole('button', { name: 'Not helpful' }));

    await waitFor(() => expect(screen.getByRole('button', { name: 'Not helpful' })).toHaveAttribute('aria-pressed', 'false'));
    expect(clearSpy).toHaveBeenCalledTimes(1);
  });

  it('says so when a rating could not be saved, and leaves nothing chosen', async () => {
    const client = createMockClient({ delayMs: 0 });
    const user = await answered(client);
    client.setScenario('storage_unavailable');

    await user.click(screen.getByRole('button', { name: 'Helpful' }));

    expect(await screen.findByRole('alert')).toHaveTextContent('Your rating was not saved.');
    expect(screen.getByRole('button', { name: 'Helpful' })).toHaveAttribute('aria-pressed', 'false');
  });

  it('keeps a rating with its turn when another turn is opened and it is reopened', async () => {
    const client = createMockClient({ delayMs: 0 });
    const user = await answered(client);

    await user.click(screen.getByRole('button', { name: 'Not helpful' }));
    await waitFor(() => expect(screen.getByRole('button', { name: 'Not helpful' })).toHaveAttribute('aria-pressed', 'true'));

    await ask(user, 'Explain that more simply', 'Your follow-up question');
    await answerTo('Explain that more simply');
    expect(screen.getByRole('button', { name: 'Not helpful' })).toHaveAttribute('aria-pressed', 'false');

    await user.click(screen.getByRole('button', { name: 'Rate, copy or inspect this answer: What does a project charter contain?' }));
    expect(screen.getByRole('button', { name: 'Not helpful' })).toHaveAttribute('aria-pressed', 'true');
  });
});

describe('sources and copying', () => {
  it('opens the source of a cited passage from the list of retrieved ones', async () => {
    const client = createMockClient({ delayMs: 0 });
    const user = await open(client);
    await ask(user, 'What does a project charter contain?');
    await answerTo('What does a project charter contain?');

    await user.click(screen.getByText('How this answer was found'));
    await user.click(screen.getByRole('button', { name: /^9002/ }));

    const source = screen.getByRole('heading', { name: 'Sample Charter Template (mock data)' }).closest('li')!;
    expect(source).toHaveClass('source--shown');
    expect(source).toHaveFocus();
    // A retrieved passage that was not cited has no source to open.
    expect(screen.queryByRole('button', { name: /^9003/ })).not.toBeInTheDocument();
  });

  it('copies the answer with its sources, their attribution and their terms', async () => {
    const text = answerAsText('What does a project charter contain?', sufficientAnswer);

    expect(text).toContain('What does a project charter contain?');
    expect(text).toContain(sufficientAnswer.answer);
    expect(text).toContain('1. Sample Charter Guide (mock data), page/sheet 4');
    expect(text).toContain('© Example Institute, 2024 (invented for the mock)');
    expect(text).toContain('Terms of use: Free to share for teaching with attribution (invented for the mock).');
    // No page is recorded for the second source, so none is claimed.
    expect(text).toMatch(/2\. Sample Charter Template \(mock data\)$/);
  });

  it('says when the browser does not allow copying', async () => {
    const client = createMockClient({ delayMs: 0 });
    const user = await open(client);
    await ask(user, 'A question');
    await answerTo('A question');
    vi.spyOn(navigator.clipboard, 'writeText').mockRejectedValue(new Error('denied'));

    await user.click(screen.getByRole('button', { name: 'Copy with sources' }));

    expect(await screen.findByText(/did not allow copying/)).toBeInTheDocument();
  });
});

describe('the "/" shortcut', () => {
  it('goes to the question field from anywhere on the page, without typing the slash', async () => {
    const user = userEvent.setup();
    render(<App client={createMockClient({ delayMs: 0 })} />);
    const field = screen.getByLabelText('Your question');
    expect(field).not.toHaveFocus();

    await user.keyboard('/');

    expect(field).toHaveFocus();
    expect(field).toHaveValue('');
  });

  it('is an ordinary character while something is being typed', async () => {
    const user = userEvent.setup();
    render(<App client={createMockClient({ delayMs: 0 })} />);
    const field = screen.getByLabelText('Your question');

    await user.type(field, 'Scope and/or schedule');

    expect(field).toHaveValue('Scope and/or schedule');
  });
});

describe('the thread', () => {
  it('shows every turn in the order asked, each with its answer and sources, and tools on the latest only', async () => {
    const client = createMockClient({ delayMs: 0 });
    const user = await open(client);
    await ask(user, 'First question');
    await answerTo('First question');
    await ask(user, 'Second question', 'Your follow-up question');
    await answerTo('Second question');

    const turns = within(screen.getByRole('log', { name: 'Conversation' })).getAllByRole('article');
    expect(turns).toHaveLength(2);
    for (const turn of turns) {
      expect(within(turn).getByText('Supported by the documents')).toBeInTheDocument();
      expect(within(turn).getByRole('complementary')).toHaveTextContent(/\d+ sources?/i);
    }

    expect(within(turns[0]).queryByRole('button', { name: 'Copy with sources' })).not.toBeInTheDocument();
    expect(within(turns[1]).getByRole('button', { name: 'Copy with sources' })).toBeInTheDocument();
    expect(screen.getAllByRole('button', { name: 'Helpful' })).toHaveLength(1);
  });

  it('keeps the earlier turns on the page while the next question is being answered', async () => {
    const client = createMockClient({ delayMs: 0 });
    const user = await open(client);
    await ask(user, 'First question');
    await answerTo('First question');
    let release!: () => void;
    const original = client.ask.bind(client);
    vi.spyOn(client, 'ask').mockImplementation(async (...args) => {
      await new Promise<void>((resolve) => (release = resolve));
      return original(...args);
    });

    await ask(user, 'Second question', 'Your follow-up question');

    expect(await screen.findByRole('button', { name: 'Stop waiting' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'First question' })).toBeInTheDocument();

    release();
    await answerTo('Second question');
    expect(screen.getByRole('heading', { name: 'First question' })).toBeInTheDocument();
  });

  it('moves the tools to an earlier turn when it is taken in hand', async () => {
    const client = createMockClient({ delayMs: 0 });
    const user = await open(client);
    await ask(user, 'First question');
    await answerTo('First question');
    await ask(user, 'Second question', 'Your follow-up question');
    await answerTo('Second question');

    await user.click(screen.getByRole('button', { name: 'Rate, copy or inspect this answer: First question' }));

    const [first, second] = within(screen.getByRole('log', { name: 'Conversation' })).getAllByRole('article');
    expect(within(first).getByRole('button', { name: 'Copy with sources' })).toBeInTheDocument();
    expect(within(second).queryByRole('button', { name: 'Copy with sources' })).not.toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'First question' })).toHaveFocus();
  });
});
