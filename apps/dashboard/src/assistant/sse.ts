/**
 * A Server-Sent Events parser for a `fetch` response body (the assistant's stream route,
 * POST /assistant/v1/chat/stream). `EventSource` cannot be used there: it only does GET and cannot
 * send the Authorization header, and the token must never go in a URL.
 *
 * It follows the WHATWG "event stream interpretation" rules this page needs: lines end with `\n`
 * or `\r\n` (a chunk may end between the two), a line starting with `:` is a comment (`: ping`),
 * `data:` lines are joined with `\n`, one space after the colon is dropped, and a blank line
 * dispatches the event. `id` and `retry` are ignored (no reconnection: a POST is never replayed).
 * Text is decoded as UTF-8 in streaming mode, so a character split across chunks stays whole.
 *
 * The stream is untrusted input: an unfinished line and an event's data are each capped at
 * MAX_EVENT_CHARS (the largest real event, `final`, is a few KiB), so a stream that never ends a
 * line or an event cannot grow memory without bound. Past the cap it throws a ContractError.
 */
import { ContractError } from '../api/types';

/** 64 Ki characters: far above any real event, far below a memory problem. */
export const MAX_EVENT_CHARS = 64 * 1024;

export interface SseEvent {
  /** The `event:` field, `message` when the server sent none. */
  event: string;
  data: string;
}

export class SseParser {
  private readonly decoder = new TextDecoder('utf-8');
  private buffer = '';
  private eventName = '';
  private dataLines: string[] = [];
  private dataChars = 0;

  /** Feeds raw bytes (or text, in tests); returns the events completed by this chunk. */
  push(chunk: Uint8Array | string): SseEvent[] {
    this.buffer += typeof chunk === 'string' ? chunk : this.decoder.decode(chunk, { stream: true });
    const events: SseEvent[] = [];
    for (let end = this.buffer.indexOf('\n'); end !== -1; end = this.buffer.indexOf('\n')) {
      const line = this.buffer.slice(0, end).replace(/\r$/, '');
      this.buffer = this.buffer.slice(end + 1);
      const event = this.readLine(line);
      if (event !== null) {
        events.push(event);
      }
    }
    if (this.buffer.length > MAX_EVENT_CHARS) {
      throw new ContractError('event stream line over the size limit');
    }
    return events;
  }

  /** The stream ended: an event without its blank line is incomplete and dropped (per spec). */
  end(): void {
    this.decoder.decode();
    this.buffer = '';
    this.eventName = '';
    this.dataLines = [];
    this.dataChars = 0;
  }

  private readLine(line: string): SseEvent | null {
    if (line === '') {
      return this.dispatch();
    }
    if (line.startsWith(':')) {
      return null;
    }
    const colon = line.indexOf(':');
    const field = colon === -1 ? line : line.slice(0, colon);
    let value = colon === -1 ? '' : line.slice(colon + 1);
    if (value.startsWith(' ')) {
      value = value.slice(1);
    }
    if (field === 'event') {
      this.eventName = value;
    } else if (field === 'data') {
      this.dataChars += value.length + 1;
      if (this.dataChars > MAX_EVENT_CHARS) {
        throw new ContractError('event stream data over the size limit');
      }
      this.dataLines.push(value);
    }
    return null;
  }

  private dispatch(): SseEvent | null {
    const event =
      this.dataLines.length === 0
        ? null
        : {
            event: this.eventName === '' ? 'message' : this.eventName,
            data: this.dataLines.join('\n'),
          };
    this.eventName = '';
    this.dataLines = [];
    this.dataChars = 0;
    return event;
  }
}
