/**
 * Reading server-sent events from a `fetch` response body.
 *
 * `POST /ask/events` is a POST with a body and an Authorization header, so
 * the browser's `EventSource` cannot be used; the body is read as a stream
 * and split into events here.
 */

export interface ServerEvent {
  /** The `event:` field. "message" when the event names none, as browsers do. */
  event: string;
  /** The `data:` lines, joined with newlines. */
  data: string;
}

/** One block of lines, up to a blank line, as an event. Null for a comment-only block. */
function toEvent(lines: string[]): ServerEvent | null {
  let event = 'message';
  const data: string[] = [];

  for (const line of lines) {
    // A line that starts with a colon is a comment (the keep-alive).
    if (line.startsWith(':')) continue;

    const colon = line.indexOf(':');
    const field = colon === -1 ? line : line.slice(0, colon);
    let value = colon === -1 ? '' : line.slice(colon + 1);
    if (value.startsWith(' ')) value = value.slice(1);

    if (field === 'event') event = value;
    else if (field === 'data') data.push(value);
    // `id` and `retry` are not used by this API; unknown fields are ignored.
  }

  return data.length === 0 ? null : { event, data: data.join('\n') };
}

/**
 * The events of a stream, in order. Ends when the stream does. An event cut
 * off by the end of the stream (no blank line after it) is not yielded:
 * half an event is not an event.
 */
export async function* readEvents(body: ReadableStream<Uint8Array>): AsyncGenerator<ServerEvent> {
  const reader = body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';
  let lines: string[] = [];

  /** Take the complete lines out of the buffer. At the end of the stream a last CR ends a line too. */
  function* takeEvents(atEnd: boolean): Generator<ServerEvent> {
    // Lines end with LF, CRLF or CR. Before the end, a trailing CR may be
    // half of a CRLF whose LF has not arrived, so it is left in the buffer.
    const ending = atEnd ? /\r\n|\n|\r/ : /\r\n|\n|\r(?!$)/;

    for (;;) {
      const match = ending.exec(buffer);
      if (!match) return;

      const line = buffer.slice(0, match.index);
      buffer = buffer.slice(match.index + match[0].length);

      if (line !== '') {
        lines.push(line);
        continue;
      }

      const event = toEvent(lines);
      lines = [];
      if (event) yield event;
    }
  }

  try {
    for (;;) {
      const { done, value } = await reader.read();

      if (done) {
        buffer += decoder.decode();
        yield* takeEvents(true);
        return;
      }

      buffer += decoder.decode(value, { stream: true });
      yield* takeEvents(false);
    }
  } finally {
    // Stops the download when the caller stops listening.
    await reader.cancel().catch(() => undefined);
  }
}
