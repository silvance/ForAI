import { afterEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "../api/client";
import { createSseParser, streamChat, type SseEvent } from "../api/sse";

function collect() {
  const events: SseEvent[] = [];
  const parser = createSseParser((event) => events.push(event));
  return { events, parser };
}

describe("createSseParser", () => {
  it("parses complete events", () => {
    const { events, parser } = collect();
    parser.feed('event: token\ndata: {"content":"Hi"}\n\n');
    expect(events).toEqual([{ event: "token", data: '{"content":"Hi"}' }]);
  });

  it("ignores ping comments", () => {
    const { events, parser } = collect();
    parser.feed(": ping\n\n: ping\n\nevent: token\ndata: 1\n\n: ping\n\n");
    expect(events).toEqual([{ event: "token", data: "1" }]);
  });

  it("handles events split across arbitrary chunk boundaries", () => {
    const text = 'event: run\ndata: {"run_uuid":"abc"}\n\n: ping\n\nevent: token\ndata: {"content":"a b"}\n\nevent: final\ndata: {"run_id":7}\n\n';
    for (let size = 1; size <= 9; size += 1) {
      const { events, parser } = collect();
      for (let i = 0; i < text.length; i += size) parser.feed(text.slice(i, i + size));
      parser.end();
      expect(events.map((e) => e.event)).toEqual(["run", "token", "final"]);
      expect(JSON.parse(events[1].data)).toEqual({ content: "a b" });
    }
  });

  it("supports CRLF line endings and multi-line data", () => {
    const { events, parser } = collect();
    parser.feed("event: x\r\ndata: line1\r\ndata: line2\r\n\r\n");
    expect(events).toEqual([{ event: "x", data: "line1\nline2" }]);
  });

  it("does not split CRLF that straddles two chunks into an empty line", () => {
    const { events, parser } = collect();
    parser.feed("event: a\r");
    parser.feed("\ndata: 1\r");
    parser.feed("\n\r");
    parser.feed("\n");
    expect(events).toEqual([{ event: "a", data: "1" }]);
  });

  it("defaults the event name to message and flushes at end", () => {
    const { events, parser } = collect();
    parser.feed("data: tail");
    expect(events).toEqual([]);
    parser.end();
    expect(events).toEqual([{ event: "message", data: "tail" }]);
  });
});

function streamResponse(chunks: string[]): Response {
  const encoder = new TextEncoder();
  const body = new ReadableStream<Uint8Array>({
    start(controller) {
      for (const chunk of chunks) controller.enqueue(encoder.encode(chunk));
      controller.close();
    },
  });
  return new Response(body, { status: 200, headers: { "Content-Type": "text/event-stream" } });
}

describe("streamChat", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("dispatches run, token, thinking and final events in order", async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      streamResponse([
        'event: run\ndata: {"run_uuid":"u1","conversation_id":3,"sources":[]}\n\n: pi',
        'ng\n\nevent: thinking\ndata: {"content":"hmm"}\n\nevent: token\ndata: {"content":"Hel',
        'lo"}\n\nevent: token\ndata: {"content":" there [S1]"}\n\n',
        'event: final\ndata: {"run_id":9,"status":"completed"}\n\n',
      ]),
    );
    vi.stubGlobal("fetch", fetchMock);
    const seen: string[] = [];
    let text = "";
    await streamChat(
      "case-1",
      { question: "q", scope: {} },
      {
        onRun: (e) => seen.push(`run:${e.run_uuid}`),
        onThinking: (c) => seen.push(`thinking:${c}`),
        onToken: (c) => {
          text += c;
        },
        onFinal: (e) => seen.push(`final:${e.run_id}`),
      },
    );
    expect(seen).toEqual(["run:u1", "thinking:hmm", "final:9"]);
    expect(text).toBe("Hello there [S1]");
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe("/api/cases/case-1/chat");
    expect(init.method).toBe("POST");
    expect(JSON.parse(init.body)).toEqual({ question: "q", scope: {} });
  });

  it("raises an ApiError for JSON errors returned before streaming starts", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        new Response(JSON.stringify({ error: { code: "no_model", message: "No chat model is selected." } }), {
          status: 422,
          headers: { "Content-Type": "application/json" },
        }),
      ),
    );
    await expect(streamChat("c", { question: "q", scope: {} }, {})).rejects.toMatchObject({
      code: "no_model",
      status: 422,
      message: "No chat model is selected.",
    });
    await expect(streamChat("c", { question: "q", scope: {} }, {})).rejects.toBeInstanceOf(ApiError);
  });
});
