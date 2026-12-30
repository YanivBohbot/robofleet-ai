import { describe, expect, it } from 'vitest';

import { ContractError } from '../api/types';
import { MAX_EVENT_CHARS, SseParser, type SseEvent } from './sse';
import { WORKING, parseToolEvent, toolLabel } from './toolProgress';

function feed(chunks: (string | Uint8Array)[]): SseEvent[] {
  const parser = new SseParser();
  return chunks.flatMap((chunk) => parser.push(chunk));
}

describe('SSE parser', () => {
  it('reads an event split across chunks at any point', () => {
    const text = 'event: tool\ndata: {"id":"tool-1","name":"x","status":"started"}\n\n';
    const whole = feed([text]);
    for (let cut = 1; cut < text.length; cut += 1) {
      expect(feed([text.slice(0, cut), text.slice(cut)])).toEqual(whole);
    }
    expect(whole).toEqual([
      { event: 'tool', data: '{"id":"tool-1","name":"x","status":"started"}' },
    ]);
  });

  it('keeps a UTF-8 character whole when its bytes are split across chunks', () => {
    const bytes = new TextEncoder().encode('event: final\ndata: {"answer":"70 °C"}\n\n');
    const degree = bytes.indexOf(0xc2);
    expect(feed([bytes.slice(0, degree + 1), bytes.slice(degree + 1)])).toEqual([
      { event: 'final', data: '{"answer":"70 °C"}' },
    ]);
  });

  it('accepts CRLF line ends, even with the CR and LF in two chunks', () => {
    expect(feed(['event: final\r', '\ndata: {}\r\n\r', '\n'])).toEqual([
      { event: 'final', data: '{}' },
    ]);
  });

  it('joins multi-line data with a newline and drops one space after the colon', () => {
    expect(feed(['data: first\ndata:second\ndata:  third\n\n'])).toEqual([
      { event: 'message', data: 'first\nsecond\n third' },
    ]);
  });

  it('ignores comments such as the keep-alive ping, and events without data', () => {
    expect(feed([': ping\n\n', 'event: tool\n\n', ': ping\n\nevent: final\ndata: {}\n\n'])).toEqual(
      [{ event: 'final', data: '{}' }],
    );
  });

  it('passes an unknown event name through (the stream reader ignores it)', () => {
    expect(feed(['event: thinking\ndata: x\n\n'])).toEqual([{ event: 'thinking', data: 'x' }]);
  });

  it('refuses a line that never ends past the size limit', () => {
    const parser = new SseParser();
    expect(parser.push(`data: ${'x'.repeat(MAX_EVENT_CHARS - 10)}`)).toEqual([]);
    expect(() => parser.push('x'.repeat(20))).toThrow(ContractError);
  });

  it('refuses an event whose data lines add up past the size limit', () => {
    const parser = new SseParser();
    const line = `data: ${'x'.repeat(1000)}\n`;
    expect(() => parser.push(line.repeat(Math.ceil(MAX_EVENT_CHARS / 1000) + 1))).toThrow(
      ContractError,
    );
  });

  it('accepts many events in one chunk when each is under the limit', () => {
    const event = `data: ${'x'.repeat(1000)}\n\n`;
    expect(feed([event.repeat(100)])).toHaveLength(100);
  });

  it('drops an event that never got its blank line', () => {
    const parser = new SseParser();
    expect(parser.push('event: final\ndata: {}\n')).toEqual([]);
    parser.end();
    expect(parser.push('\n')).toEqual([]);
  });
});

describe('tool progress labels', () => {
  it.each([
    ['get_fleet_live_state', 'Checking the fleet…'],
    ['get_maintenance_history', 'Reading maintenance history…'],
    ['get_maintenance_watchlist', 'Checking the maintenance watchlist…'],
    ['mongo_find', 'Searching maintenance notes…'],
    ['propose_maintenance', 'Preparing a maintenance proposal…'],
    ['made_up_tool', WORKING],
    ['__proto__', WORKING],
    ['constructor', WORKING],
  ])('%s -> %s', (name, label) => {
    expect(toolLabel(name)).toBe(label);
  });

  it('accepts only well-formed tool events', () => {
    expect(parseToolEvent('{"id":"tool-1","name":"a","status":"failed"}')).toEqual({
      id: 'tool-1',
      name: 'a',
      status: 'failed',
    });
    expect(parseToolEvent('{"id":"tool-1","name":"a","status":"done"}')).toBeNull();
    expect(parseToolEvent('{"id":1,"name":"a","status":"started"}')).toBeNull();
    expect(parseToolEvent('not json')).toBeNull();
    expect(parseToolEvent('null')).toBeNull();
  });
});
