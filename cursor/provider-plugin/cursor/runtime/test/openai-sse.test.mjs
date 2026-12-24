import assert from "node:assert/strict";
import test from "node:test";

import { OpenAIStreamWriter } from "../dist/cursor-direct-bridge.mjs";


class FakeResponse {
  constructor() {
    this.chunks = [];
    this.headers = {};
    this.flushHeadersCount = 0;
    this.flushCount = 0;
    this.endCount = 0;
    this.statusCode = undefined;
  }

  setHeader(name, value) {
    this.headers[name.toLowerCase()] = value;
  }

  flushHeaders() {
    this.flushHeadersCount += 1;
  }

  write(chunk) {
    this.chunks.push(String(chunk));
    return true;
  }

  flush() {
    this.flushCount += 1;
  }

  end(chunk) {
    if (chunk !== undefined) {
      this.chunks.push(String(chunk));
    }
    this.endCount += 1;
  }
}


function createWriter(response) {
  let clock = 1_700_000_000_000;
  return new OpenAIStreamWriter(response, {
    completionId: "chatcmpl-test",
    model: "cursor-model-cursor-grok-4-5-low@1",
    now: () => clock++,
  });
}


test("writes every text and reasoning delta immediately", () => {
  const response = new FakeResponse();
  const writer = createWriter(response);

  writer.writeText("GROK");
  assert.match(response.chunks.join(""), /"content":"GROK"/);
  const firstWriteCount = response.chunks.length;

  writer.writeReasoning("thinking");
  assert.equal(response.chunks.length, firstWriteCount + 1);
  assert.match(
    response.chunks.join(""),
    /"reasoning_content":"thinking"/,
  );

  writer.writeText("_LOW_OK");
  writer.finish("stop");

  assert.equal(response.flushHeadersCount, 1);
  assert.equal(response.flushCount, 5);
  assert.match(response.chunks.at(-1), /\[DONE\]/);
  assert.equal(response.endCount, 1);
});


test("preserves a one-token response instead of treating it as empty", () => {
  const response = new FakeResponse();
  const writer = createWriter(response);

  writer.writeText("X");
  writer.finish("stop");

  const stream = response.chunks.join("");
  assert.match(stream, /"content":"X"/);
  assert.equal(writer.hasVisibleOutput, true);
});


test("streams a Hermes-compatible OpenAI tool call delta", () => {
  const response = new FakeResponse();
  const writer = createWriter(response);

  writer.writeToolCall({
    id: "call_cursor_abc",
    name: "terminal",
    arguments: "{\"command\":\"pwd\"}",
  });
  writer.finish("tool_calls");

  const events = response.chunks.join("");
  assert.match(events, /"finish_reason":"tool_calls"/);
  assert.match(events, /"id":"call_cursor_abc"/);
  assert.match(events, /"name":"terminal"/);
  assert.match(events, /\\"command\\":\\"pwd\\"/);
});


test("uses a JSON error before headers and an SSE error after streaming starts", () => {
  const beforeResponse = new FakeResponse();
  createWriter(beforeResponse).failBeforeHeaders(
    "CURSOR_UPSTREAM_FAILED",
    502,
  );

  assert.equal(beforeResponse.statusCode, 502);
  assert.equal(
    beforeResponse.headers["content-type"],
    "application/json; charset=utf-8",
  );
  assert.deepEqual(JSON.parse(beforeResponse.chunks.join("")), {
    error: {
      message: "CURSOR_UPSTREAM_FAILED",
      type: "cursor_direct_error",
      code: "CURSOR_UPSTREAM_FAILED",
    },
  });

  const afterResponse = new FakeResponse();
  const writer = createWriter(afterResponse);
  writer.writeText("partial");
  writer.failBeforeHeaders("CURSOR_STREAM_FAILED", 502);

  assert.match(afterResponse.chunks.join(""), /"error":/);
  assert.match(afterResponse.chunks.at(-1), /\[DONE\]/);
  assert.equal(afterResponse.endCount, 1);
});



test("reports content-free streaming evidence for every flushed delta", () => {
  const response = new FakeResponse();
  const events = [];
  const writer = new OpenAIStreamWriter(response, {
    completionId: "chatcmpl-evidence",
    model: "cursor-model-composer-2-5@1",
    now: () => 1_700_000_000_000,
    onEvent: (event, fields) => events.push({ event, ...fields }),
  });

  writer.writeText("A");
  writer.writeText("β");
  writer.finish("stop");

  assert.deepEqual(events, [
    { event: "content_chunk", byte_count: 1 },
    { event: "content_chunk", byte_count: 2 },
    { event: "stream_completed", state: "stop" },
  ]);
  assert.equal(JSON.stringify(events).includes("A"), false);
  assert.equal(JSON.stringify(events).includes("β"), false);
});
