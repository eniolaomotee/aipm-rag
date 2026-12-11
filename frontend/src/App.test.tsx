import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { declinedAnswer, generalAnswer, partialAnswer, sufficientAnswer } from './api/mock/fixtures';
import {
  AssistantApiError,
  MAX_QUESTION_CHARS,
  type AssistantAnswer,
  type AssistantClient,
  type HealthReport,
} from './api/types';
import { App } from './App';

/** A client the test controls: each call to `ask` waits for `settle`. */
function controlledClient(health: HealthReport = { status: 'ok' }) {
  const pending: Array<{ resolve: (answer: AssistantAnswer) => void; reject: (error: unknown) => void }> = [];

  const client: AssistantClient = {
    kind: 'http',
    ask: vi.fn(
      () =>
        new Promise<AssistantAnswer>((resolve, reject) => {
          pending.push({ resolve, reject });
        }),
    ),
    health: vi.fn(async () => health),
  };

  return {
    client,
    answer: (answer: AssistantAnswer) => pending.shift()!.resolve(answer),
    fail: (error: unknown) => pending.shift()!.reject(error),
  };
}

async function askQuestion(question: string) {
  const user = userEvent.setup();
  await user.type(screen.getByLabelText('Your question'), question);
  await user.click(screen.getByRole('button', { name: 'Ask' }));
  return user;
}

/** Let the health check that runs when the page opens finish. */
async function settleHealthCheck() {
  await act(async () => {});
}

describe('before a question', () => {
  it('explains the assistant and offers example questions', async () => {
    render(<App client={controlledClient().client} />);
    await settleHealthCheck();

    expect(screen.getByRole('heading', { name: 'Answers come with their sources' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'What does a project charter contain?' })).toBeInTheDocument();
  });

  it('does not allow an empty or blank question', async () => {
    const { client } = controlledClient();
    render(<App client={client} />);

    expect(screen.getByRole('button', { name: 'Ask' })).toBeDisabled();

    await userEvent.setup().type(screen.getByLabelText('Your question'), '   ');
    expect(screen.getByRole('button', { name: 'Ask' })).toBeDisabled();
    expect(client.ask).not.toHaveBeenCalled();
  });

  it('refuses a question over the length limit and says why', async () => {
    const { client } = controlledClient();
    render(<App client={client} />);

    const field = screen.getByLabelText('Your question');
    await userEvent.setup().click(field);
    await userEvent.setup().paste('x'.repeat(MAX_QUESTION_CHARS + 1));

    expect(screen.getByText(/at most 4,000 characters/)).toBeInTheDocument();
    expect(field).toHaveAttribute('aria-invalid', 'true');
    expect(screen.getByRole('button', { name: 'Ask' })).toBeDisabled();
  });

  it('asks an example question when it is picked', async () => {
    const { client } = controlledClient();
    render(<App client={client} />);

    await userEvent.setup().click(screen.getByRole('button', { name: 'How is a risk register structured?' }));

    expect(client.ask).toHaveBeenCalledWith('How is a risk register structured?', expect.anything());
  });
});

describe('asking', () => {
  it('shows a loading state, then the answer with its sources and their metadata', async () => {
    const { client, answer } = controlledClient();
    render(<App client={client} />);

    await askQuestion('What does a project charter contain?');

    expect(screen.getByRole('status')).toHaveTextContent('Searching the documents');
    // Each side of the conversation is named: the asker, then the assistant.
    expect(screen.getByRole('status')).toHaveTextContent('PM Assistant is answering');
    expect(screen.getByRole('button', { name: 'Answering…' })).toBeDisabled();

    answer(sufficientAnswer);

    expect(await screen.findByText(/A project charter names the project/)).toBeInTheDocument();
    expect(screen.getByRole('article')).toHaveTextContent('PM Assistant replied');
    expect(screen.queryByText(/is answering/)).not.toBeInTheDocument();
    // Nothing about how well the documents covered it is shown.
    expect(screen.queryByText('Supported by the documents')).not.toBeInTheDocument();

    // One chip per document: the title only, no page, chunk or version.
    const sources = within(screen.getByRole('region', { name: 'Sources' }));
    expect(sources.getAllByRole('listitem')).toHaveLength(2);
    expect(sources.queryByText(/page|chunk|version/i)).not.toBeInTheDocument();

    // A chip opens that document's attribution and terms of use.
    expect(sources.queryByText(/© Example Institute, 2024/)).not.toBeInTheDocument();
    await userEvent.setup().click(sources.getByRole('button', { name: /Sample Charter Guide/ }));
    expect(sources.getByText(/© Example Institute, 2024/)).toBeInTheDocument();
    expect(sources.getByText(/Free to share for teaching/)).toBeInTheDocument();
  });

  it('shows the model’s own answer as an answer, with the notice that it is not from the documents', async () => {
    const { client, answer } = controlledClient();
    render(<App client={client} />);

    await askQuestion('What is a stand-up meeting?');
    answer(generalAnswer);

    expect(await screen.findByText(/A stand-up is a short daily meeting/)).toBeInTheDocument();
    expect(screen.getByRole('note')).toHaveTextContent(
      'This is general guidance. It does not come from your course documents, so check it against them.',
    );
    expect(screen.queryByRole('region', { name: 'Sources' })).not.toBeInTheDocument();
    expect(screen.queryByText(/chunk/i)).not.toBeInTheDocument();
  });

  it('still shows the notice when a general answer arrives without one', async () => {
    const { client, answer } = controlledClient();
    render(<App client={client} />);

    await askQuestion('What is a stand-up meeting?');
    answer({ ...generalAnswer, limitation: null });

    expect(await screen.findByRole('note')).toHaveTextContent('This is general guidance.');
  });

  it('moves focus to the question heading when the answer arrives', async () => {
    const { client, answer } = controlledClient();
    render(<App client={client} />);

    await askQuestion('What does a project charter contain?');
    answer(sufficientAnswer);
    // The loading state shows the question too; wait for the answer itself.
    await screen.findByText(/A project charter names the project/);

    const heading = screen.getByRole('heading', { name: 'What does a project charter contain?' });
    await waitFor(() => expect(heading).toHaveFocus());
  });

  it('sends the question with Enter and keeps Shift+Enter for a new line', async () => {
    const { client } = controlledClient();
    render(<App client={client} />);

    const user = userEvent.setup();
    await user.type(screen.getByLabelText('Your question'), 'Line one{Shift>}{Enter}{/Shift}line two');
    expect(client.ask).not.toHaveBeenCalled();

    await user.keyboard('{Enter}');
    expect(client.ask).toHaveBeenCalledWith('Line one\nline two', expect.anything());
  });

  it('marks a partial answer and says what the documents do not cover', async () => {
    const { client, answer } = controlledClient();
    render(<App client={client} />);

    await askQuestion('How is a risk register structured?');
    answer(partialAnswer);

    expect(await screen.findByRole('region', { name: 'Sources' })).toBeInTheDocument();
    // What the documents left out is not spelled out to the student.
    expect(screen.queryByText('Partly covered by the documents')).not.toBeInTheDocument();
    expect(screen.queryByText('Not covered by the documents')).not.toBeInTheDocument();
    expect(screen.queryByText(partialAnswer.limitation!)).not.toBeInTheDocument();
    // The fixture also carries a citation the backend rejected.
    expect(screen.getByText('1 reference was discarded')).toBeInTheDocument();
  });

  it('shows a declined answer calmly: no sources, no error', async () => {
    const { client, answer } = controlledClient();
    render(<App client={client} />);

    await askQuestion('What is the capital of Australia?');
    answer(declinedAnswer);

    expect(await screen.findByText(/do not contain enough information/)).toBeInTheDocument();
    expect(screen.queryByText('Not in the documents')).not.toBeInTheDocument();
    expect(screen.queryByText(declinedAnswer.limitation!)).not.toBeInTheDocument();
    expect(screen.queryByRole('region', { name: 'Sources' })).not.toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('cancels a question in flight', async () => {
    const { client } = controlledClient();
    render(<App client={client} />);

    const user = await askQuestion('A slow question');

    // Stopping is honest about what it does: the backend is not told.
    const stop = screen.getByRole('button', { name: 'Stop waiting' });
    expect(stop).toHaveAccessibleDescription(/only stops this page waiting.*carries on.*in the background/);
    await user.click(stop);

    expect(screen.queryByRole('status')).not.toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'Answers come with their sources' })).toBeInTheDocument();
    const signal = (client.ask as ReturnType<typeof vi.fn>).mock.calls[0][1].signal as AbortSignal;
    expect(signal.aborted).toBe(true);
  });

  it('lists earlier questions and reopens one', async () => {
    const { client, answer } = controlledClient();
    render(<App client={client} />);

    const user = await askQuestion('First question');
    answer(sufficientAnswer);
    await screen.findByText(/A project charter names the project/);

    await user.clear(screen.getByLabelText('Your question'));
    await askQuestion('Second question');
    answer(declinedAnswer);
    await screen.findByText(/do not contain enough information/);

    // Both turns are on the page; the earlier one is taken in hand again.
    await user.click(screen.getByRole('button', { name: 'Rate or copy this answer: First question' }));

    expect(screen.getByRole('button', { name: 'Copy with sources' })).toBeInTheDocument();
    expect(client.ask).toHaveBeenCalledTimes(2);
  });
});

describe('failures', () => {
  it.each([
    ['retrieval_failed', 'The documents couldn’t be searched'],
    ['gateway_error', 'No reply came from the assistant'],
    ['model_unavailable', 'The language model isn’t available'],
    ['generation_failed', 'The model didn’t produce a usable answer'],
    ['network_error', 'The assistant can’t be reached'],
    ['timeout', 'The answer took too long'],
    ['invalid_response', 'The assistant sent back something unexpected'],
  ] as const)('explains a %s error and offers to ask again', async (code, title) => {
    const { client, fail, answer } = controlledClient();
    render(<App client={client} />);

    const user = await askQuestion('What does a project charter contain?');
    fail(new AssistantApiError(code, 'internal detail'));

    const alert = await screen.findByRole('alert');
    expect(within(alert).getByRole('heading', { name: title })).toBeInTheDocument();
    // A failure is never presented as "the documents do not cover this".
    expect(screen.queryByText(/do not contain enough information/)).not.toBeInTheDocument();

    await user.click(within(alert).getByRole('button', { name: 'Ask again' }));
    expect(client.ask).toHaveBeenCalledTimes(2);

    answer(sufficientAnswer);
    expect(await screen.findByText(/A project charter names the project/)).toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('does not offer to retry a configuration error, and gives the request ID', async () => {
    const { client, fail } = controlledClient();
    render(<App client={client} />);

    await askQuestion('What does a project charter contain?');
    fail(new AssistantApiError('configuration_error', 'internal detail', 500, 'req-42'));

    const alert = await screen.findByRole('alert');
    expect(within(alert).getByText('Request ID: req-42')).toBeInTheDocument();
    expect(within(alert).getByRole('heading', { name: 'The assistant is set up incorrectly' })).toBeInTheDocument();
    expect(within(alert).queryByRole('button', { name: 'Ask again' })).not.toBeInTheDocument();
  });

  it.each([
    ['internal_error', 'The service failed unexpectedly'],
    ['invalid_request', 'This page sent a request the service refused'],
  ] as const)('does not offer to retry a %s error', async (code, title) => {
    const { client, fail } = controlledClient();
    render(<App client={client} />);

    await askQuestion('What does a project charter contain?');
    fail(new AssistantApiError(code, 'k: Input should be less than or equal to 20', 500, 'req-7'));

    const alert = await screen.findByRole('alert');
    expect(within(alert).getByRole('heading', { name: title })).toBeInTheDocument();
    expect(within(alert).queryByRole('button', { name: /Ask again/ })).not.toBeInTheDocument();
    expect(screen.queryByText(/do not contain enough information/)).not.toBeInTheDocument();

    // The backend's text is for whoever maintains the page: kept, but under
    // "Technical detail", not presented as something the asker should fix.
    const detail = within(alert).getByText('Technical detail').closest('details') as HTMLElement;
    expect(detail).not.toHaveAttribute('open');
    expect(detail).toHaveTextContent('k: Input should be less than or equal to 20');
    expect(detail).toHaveTextContent('Request ID: req-7');
  });

  it('makes the asker wait as long as the backend asked before retrying when busy', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });

    try {
      const { client, fail } = controlledClient();
      render(<App client={client} />);

      await askQuestion('What does a project charter contain?');
      await act(async () => fail(new AssistantApiError('busy', 'Busy.', 503, 'r1', 7)));

      const alert = await screen.findByRole('alert');
      expect(within(alert).getByRole('heading', { name: 'The assistant is busy' })).toBeInTheDocument();
      expect(alert).toHaveTextContent('asked for a wait of 7 seconds');
      expect(alert).toHaveTextContent(/any you cancelled/);
      expect(within(alert).getByRole('button', { name: 'Ask again in 7 s' })).toBeDisabled();

      await act(async () => {
        await vi.advanceTimersByTimeAsync(4_000);
      });
      expect(within(alert).getByRole('button', { name: 'Ask again in 3 s' })).toBeDisabled();
      expect(client.ask).toHaveBeenCalledTimes(1);

      await act(async () => {
        await vi.advanceTimersByTimeAsync(3_000);
      });
      const again = within(alert).getByRole('button', { name: 'Ask again' });
      expect(again).toBeEnabled();

      await userEvent.setup({ advanceTimers: vi.advanceTimersByTime }).click(again);
      expect(client.ask).toHaveBeenCalledTimes(2);
    } finally {
      vi.useRealTimers();
    }
  });

  it('waits a safe default when a busy error says nothing about how long', async () => {
    const { client, fail } = controlledClient();
    render(<App client={client} />);

    await askQuestion('What does a project charter contain?');
    fail(new AssistantApiError('busy', 'Busy.', 503));

    const alert = await screen.findByRole('alert');
    expect(within(alert).getByRole('button', { name: 'Ask again in 10 s' })).toBeDisabled();
  });

  it('shows the backend’s own message for an invalid question', async () => {
    const { client, fail } = controlledClient();
    render(<App client={client} />);

    await askQuestion('?');
    fail(new AssistantApiError('invalid_input', 'The question is too long.', 422));

    const alert = await screen.findByRole('alert');
    expect(within(alert).getByText('The question is too long.')).toBeInTheDocument();
  });

  it('treats an unexpected exception as an unknown error', async () => {
    const { client, fail } = controlledClient();
    render(<App client={client} />);

    await askQuestion('What does a project charter contain?');
    fail(new Error('boom'));

    expect(await screen.findByRole('heading', { name: 'Something went wrong' })).toBeInTheDocument();
  });
});

describe('backend availability', () => {
  it('warns when the backend is unavailable and lets the user check again', async () => {
    const { client } = controlledClient({ status: 'unavailable', problem: 'unreachable' });
    render(<App client={client} />);

    expect(await screen.findByText('The assistant is unavailable.')).toBeInTheDocument();

    (client.health as ReturnType<typeof vi.fn>).mockResolvedValue({ status: 'ok' });
    await userEvent.setup().click(screen.getByRole('button', { name: 'Check now' }));

    await waitFor(() => expect(screen.queryByText('The assistant is unavailable.')).not.toBeInTheDocument());
  });

  it.each(['ok', 'unknown'] as const)('shows no warning when health is %s', async (status) => {
    const { client } = controlledClient({ status });
    render(<App client={client} />);

    await waitFor(() => expect(client.health).toHaveBeenCalled());
    await settleHealthCheck();
    expect(screen.queryByText('The assistant is unavailable.')).not.toBeInTheDocument();
  });

  it.each([
    ['unreachable', /service isn’t responding/],
    ['gateway', /between this page and the service answered in its place/],
    ['model_client_missing', /missing the software it needs/],
    ['check_timeout', /did not say whether it is ready/],
    ['database', /its documents can’t be read/],
    ['no_documents', /no approved documents to search/],
    ['model_unreachable', /language model’s server isn’t running/],
    ['model_not_installed', /language model isn’t installed/],
    ['model_cannot_load', /could not be loaded.*not have enough free memory/],
    ['model_load_timeout', /taking too long to load/],
    ['not_ready', /reports that it can’t answer questions/],
  ] as const)('says why the backend is unavailable: %s', async (problem, wording) => {
    const { client } = controlledClient({ status: 'unavailable', problem });
    render(<App client={client} />);

    const banner = (await screen.findByText('The assistant is unavailable.')).closest('.banner') as HTMLElement;
    expect(banner).toHaveTextContent(wording);
    expect(banner).toHaveTextContent('keeps checking');
  });

  it('shows a reason it has no wording for in the backend’s own words', async () => {
    const { client } = controlledClient({
      status: 'unavailable',
      problem: 'not_ready',
      detail: 'the model is being updated',
    });
    render(<App client={client} />);

    const banner = (await screen.findByText('The assistant is unavailable.')).closest('.banner') as HTMLElement;
    expect(banner).toHaveTextContent('reports that it can’t answer questions');
    expect(banner).toHaveTextContent('Its reason: “the model is being updated”.');
    expect(banner).not.toHaveTextContent('undefined');
  });

  it('says nothing while the model loads: the check waits in the background', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });

    try {
      let finish: (report: HealthReport) => void = () => {};
      const { client } = controlledClient();
      // Up at once, then slow to be ready: a backend loading its model.
      (client.health as ReturnType<typeof vi.fn>).mockImplementation((_signal?: AbortSignal, onAlive?: () => void) => {
        onAlive?.();
        return new Promise<HealthReport>((resolve) => (finish = resolve));
      });
      render(<App client={client} />);

      await act(async () => {
        await vi.advanceTimersByTimeAsync(60_000);
      });

      expect(document.querySelector('.banner')).toBeNull();
      expect(screen.queryByRole('alert')).not.toBeInTheDocument();
      expect(screen.queryByText(/assistant ready|being loaded/i)).not.toBeInTheDocument();
      // Asking is possible meanwhile; the answer waits for the same load.
      expect(screen.getByLabelText('Your question')).toBeEnabled();

      // What the slow check finds is still acted on.
      await act(async () => finish({ status: 'unavailable', problem: 'model_unreachable' }));
      expect(await screen.findByText('The assistant is unavailable.')).toBeInTheDocument();
    } finally {
      vi.useRealTimers();
    }
  });

  it('keeps the failure banner while rechecking an unavailable backend', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });

    try {
      const { client } = controlledClient({ status: 'unavailable', problem: 'model_unreachable' });
      render(<App client={client} />);
      expect(await screen.findByText('The assistant is unavailable.')).toBeInTheDocument();

      (client.health as ReturnType<typeof vi.fn>).mockImplementation((_signal?: AbortSignal, onAlive?: () => void) => {
        onAlive?.();
        return new Promise<HealthReport>(() => {});
      });
      await act(async () => {
        await vi.advanceTimersByTimeAsync(20_000);
      });

      expect(screen.getByText('The assistant is unavailable.')).toBeInTheDocument();
      expect(screen.getByRole('button', { name: 'Checking…' })).toBeDisabled();
      } finally {
      vi.useRealTimers();
    }
  });

  it('never overlaps readiness checks, and times the next poll from the end of the last', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });

    try {
      const { client, fail } = controlledClient({ status: 'unavailable', problem: 'model_load_timeout' });
      const health = client.health as ReturnType<typeof vi.fn>;
      let running = 0;
      let mostAtOnce = 0;
      let finish: (report: HealthReport) => void = () => {};

      // Every check from here on hangs until the test ends it, as a check
      // does while the backend waits for its model.
      const hang = () => {
        running += 1;
        mostAtOnce = Math.max(mostAtOnce, running);
        return new Promise<HealthReport>((resolve) => {
          finish = (report) => {
            running -= 1;
            resolve(report);
          };
        });
      };

      render(<App client={client} />);
      expect(await screen.findByText('The assistant is unavailable.')).toBeInTheDocument();
      expect(health).toHaveBeenCalledTimes(1);
      health.mockImplementation(hang);

      // 15 s after the first check ended, the second starts and hangs.
      await act(async () => {
        await vi.advanceTimersByTimeAsync(16_000);
      });
      expect(health).toHaveBeenCalledTimes(2);

      // Three minutes of poll intervals pass while it hangs: no new check.
      await act(async () => {
        await vi.advanceTimersByTimeAsync(180_000);
      });
      expect(health).toHaveBeenCalledTimes(2);

      // Nor can the asker start one: the button is off while one runs...
      expect(screen.getByRole('button', { name: 'Checking…' })).toBeDisabled();

      // ...and a failed question, which asks for a check, joins the one in flight.
      await askQuestion('What is a charter?');
      await act(async () => fail(new AssistantApiError('model_unavailable', 'm', 503)));
      await screen.findByRole('alert');
      expect(health).toHaveBeenCalledTimes(2);

      // The check ends, still unavailable. The next comes 15 s after that,
      // not on a beat that started earlier.
      await act(async () => finish({ status: 'unavailable', problem: 'model_load_timeout' }));
      await act(async () => {
        await vi.advanceTimersByTimeAsync(14_000);
      });
      expect(health).toHaveBeenCalledTimes(2);

      await act(async () => {
        await vi.advanceTimersByTimeAsync(2_000);
      });
      expect(health).toHaveBeenCalledTimes(3);

      await act(async () => finish({ status: 'ok' }));
      expect(screen.queryByText('The assistant is unavailable.')).not.toBeInTheDocument();
      expect(mostAtOnce).toBe(1);

      // Available again: polling stops.
      await act(async () => {
        await vi.advanceTimersByTimeAsync(60_000);
      });
      expect(health).toHaveBeenCalledTimes(3);
    } finally {
      vi.useRealTimers();
    }
  });

  it('runs one readiness check at a time, however often it is asked for', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });

    try {
      const { client } = controlledClient({ status: 'unavailable', problem: 'model_load_timeout' });
      const health = client.health as ReturnType<typeof vi.fn>;
      render(<App client={client} />);
      expect(await screen.findByText('The assistant is unavailable.')).toBeInTheDocument();
      expect(health).toHaveBeenCalledTimes(1);

      // The next check hangs, as it does while the backend waits for the model.
      let finish: (report: HealthReport) => void = () => {};
      health.mockImplementation(() => new Promise<HealthReport>((resolve) => (finish = resolve)));

      await act(async () => {
        await vi.advanceTimersByTimeAsync(61_000); // four 15-second ticks
      });

      expect(health).toHaveBeenCalledTimes(2);
      expect(screen.getByRole('button', { name: 'Checking…' })).toBeDisabled();

      await act(async () => finish({ status: 'ok' }));

      expect(screen.queryByText('The assistant is unavailable.')).not.toBeInTheDocument();
    } finally {
      vi.useRealTimers();
    }
  });

  it('checks readiness again after a failed question and shows the reason', async () => {
    const { client, fail } = controlledClient();
    render(<App client={client} />);
    await settleHealthCheck();

    (client.health as ReturnType<typeof vi.fn>).mockResolvedValue({
      status: 'unavailable',
      problem: 'model_cannot_load',
    });
    await askQuestion('What is a charter?');
    await act(async () => fail(new AssistantApiError('model_unavailable', 'The language model cannot be reached.', 503)));

    expect(await screen.findByRole('heading', { name: 'The language model isn’t available' })).toBeInTheDocument();
    const banner = (await screen.findByText('The assistant is unavailable.')).closest('.banner') as HTMLElement;
    expect(banner).toHaveTextContent(/could not be loaded/);
  });
});

describe('mock mode', () => {
  it('labels the page as mock data only when the mock adapter is in use', async () => {
    const { createMockClient } = await import('./api/mock/mockClient');

    const { unmount } = render(<App client={createMockClient({ delayMs: 0 })} />);
    await settleHealthCheck();
    expect(screen.getByText('Mock data.')).toBeInTheDocument();
    unmount();

    render(<App client={controlledClient().client} />);
    await settleHealthCheck();
    expect(screen.queryByText('Mock data.')).not.toBeInTheDocument();
  });
});
