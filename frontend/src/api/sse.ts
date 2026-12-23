// Server-sent-events parsing for POST responses (EventSource only supports GET).

import { REQUEST_HEADERS, errorFromResponse } from "./client";
import type { ChatRequest, FinalEvent, RunEvent } from "./types";

export interface SseEvent {
  event: string;
  data: string;
}

/**
 * Incremental SSE parser. Feed it decoded text in arbitrary pieces; it emits complete
 * events. Comment lines (starting with ":") are keep-alive pings and are ignored.
 */
export function createSseParser(onEvent: (event: SseEvent) => void) {
  let buffer = "";
  let eventName = "";
  let dataLines: string[] = [];

  const dispatch = () => {
    if (dataLines.length > 0 || eventName) {
      onEvent({ event: eventName || "message", data: dataLines.join("\n") });
    }
    eventName = "";
    dataLines = [];
  };

  const handleLine = (line: string) => {
    if (line === "") {
      dispatch();
      return;
    }
    if (line.startsWith(":")) return;
    const colon = line.indexOf(":");
    const field = colon === -1 ? line : line.slice(0, colon);
    let value = colon === -1 ? "" : line.slice(colon + 1);
    if (value.startsWith(" ")) value = value.slice(1);
    if (field === "event") eventName = value;
    else if (field === "data") dataLines.push(value);
  };

  return {
    feed(text: string) {
      buffer += text;
      for (;;) {
        const match = /\r\n|\n|\r/.exec(buffer);
        if (!match) break;
        // A lone "\r" at the very end may be the first half of "\r\n": wait for more.
        if (match[0] === "\r" && match.index === buffer.length - 1) break;
        const line = buffer.slice(0, match.index);
        buffer = buffer.slice(match.index + match[0].length);
        handleLine(line);
      }
    },
    /** Call when the stream ends; flushes an event that was not terminated by a blank line. */
    end() {
      if (buffer.length > 0) {
        handleLine(buffer.replace(/\r$/, ""));
        buffer = "";
      }
      dispatch();
    },
  };
}

export interface ChatHandlers {
  onRun?: (event: RunEvent) => void;
  onToken?: (content: string) => void;
  onThinking?: (content: string) => void;
  onError?: (error: { kind: string; message: string }) => void;
  onFinal?: (event: FinalEvent) => void;
}

/** POST a question and dispatch the streamed events. Resolves when the stream ends. */
export async function streamChat(
  caseUuid: string,
  body: ChatRequest,
  handlers: ChatHandlers,
  signal?: AbortSignal,
): Promise<void> {
  const response = await fetch(`/api/cases/${caseUuid}/chat`, {
    method: "POST",
    headers: { ...REQUEST_HEADERS, "Content-Type": "application/json", Accept: "text/event-stream" },
    body: JSON.stringify(body),
    signal,
  });
  if (!response.ok) throw await errorFromResponse(response);
  if (!response.body) throw new Error("The server returned no stream.");

  const parser = createSseParser(({ event, data }) => {
    let payload: unknown;
    try {
      payload = JSON.parse(data);
    } catch {
      return;
    }
    if (event === "run") handlers.onRun?.(payload as RunEvent);
    else if (event === "token") handlers.onToken?.((payload as { content: string }).content ?? "");
    else if (event === "thinking")
      handlers.onThinking?.((payload as { content: string }).content ?? "");
    else if (event === "error") handlers.onError?.(payload as { kind: string; message: string });
    else if (event === "final") handlers.onFinal?.(payload as FinalEvent);
  });

  const reader = response.body.getReader();
  const decoder = new TextDecoder("utf-8");
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    parser.feed(decoder.decode(value, { stream: true }));
  }
  parser.feed(decoder.decode());
  parser.end();
}
