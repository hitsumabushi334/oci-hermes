import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { EventEmitter, once } from "node:events";
import http2 from "node:http2";
import test from "node:test";

import { create, fromBinary, toBinary } from "@bufbuild/protobuf";

import {
  AgentClientMessageSchema,
  AgentServerMessageSchema,
} from "../gen/agent_pb.js";
import {
  ConnectEnvelopeDecoder,
  CursorBridgeServer,
  CursorConnectClient,
  CursorRunSession,
  encodeConnectEnvelope,
  OpenAIStreamWriter,
  PendingRunLedger,
} from "../dist/cursor-direct-bridge.mjs";


class FakeResponse extends EventEmitter {
  constructor() {
    super();
    this.chunks = [];
    this.headers = {};
    this.statusCode = undefined;
    this.ended = false;
  }

  setHeader(name, value) {
    this.headers[name.toLowerCase()] = value;
  }

  flushHeaders() {}

  flush() {}

  write(value) {
    this.chunks.push(String(value));
    return true;
  }

  end(value) {
    if (value !== undefined) {
      this.chunks.push(String(value));
    }
    this.ended = true;
  }

  text() {
    return this.chunks.join("");
  }
}


function writer(response, model = "cursor-model-composer-2-5@1") {
  return new OpenAIStreamWriter(response, {
    completionId: "chatcmpl-cursor-session",
    model,
    now: () => 1_700_000_000_000,
  });
}


function serverMessage(messageCase, value) {
  return create(AgentServerMessageSchema, {
    message: { case: messageCase, value },
  });
}


function interaction(messageCase, value = {}) {
  return serverMessage("interactionUpdate", {
    message: { case: messageCase, value },
  });
}


function clientMessage(frame) {
  return fromBinary(AgentClientMessageSchema, frame.payload);
}


async function waitFor(predicate, label, timeoutMs = 1_000) {
  const deadline = Date.now() + timeoutMs;
  while (!predicate()) {
    if (Date.now() >= deadline) {
      assert.fail(`timed out waiting for ${label}`);
    }
    await new Promise((resolve) => setImmediate(resolve));
  }
}


async function startAgentServer(onClientMessage) {
  const server = http2.createServer();
  const streams = new Set();
  server.on("stream", (stream, headers) => {
    streams.add(stream);
    stream.once("close", () => streams.delete(stream));
    assert.equal(headers[":path"], "/agent.v1.AgentService/Run");
    assert.equal(headers["content-type"], "application/connect+proto");
    stream.respond({
      ":status": 200,
      "content-type": "application/connect+proto",
    });
    const decoder = new ConnectEnvelopeDecoder({
      maxFrameBytes: 8 * 1024 * 1024,
    });
    const send = (message) => {
      stream.write(encodeConnectEnvelope(
        toBinary(AgentServerMessageSchema, message),
      ));
    };
    const endClean = () => {
      stream.write(encodeConnectEnvelope(
        Buffer.from("{}"),
        0x02,
      ));
      stream.end();
    };
    stream.on("data", (chunk) => {
      for (const frame of decoder.push(chunk)) {
        void onClientMessage(clientMessage(frame), {
          stream,
          send,
          endClean,
        });
      }
    });
  });
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  const address = server.address();
  return {
    authority: `http://127.0.0.1:${address.port}`,
    async close() {
      for (const stream of streams) {
        stream.close();
      }
      server.close();
      await once(server, "close");
    },
  };
}


function makeSession(authority, overrides = {}) {
  const client = new CursorConnectClient({
    authority,
    accessToken: "cursor-test-token",
    clientVersion: "cli-test",
    timeoutMs: 1_000,
  });
  return new CursorRunSession({
    client,
    ledger: new PendingRunLedger(),
    heartbeatIntervalMs: 10,
    closeGraceMs: 500,
    ...overrides,
  });
}


function startRequest(streamWriter, overrides = {}) {
  return {
    writer: streamWriter,
    modelAlias: "cursor-model-composer-2-5@1",
    modelRecord: {
      requestModelId: "wire-composer-2-5-202607",
      displayModelId: "composer-2.5",
      displayName: "Composer 2.5",
      maxMode: false,
    },
    hermesSessionId: "hermes-session-a",
    historyFingerprint: "history-a",
    messages: [{ role: "user", content: "Reply in two pieces." }],
    tools: [],
    ...overrides,
  };
}


test("uses the exact wire model id and forwards text deltas immediately", async () => {
  let runRequest;
  let releaseSecond;
  const secondGate = new Promise((resolve) => {
    releaseSecond = resolve;
  });
  const agent = await startAgentServer(async (message, channel) => {
    if (message.message.case !== "runRequest") {
      return;
    }
    runRequest = message.message.value;
    channel.send(interaction("textDelta", { text: "STREAM_" }));
    await secondGate;
    channel.send(interaction("textDelta", { text: "OK" }));
    channel.send(interaction("turnEnded"));
    channel.endClean();
  });

  try {
    const response = new FakeResponse();
    const completion = makeSession(agent.authority).start(
      startRequest(writer(response)),
    );

    await waitFor(
      () => response.text().includes('"content":"STREAM_"'),
      "first Cursor delta",
    );
    assert.doesNotMatch(response.text(), /"content":"OK"/);
    assert.equal(runRequest.modelDetails.modelId, "wire-composer-2-5-202607");
    assert.equal(runRequest.requestedModel.modelId, "wire-composer-2-5-202607");
    assert.equal(runRequest.customSystemPrompt, undefined);

    releaseSecond();
    assert.deepEqual(await completion, {
      status: "complete",
      stopReason: "stop",
    });
    assert.match(response.text(), /"content":"OK"/);
    assert.equal(response.ended, true);
  } finally {
    await agent.close();
  }
});


test("answers request context and bounded KV controls without visible SSE", async () => {
  const seen = {
    heartbeat: false,
    requestContext: undefined,
    getBlob: undefined,
    setBlob: false,
  };
  let releaseOutput;
  const outputGate = new Promise((resolve) => {
    releaseOutput = resolve;
  });
  const blobId = Uint8Array.from([0x0a, 0x0b]);
  const blobData = Uint8Array.from([0x10, 0x20, 0x30]);
  const agent = await startAgentServer(async (message, channel) => {
    switch (message.message.case) {
      case "runRequest":
        channel.send(serverMessage("execServerMessage", {
          id: 1,
          execId: "exec-context",
          message: { case: "requestContextArgs", value: {} },
        }));
        channel.send(serverMessage("kvServerMessage", {
          id: 2,
          message: {
            case: "setBlobArgs",
            value: { blobId, blobData },
          },
        }));
        channel.send(serverMessage("kvServerMessage", {
          id: 3,
          message: {
            case: "getBlobArgs",
            value: { blobId },
          },
        }));
        await outputGate;
        channel.send(interaction("textDelta", { text: "CONTROL_OK" }));
        channel.send(interaction("turnEnded"));
        channel.endClean();
        break;
      case "clientHeartbeat":
        seen.heartbeat = true;
        break;
      case "execClientMessage":
        if (message.message.value.message.case === "requestContextResult") {
          seen.requestContext = (
            message.message.value.message.value.result.value.requestContext
          );
        }
        break;
      case "kvClientMessage":
        if (message.message.value.message.case === "setBlobResult") {
          seen.setBlob = true;
        }
        if (message.message.value.message.case === "getBlobResult") {
          seen.getBlob = message.message.value.message.value.blobData;
        }
        break;
      default:
        break;
    }
  });

  try {
    const response = new FakeResponse();
    const completion = makeSession(agent.authority).start(startRequest(
      writer(response),
      {
        tools: [{
          type: "function",
          function: {
            name: "read_file",
            description: "Read a file through Hermes",
            parameters: {
              type: "object",
              properties: { path: { type: "string" } },
              required: ["path"],
            },
          },
        }],
      },
    ));

    await waitFor(
      () => (
        seen.heartbeat
        && seen.requestContext
        && seen.setBlob
        && seen.getBlob
      ),
      "Cursor control responses",
    );
    assert.equal(response.chunks.length, 0);
    assert.deepEqual(Buffer.from(seen.getBlob), Buffer.from(blobData));
    assert.equal(seen.requestContext.tools.length, 1);
    assert.equal(seen.requestContext.tools[0].name, "read_file");
    assert.deepEqual(seen.requestContext.fileContents, {});

    releaseOutput();
    assert.equal((await completion).status, "complete");
    assert.match(response.text(), /CONTROL_OK/);
  } finally {
    await agent.close();
  }
});


test("suspends for a Hermes tool result and resumes the same Cursor stream", async () => {
  let cursorStream;
  let receivedReadResult;
  const agent = await startAgentServer((message, channel) => {
    if (message.message.case === "runRequest") {
      cursorStream = channel.stream;
      channel.send(serverMessage("execServerMessage", {
        id: 9,
        execId: "exec-read",
        message: {
          case: "readArgs",
          value: {
            path: "README.md",
            toolCallId: "cursor-read-1",
          },
        },
      }));
      return;
    }
    if (
      message.message.case === "execClientMessage"
      && message.message.value.message.case === "readResult"
    ) {
      receivedReadResult = message.message.value.message.value;
      channel.send(interaction("textDelta", { text: "HERMES_TOOL_OK" }));
      channel.send(interaction("turnEnded"));
      channel.endClean();
    }
  });

  try {
    const session = makeSession(agent.authority);
    const firstResponse = new FakeResponse();
    const firstPhase = await session.start(startRequest(
      writer(firstResponse),
      {
        tools: [{
          type: "function",
          function: {
            name: "read_file",
            description: "Read a file",
            parameters: {
              type: "object",
              properties: { path: { type: "string" } },
              required: ["path"],
            },
          },
        }],
      },
    ));

    assert.equal(firstPhase.status, "tool_pending");
    assert.equal(firstPhase.toolName, "read_file");
    assert.match(firstResponse.text(), /"name":"read_file"/);
    assert.match(firstResponse.text(), /"finish_reason":"tool_calls"/);
    assert.equal(cursorStream.closed, false);

    const secondResponse = new FakeResponse();
    const secondPhase = await session.resume({
      writer: writer(secondResponse),
      openAIToolCallId: firstPhase.openAIToolCallId,
      toolName: "read_file",
      toolMessage: {
        role: "tool",
        tool_call_id: firstPhase.openAIToolCallId,
        content: JSON.stringify({ content: "# Hermes" }),
      },
      hermesSessionId: "hermes-session-a",
      modelAlias: "cursor-model-composer-2-5@1",
      historyFingerprint: "history-a",
    });

    assert.equal(secondPhase.status, "complete");
    assert.equal(receivedReadResult.result.case, "success");
    assert.match(secondResponse.text(), /HERMES_TOOL_OK/);
  } finally {
    await agent.close();
  }
});


test("rejects a parallel Cursor exec without aborting the active Hermes tool", async () => {
  let parallelResult;
  const agent = await startAgentServer((message, channel) => {
    if (message.message.case === "runRequest") {
      channel.send(serverMessage("execServerMessage", {
        id: 21,
        execId: "exec-primary-read",
        message: {
          case: "readArgs",
          value: { path: "README.md", toolCallId: "cursor-primary-read" },
        },
      }));
      channel.send(serverMessage("execServerMessage", {
        id: 22,
        execId: "exec-parallel-read",
        message: {
          case: "readArgs",
          value: { path: "pyproject.toml", toolCallId: "cursor-parallel-read" },
        },
      }));
      return;
    }
    if (message.message.case !== "execClientMessage") {
      return;
    }
    const execMessage = message.message.value;
    if (execMessage.id === 22 && execMessage.message.case === "readResult") {
      parallelResult = execMessage.message.value;
      return;
    }
    if (execMessage.id === 21 && execMessage.message.case === "readResult") {
      channel.send(interaction("textDelta", { text: "PRIMARY_TOOL_OK" }));
      channel.send(interaction("turnEnded"));
      channel.endClean();
    }
  });

  try {
    const session = makeSession(agent.authority);
    const firstPhase = await session.start(startRequest(writer(new FakeResponse()), {
      tools: [{
        type: "function",
        function: {
          name: "read_file",
          description: "Read a file",
          parameters: {
            type: "object",
            properties: { path: { type: "string" } },
            required: ["path"],
          },
        },
      }],
    }));
    assert.equal(firstPhase.status, "tool_pending");
    await waitFor(() => parallelResult, "parallel Cursor exec rejection");
    assert.equal(parallelResult.result.case, "error");

    const secondResponse = new FakeResponse();
    const secondPhase = await session.resume({
      writer: writer(secondResponse),
      openAIToolCallId: firstPhase.openAIToolCallId,
      toolName: "read_file",
      toolMessage: {
        role: "tool",
        tool_call_id: firstPhase.openAIToolCallId,
        content: JSON.stringify({ content: "# Hermes" }),
      },
      hermesSessionId: "hermes-session-a",
      modelAlias: "cursor-model-composer-2-5@1",
      historyFingerprint: "history-a",
    });

    assert.equal(secondPhase.status, "complete");
    assert.match(secondResponse.text(), /PRIMARY_TOOL_OK/);
  } finally {
    await agent.close();
  }
});

test("ignores trailing model updates while Hermes is executing a tool", async () => {
  const agent = await startAgentServer((message, channel) => {
    if (message.message.case === "runRequest") {
      channel.send(serverMessage("execServerMessage", {
        id: 10,
        execId: "exec-slow-read",
        message: {
          case: "readArgs",
          value: { path: "README.md", toolCallId: "cursor-slow-read-1" },
        },
      }));
      channel.send(interaction("textDelta", { text: "LATE_TEXT" }));
      channel.send(interaction("thinkingDelta", { text: "LATE_REASONING" }));
      channel.send(interaction("turnEnded"));
      return;
    }
    if (message.message.case === "execClientMessage"
      && message.message.value.message.case === "readResult") {
      channel.send(interaction("textDelta", { text: "SLOW_TOOL_OK" }));
      channel.send(interaction("turnEnded"));
      channel.endClean();
    }
  });

  try {
    const session = makeSession(agent.authority, { closeGraceMs: 20 });
    const firstPhase = await session.start(startRequest(writer(new FakeResponse()), {
      tools: [{
        type: "function",
        function: {
          name: "read_file",
          description: "Read a file",
          parameters: {
            type: "object",
            properties: { path: { type: "string" } },
            required: ["path"],
          },
        },
      }],
    }));
    assert.equal(firstPhase.status, "tool_pending");

    await new Promise((resolve) => setTimeout(resolve, 50));

    const secondResponse = new FakeResponse();
    const secondPhase = await session.resume({
      writer: writer(secondResponse),
      openAIToolCallId: firstPhase.openAIToolCallId,
      toolName: "read_file",
      toolMessage: {
        role: "tool",
        tool_call_id: firstPhase.openAIToolCallId,
        content: JSON.stringify({ content: "# Hermes" }),
      },
      hermesSessionId: "hermes-session-a",
      modelAlias: "cursor-model-composer-2-5@1",
      historyFingerprint: "history-a",
    });

    assert.equal(secondPhase.status, "complete");
    assert.match(secondResponse.text(), /SLOW_TOOL_OK/);
  } finally {
    await agent.close();
  }
});

test("keeps a failed pending result retryable instead of changing it to unknown", async () => {
  const agent = await startAgentServer((message, channel) => {
    if (message.message.case === "runRequest") {
      channel.send(serverMessage("execServerMessage", {
        id: 11,
        execId: "exec-disconnected-read",
        message: {
          case: "readArgs",
          value: { path: "README.md", toolCallId: "cursor-disconnected-read-1" },
        },
      }));
      channel.endClean();
    }
  });
  const bridge = new CursorBridgeServer(bridgeOptions({
    client: new CursorConnectClient({
      authority: agent.authority,
      accessToken: "cursor-test-token",
      clientVersion: "cli-test",
      timeoutMs: 1_000,
    }),
  }));
  await bridge.listen();

  try {
    const firstMessages = [{ role: "user", content: "Read README.md" }];
    const tool = {
      type: "function",
      function: {
        name: "read_file",
        description: "Read a file through Hermes",
        parameters: {
          type: "object",
          properties: { path: { type: "string" } },
          required: ["path"],
        },
      },
    };
    const firstResponse = await fetch(`${bridge.url}/v1/chat/completions`, {
      method: "POST",
      headers: authHeaders(),
      body: JSON.stringify({
        hermes_session_id: "hermes-disconnected-session",
        model: "cursor-model-composer-2-5@1",
        messages: firstMessages,
        tools: [tool],
        stream: true,
      }),
    });
    const toolCall = parseSse(await firstResponse.text())
      .flatMap((event) => event.choices ?? [])
      .map((choice) => choice.delta?.tool_calls?.[0])
      .find(Boolean);
    assert.ok(toolCall);
    await new Promise((resolve) => setTimeout(resolve, 20));

    const continuationBody = JSON.stringify({
      hermes_session_id: "hermes-disconnected-session",
      model: "cursor-model-composer-2-5@1",
      messages: [
        ...firstMessages,
        { role: "assistant", content: null, tool_calls: [toolCall] },
        {
          role: "tool",
          tool_call_id: toolCall.id,
          content: JSON.stringify({ content: "# Hermes" }),
        },
      ],
      tools: [tool],
      stream: true,
    });
    const firstRetry = await fetch(`${bridge.url}/v1/chat/completions`, {
      method: "POST",
      headers: authHeaders(),
      body: continuationBody,
    });
    const secondRetry = await fetch(`${bridge.url}/v1/chat/completions`, {
      method: "POST",
      headers: authHeaders(),
      body: continuationBody,
    });

    assert.equal(firstRetry.status, 502);
    assert.equal(secondRetry.status, 502);
    assert.equal(
      (await secondRetry.json()).error.code,
      "CURSOR_RUN_NOT_RESUMABLE",
    );
  } finally {
    await bridge.close();
    await agent.close();
  }
});

test("protects an in-flight resume from duplicate requests and pending expiry", async () => {
  let releaseCompletion;
  let markResultReceived;
  const completionReleased = new Promise((resolve) => {
    releaseCompletion = resolve;
  });
  const resultReceived = new Promise((resolve) => {
    markResultReceived = resolve;
  });
  const agent = await startAgentServer((message, channel) => {
    if (message.message.case === "runRequest") {
      channel.send(serverMessage("execServerMessage", {
        id: 12,
        execId: "exec-in-flight-read",
        message: {
          case: "readArgs",
          value: { path: "README.md", toolCallId: "cursor-in-flight-read-1" },
        },
      }));
      return;
    }
    if (message.message.case === "execClientMessage"
      && message.message.value.message.case === "readResult") {
      markResultReceived();
      void completionReleased.then(() => {
        channel.send(interaction("textDelta", { text: "IN_FLIGHT_OK" }));
        channel.send(interaction("turnEnded"));
        channel.endClean();
      });
    }
  });
  const bridge = new CursorBridgeServer(bridgeOptions({
    client: new CursorConnectClient({
      authority: agent.authority,
      accessToken: "cursor-test-token",
      clientVersion: "cli-test",
      timeoutMs: 1_000,
    }),
    pendingTtlMs: 20,
  }));
  await bridge.listen();

  try {
    const firstMessages = [{ role: "user", content: "Read README.md" }];
    const tool = {
      type: "function",
      function: {
        name: "read_file",
        description: "Read a file through Hermes",
        parameters: {
          type: "object",
          properties: { path: { type: "string" } },
          required: ["path"],
        },
      },
    };
    const firstResponse = await fetch(`${bridge.url}/v1/chat/completions`, {
      method: "POST",
      headers: authHeaders(),
      body: JSON.stringify({
        hermes_session_id: "hermes-in-flight-session",
        model: "cursor-model-composer-2-5@1",
        messages: firstMessages,
        tools: [tool],
        stream: true,
      }),
    });
    const toolCall = parseSse(await firstResponse.text())
      .flatMap((event) => event.choices ?? [])
      .map((choice) => choice.delta?.tool_calls?.[0])
      .find(Boolean);
    assert.ok(toolCall);
    const continuationBody = JSON.stringify({
      hermes_session_id: "hermes-in-flight-session",
      model: "cursor-model-composer-2-5@1",
      messages: [
        ...firstMessages,
        { role: "assistant", content: null, tool_calls: [toolCall] },
        {
          role: "tool",
          tool_call_id: toolCall.id,
          content: JSON.stringify({ content: "# Hermes" }),
        },
      ],
      tools: [tool],
      stream: true,
    });
    const ownerResponsePromise = fetch(`${bridge.url}/v1/chat/completions`, {
      method: "POST",
      headers: authHeaders(),
      body: continuationBody,
    });
    await resultReceived;
    await new Promise((resolve) => setTimeout(resolve, 50));

    const duplicateResponse = await fetch(`${bridge.url}/v1/chat/completions`, {
      method: "POST",
      headers: authHeaders(),
      body: continuationBody,
    });
    assert.equal(duplicateResponse.status, 503);
    assert.equal(
      (await duplicateResponse.json()).error.code,
      "CURSOR_PENDING_RESULT_IN_PROGRESS",
    );

    releaseCompletion();
    const ownerResponse = await ownerResponsePromise;
    assert.equal(ownerResponse.status, 200);
    assert.match(await ownerResponse.text(), /IN_FLIGHT_OK/);
  } finally {
    releaseCompletion();
    await bridge.close();
    await agent.close();
  }
});

function fakeCatalog() {
  const record = Object.freeze({
    alias: "cursor-model-composer-2-5@1",
    requestModelId: "wire-composer-2-5-202607",
    displayModelId: "composer-2.5",
    displayName: "Composer 2.5",
    maxMode: false,
  });
  return {
    generation: 7,
    async refresh() {
      return this.listOpenAIModels();
    },
    async resolve(alias) {
      if (alias !== record.alias) {
        const error = new Error("CURSOR_MODEL_NOT_FOUND");
        error.code = "CURSOR_MODEL_NOT_FOUND";
        throw error;
      }
      return record;
    },
    listOpenAIModels() {
      return [{
        id: record.alias,
        object: "model",
        created: 0,
        owned_by: "cursor-direct",
        display_name: record.displayName,
      }];
    },
  };
}


function bridgeOptions(overrides = {}) {
  return {
    host: "127.0.0.1",
    port: 0,
    localKey: "local-test-key",
    build: `sha256:${"a".repeat(64)}`,
    catalog: fakeCatalog(),
    client: {},
    ledger: new PendingRunLedger(),
    ...overrides,
  };
}


function authHeaders(key = "local-test-key") {
  return {
    authorization: `Bearer ${key}`,
    "content-type": "application/json",
  };
}


function parseSse(text) {
  return text.split("\n")
    .filter((line) => line.startsWith("data: ") && line !== "data: [DONE]")
    .map((line) => JSON.parse(line.slice("data: ".length)));
}


test("loopback API rejects unsafe binds, bad auth, non-streaming, and large bodies", async () => {
  const unsafe = new CursorBridgeServer(bridgeOptions({ host: "0.0.0.0" }));
  await assert.rejects(
    unsafe.listen(),
    (error) => error.code === "CURSOR_BIND_NOT_LOOPBACK",
  );

  const bridge = new CursorBridgeServer(bridgeOptions({ maxBodyBytes: 256 }));
  await bridge.listen();
  try {
    const unauthenticatedHealth = await fetch(`${bridge.url}/health`);
    assert.equal(unauthenticatedHealth.status, 401);
    assert.equal(
      (await unauthenticatedHealth.json()).error.code,
      "CURSOR_LOCAL_AUTH_FAILED",
    );
    const healthResponse = await fetch(`${bridge.url}/health`, {
      headers: authHeaders(),
    });
    assert.equal(healthResponse.status, 200);
    assert.deepEqual(await healthResponse.json(), {
      service: "hermes-cursor-direct",
      protocol_version: 1,
      build: `sha256:${"a".repeat(64)}`,
      status: "healthy",
    });

    for (const headers of [{}, authHeaders("wrong-key")]) {
      const response = await fetch(`${bridge.url}/v1/models`, { headers });
      assert.equal(response.status, 401);
      assert.equal((await response.json()).error.code, "CURSOR_LOCAL_AUTH_FAILED");
    }

    const nonStreaming = await fetch(`${bridge.url}/v1/chat/completions`, {
      method: "POST",
      headers: authHeaders(),
      body: JSON.stringify({
        model: "cursor-model-composer-2-5@1",
        messages: [{ role: "user", content: "hello" }],
        stream: false,
      }),
    });
    assert.equal(nonStreaming.status, 400);
    assert.equal((await nonStreaming.json()).error.code, "CURSOR_STREAM_REQUIRED");

    const tooLarge = await fetch(`${bridge.url}/v1/chat/completions`, {
      method: "POST",
      headers: authHeaders(),
      body: JSON.stringify({ value: "x".repeat(400) }),
    });
    assert.equal(tooLarge.status, 413);
    assert.equal((await tooLarge.json()).error.code, "CURSOR_REQUEST_TOO_LARGE");
  } finally {
    await bridge.close();
  }
});


test("OpenAI loopback API resumes a Hermes tool on one Cursor HTTP/2 stream", async () => {
  let runRequest;
  let cursorStream;
  let cursorStreamCount = 0;
  let readResult;
  const diagnosticRecords = [];
  const agent = await startAgentServer((message, channel) => {
    if (message.message.case === "runRequest") {
      runRequest = message.message.value;
      cursorStream = channel.stream;
      cursorStreamCount += 1;
      channel.send(serverMessage("execServerMessage", {
        id: 17,
        execId: "exec-http-read",
        message: {
          case: "readArgs",
          value: {
            path: "README.md",
            toolCallId: "cursor-http-read",
          },
        },
      }));
      return;
    }
    if (
      message.message.case === "execClientMessage"
      && message.message.value.message.case === "readResult"
    ) {
      readResult = message.message.value.message.value;
      channel.send(interaction("textDelta", { text: "HTTP_" }));
      channel.send(interaction("textDelta", { text: "STREAM_OK" }));
      channel.send(interaction("turnEnded"));
      channel.endClean();
    }
  });
  const bridge = new CursorBridgeServer(bridgeOptions({
    client: new CursorConnectClient({
      authority: agent.authority,
      accessToken: "cursor-test-token",
      clientVersion: "cli-test",
      timeoutMs: 1_000,
    }),
    diagnostics: {
      emit(event, fields = {}) {
        diagnosticRecords.push({ event, ...fields });
      },
    },
  }));
  await bridge.listen();

  try {
    const firstMessages = [{ role: "user", content: "Read README.md" }];
    const tool = {
      type: "function",
      function: {
        name: "read_file",
        description: "Read a file through Hermes",
        parameters: {
          type: "object",
          properties: { path: { type: "string" } },
          required: ["path"],
        },
      },
    };
    const firstResponse = await fetch(`${bridge.url}/v1/chat/completions`, {
      method: "POST",
      headers: authHeaders(),
      body: JSON.stringify({
        hermes_session_id: "hermes-http-session",
        model: "cursor-model-composer-2-5@1",
        messages: firstMessages,
        tools: [tool],
        stream: true,
      }),
    });
    assert.equal(firstResponse.status, 200);
    const firstEvents = parseSse(await firstResponse.text());
    const toolCall = firstEvents
      .flatMap((event) => event.choices ?? [])
      .map((choice) => choice.delta?.tool_calls?.[0])
      .find(Boolean);
    assert.equal(toolCall.function.name, "read_file");
    assert.equal(runRequest.modelDetails.modelId, "wire-composer-2-5-202607");
    assert.equal(cursorStream.closed, false);

    const continuationMessages = [
      ...firstMessages,
      {
        role: "assistant",
        content: null,
        tool_calls: [toolCall],
      },
      {
        role: "tool",
        tool_call_id: toolCall.id,
        content: JSON.stringify({ content: "# Hermes" }),
      },
    ];
    const secondResponse = await fetch(`${bridge.url}/v1/chat/completions`, {
      method: "POST",
      headers: authHeaders(),
      body: JSON.stringify({
        hermes_session_id: "hermes-http-session",
        model: "cursor-model-composer-2-5@1",
        messages: continuationMessages,
        tools: [tool],
        stream: true,
      }),
    });
    assert.equal(secondResponse.status, 200);
    const secondText = await secondResponse.text();
    assert.match(secondText, /"content":"HTTP_"/);
    assert.match(secondText, /"content":"STREAM_OK"/);
    assert.equal(readResult.result.case, "success");
    assert.equal(cursorStreamCount, 1);

    const selected = diagnosticRecords.find((record) => record.event === "model_selected");
    assert.equal(selected.model_alias, "cursor-model-composer-2-5@1");
    assert.equal(selected.catalog_generation, 7);
    const correlated = diagnosticRecords.filter(
      (record) => record.correlation_id === selected.correlation_id,
    );
    const bound = correlated.find((record) => record.event === "model_bound");
    assert.match(bound.model_binding_sha256, /^[a-f0-9]{64}$/);
    assert.equal(
      bound.model_binding_sha256,
      createHash("sha256")
        .update("cursor-model-composer-2-5@1\0wire-composer-2-5-202607")
        .digest("hex"),
    );
    assert.equal(Object.hasOwn(bound, "request_model_id"), false);
    assert.equal(correlated.some((record) => record.event === "tool_requested"), true);
    assert.equal(correlated.some((record) => record.event === "tool_result_received"), true);
    assert.equal(
      correlated.filter((record) => record.event === "content_chunk").length,
      2,
    );
    assert.equal(
      correlated.some((record) => Object.hasOwn(record, "content")),
      false,
    );
  } finally {
    await bridge.close();
    await agent.close();
  }
});
