import assert from "node:assert/strict";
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
