import {
  AssistantApiError,
  MAX_QUESTION_CHARS,
  type ApiErrorCode,
  type AssistantAnswer,
  type AssistantClient,
} from '../types';

import { declinedAnswer, partialAnswer, sufficientAnswer } from './fixtures';

/**
 * A stand-in for the backend, for building and demonstrating the interface
 * without one. It is the default adapter (see index.ts), and the interface
 * labels itself clearly while it is in use.
 *
 * Delete this folder once the real backend is the only target; nothing
 * outside `src/api` imports from it except the scenario picker in the notice.
 */

export const MOCK_SCENARIOS = {
  sufficient: 'Full answer',
  partial: 'Partial answer',
  declined: 'Not enough evidence',
  slow: 'Slow model (8 s)',
  busy: 'Error: busy',
  retrieval_failed: 'Error: search failed',
  model_unavailable: 'Error: model unavailable',
  generation_failed: 'Error: unusable model output',
  configuration_error: 'Error: misconfigured',
  offline: 'Backend unreachable',
  model_cannot_load: 'Not ready: model cannot load',
  warming: 'Slow readiness check (model loading, 8 s)',
} as const;

export type MockScenario = keyof typeof MOCK_SCENARIOS;

const ANSWERS: Partial<Record<MockScenario, AssistantAnswer>> = {
  sufficient: sufficientAnswer,
  partial: partialAnswer,
  declined: declinedAnswer,
  slow: sufficientAnswer,
};

const ERRORS: Partial<Record<MockScenario, [ApiErrorCode, string]>> = {
  busy: ['busy', 'The assistant is answering other questions. Try again shortly.'],
  retrieval_failed: [
    'retrieval_failed',
    'The documents could not be searched. This says nothing about their content.',
  ],
  model_unavailable: [
    'model_unavailable',
    'The language model cannot be reached. This says nothing about the documents.',
  ],
  generation_failed: ['generation_failed', 'The model did not produce a valid, citable answer.'],
  configuration_error: ['configuration_error', 'The assistant is not configured correctly.'],
  offline: ['network_error', 'The backend could not be reached.'],
  // As the backend does: not ready, and a question then fails the same way.
  model_cannot_load: [
    'model_unavailable',
    'The language model cannot be reached. This says nothing about the documents.',
  ],
};

export interface MockClient extends AssistantClient {
  readonly kind: 'mock';
  getScenario(): MockScenario;
  setScenario(scenario: MockScenario): void;
}

function wait(ms: number, signal?: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) {
      reject(new DOMException('Aborted', 'AbortError'));
      return;
    }
    const timer = setTimeout(resolve, ms);
    signal?.addEventListener('abort', () => {
      clearTimeout(timer);
      reject(new DOMException('Aborted', 'AbortError'));
    });
  });
}

export function createMockClient(options: { delayMs?: number; scenario?: MockScenario } = {}): MockClient {
  const delayMs = options.delayMs ?? 900;
  let scenario: MockScenario = options.scenario ?? 'sufficient';

  return {
    kind: 'mock',
    getScenario: () => scenario,
    setScenario: (next) => {
      scenario = next;
    },

    async ask(question, askOptions = {}) {
      const chosen = scenario;
      await wait(chosen === 'slow' ? 8000 : delayMs, askOptions.signal);

      // The same input rules as the backend.
      if (!question.trim()) throw new AssistantApiError('invalid_input', 'Question cannot be empty.', 422);
      if (question.length > MAX_QUESTION_CHARS) {
        throw new AssistantApiError('invalid_input', 'The question is too long.', 422);
      }

      const error = ERRORS[chosen];
      if (error) {
        // As the backend does, "busy" says how long to wait.
        throw new AssistantApiError(error[0], error[1], undefined, undefined, error[0] === 'busy' ? 10 : undefined);
      }

      return structuredClone(ANSWERS[chosen] ?? sufficientAnswer);
    },

    async health(signal, onAlive) {
      const chosen = scenario;

      // Nothing answers at all: known at once, as with the real liveness check.
      if (chosen === 'offline') return { status: 'unavailable', problem: 'unreachable' };
      onAlive?.();

      // The real readiness check waits while the backend loads the model.
      if (chosen === 'warming') await wait(8000, signal);

      if (chosen === 'model_cannot_load') return { status: 'unavailable', problem: 'model_cannot_load' };
      return { status: 'ok' };
    },
  };
}
