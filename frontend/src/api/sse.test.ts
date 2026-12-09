import { describe, expect, it } from 'vitest';
import { readEvents, type ServerEvent } from './sse';

/** A stream that delivers `chunks` one at a time, as a network would. */
function streamOf(...chunks: string[]): ReadableStream<Uint8Array> {
  const encoder = new TextEncoder();
  return new ReadableStream({
    start(controller) {
      for (const chunk of chunks) controller.enqueue(encoder.encode(chunk));
      controller.close();
    },
  });
}

async function collect(stream: ReadableStream<Uint8Array>): Promise<ServerEvent[]> {
  const events: ServerEvent[] = [];
  for await (const event of readEvents(stream)) events.push(event);
  return events;
}

describe('readEvents', () => {
  it('reads events in order', async () => {
    const events = await collect(
      streamOf('event: queued\ndata: {"position": 1}\n\nevent: stage\ndata: {"stage": "searching"}\n\n'),
    );

    expect(events).toEqual([
      { event: 'queued', data: '{"position": 1}' },
      { event: 'stage', data: '{"stage": "searching"}' },
    ]);
  });

  it('joins an event that arrives in pieces, wherever the pieces break', async () => {
    const whole = 'event: answer\ndata: {"answer": "é"}\n\n';
    const bytes = new TextEncoder().encode(whole);

    // Byte by byte: this also splits the two bytes of "é".
    const stream = new ReadableStream<Uint8Array>({
      start(controller) {
        for (const byte of bytes) controller.enqueue(new Uint8Array([byte]));
        controller.close();
      },
    });

    expect(await collect(stream)).toEqual([{ event: 'answer', data: '{"answer": "é"}' }]);
  });

  it('ignores keep-alive comments', async () => {
    const events = await collect(streamOf(': keep-alive\n\n', 'event: stage\n: another\ndata: {}\n\n', ': keep-alive\n\n'));

    expect(events).toEqual([{ event: 'stage', data: '{}' }]);
  });

  it('accepts CRLF and CR line endings, also when a CRLF is split between chunks', async () => {
    expect(await collect(streamOf('event: a\r\ndata: 1\r', '\n\r\n', 'event: b\rdata: 2\r\r'))).toEqual([
      { event: 'a', data: '1' },
      { event: 'b', data: '2' },
    ]);
  });

  it('does not yield an event the stream cut off', async () => {
    // No blank line after the second event: it never finished.
    const events = await collect(streamOf('event: stage\ndata: {}\n\nevent: answer\ndata: {"answer": "half'));

    expect(events).toEqual([{ event: 'stage', data: '{}' }]);
  });

  it('names an event "message" when it has no event field, and joins several data lines', async () => {
    expect(await collect(streamOf('data: one\ndata:two\n\n'))).toEqual([{ event: 'message', data: 'one\ntwo' }]);
  });
});
