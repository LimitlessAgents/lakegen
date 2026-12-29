import type { ErrorBody, TurnRequest } from './types';
import { ApiError, handleUnauthorized } from './client';

export type StreamEvent =
  | { type: 'text_delta'; data: { text: string } }
  | { type: 'session_named'; data: { id: string; name: string } }
  | {
      type: 'turn_done';
      data: {
        final_message: string;
        stop_reason: string;
        model: string;
        provider: string;
        context_window: number;
      };
    }
  | { type: 'error'; data: ErrorBody };

export interface TurnStreamResult {
  turnDone: Extract<StreamEvent, { type: 'turn_done' }>['data'] | null;
}

export async function runTurn(
  sessionId: string,
  body: TurnRequest,
  onEvent: (event: StreamEvent) => void,
  signal?: AbortSignal,
): Promise<TurnStreamResult> {
  const path = `/v1/sessions/${encodeURIComponent(sessionId)}/turns`;
  const response = await fetch(path, {
    method: 'POST',
    credentials: 'same-origin',
    headers: {
      Accept: 'text/event-stream',
      'Content-Type': 'application/json',
    },
    body: JSON.stringify(body),
    signal,
  });
  if (!response.ok) {
    if (response.status === 401) handleUnauthorized(path, response.status);
    let parsed: ErrorBody | null = null;
    try {
      parsed = (await response.json()) as ErrorBody;
    } catch {
      /* ignore */
    }
    throw new ApiError(response.status, parsed);
  }
  if (!response.body) {
    throw new Error('Turn response had no body');
  }

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';
  let turnDone: TurnStreamResult['turnDone'] = null;

  while (true) {
    const { done, value } = await reader.read();
    if (value) {
      buffer += decoder.decode(value, { stream: true });
    }
    if (done) {
      buffer += decoder.decode();
    }

    buffer = dispatchSseBuffer(buffer, (event) => {
      if (event.type === 'turn_done') turnDone = event.data;
      onEvent(event);
    }, done);
    if (done) break;
  }

  return { turnDone };
}

function dispatchSseBuffer(
  buffer: string,
  onEvent: (event: StreamEvent) => void,
  flushRemainder: boolean,
): string {
  const normalized = buffer.replace(/\r\n/g, '\n');
  const parts = normalized.split('\n\n');
  const remainder = parts.pop() ?? '';

  for (const chunk of parts) {
    const event = parseSseChunk(chunk);
    if (event) onEvent(event);
  }

  if (flushRemainder && remainder.trim()) {
    const event = parseSseChunk(remainder);
    if (event) onEvent(event);
    return '';
  }

  return remainder;
}

function parseSseChunk(chunk: string): StreamEvent | null {
  let type = '';
  const dataLines: string[] = [];
  for (const line of chunk.split('\n')) {
    if (line.startsWith('event:')) {
      type = line.slice(6).trim();
      dataLines.length = 0;
    } else if (line.startsWith('data:')) {
      dataLines.push(line.slice(5).trim());
    }
  }
  if (!type || dataLines.length === 0) return null;
  try {
    const data = JSON.parse(dataLines.join('\n')) as StreamEvent['data'];
    if (
      type === 'text_delta' ||
      type === 'session_named' ||
      type === 'turn_done' ||
      type === 'error'
    ) {
      return { type, data } as StreamEvent;
    }
  } catch {
    return null;
  }
  return null;
}
