import { describe, expect, it, vi } from 'vitest';
import { parseAnswer } from '../parse';
import { AssistantApiError } from '../types';
import { declinedAnswer, partialAnswer, sufficientAnswer } from './fixtures';
import { createMockClient } from './mockClient';

describe('mock adapter', () => {
  // The mock is only useful while it obeys the same contract as the backend.
  it.each([
    ['sufficient', sufficientAnswer],
    ['partial', partialAnswer],
    ['declined', declinedAnswer],
  ])('its %s fixture passes the same validation as a real response', (_name, fixture) => {
    expect(parseAnswer(JSON.parse(JSON.stringify(fixture)))).toEqual(fixture);
  });

  it('answers according to the chosen scenario', async () => {
    const client = createMockClient({ delayMs: 0 });

    expect((await client.ask('A question')).evidence_level).toBe('sufficient');

    client.setScenario('declined');
    const declined = await client.ask('A question');
    expect(declined.insufficient_context).toBe(true);
    expect(declined.sources).toEqual([]);
  });

  it('fails with the error code of an error scenario', async () => {
    const client = createMockClient({ delayMs: 0, scenario: 'model_unavailable' });

    await expect(client.ask('A question')).rejects.toMatchObject({ code: 'model_unavailable' });
    await expect(client.ask('A question')).rejects.toBeInstanceOf(AssistantApiError);
  });

  it('reports the backend as unavailable only in the scenarios that say so', async () => {
    const client = createMockClient({ delayMs: 0 });
    const onAlive = vi.fn();
    expect(await client.health(undefined, onAlive)).toEqual({ status: 'ok' });
    expect(onAlive).toHaveBeenCalledTimes(1);

    client.setScenario('offline');
    expect(await client.health(undefined, onAlive)).toEqual({ status: 'unavailable', problem: 'unreachable' });
    // Nothing answered, so it was never reported as up.
    expect(onAlive).toHaveBeenCalledTimes(1);

    // "busy" says how long to wait, as the backend does.
    client.setScenario('busy');
    await expect(client.ask('A question')).rejects.toMatchObject({ code: 'busy', retryAfterS: 10 });

    client.setScenario('model_cannot_load');
    expect(await client.health()).toEqual({ status: 'unavailable', problem: 'model_cannot_load' });
    // As with the real backend, readiness and asking agree.
    await expect(client.ask('A question')).rejects.toMatchObject({ code: 'model_unavailable' });
  });
});
