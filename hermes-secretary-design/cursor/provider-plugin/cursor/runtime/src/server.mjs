import {
  createHash,
  randomUUID,
  timingSafeEqual,
} from "node:crypto";
import http from "node:http";
import { resolve } from "node:path";
import { pathToFileURL } from "node:url";

import { create, toBinary } from "@bufbuild/protobuf";

import {
  AgentClientMessageSchema,
  AgentRunRequestSchema,
  AgentServerMessageSchema,
  ClientHeartbeatSchema,
  ConversationActionSchema,
  ConversationStateStructureSchema,
  KvClientMessageSchema,
  ModelDetailsSchema,
  RequestedModelSchema,
  RequestContextResultSchema,
  RequestContextSchema,
  RequestContextSuccessSchema,
  ResumeActionSchema,
  UserMessageActionSchema,
  UserMessageSchema,
} from "../gen/agent_pb.js";
import {
  computeFileSha256,
  generateCursorAuthParams,
  isTokenExpiringSoon,
  loadCredential,
  loadLocalKey,
  loginCursorToFile,
  openDiagnosticFile,
  persistCredential,
  pollCursorAuth,
  refreshCursorCredential,
} from "./auth.mjs";
import {
  ConnectEnvelopeDecoder,
  encodeConnectEnvelope,
} from "./connect-framing.mjs";
import { CursorConnectClient } from "./connect-client.mjs";
import { DiagnosticSink } from "./diagnostics.mjs";
import {
  CursorModelCatalog,
  modelBindingSha256,
} from "./model-catalog.mjs";
import { OpenAIStreamWriter } from "./openai-sse.mjs";
import {
  fingerprintHistory,
  PendingRunLedger,
} from "./pending-ledger.mjs";
import {
  buildMcpToolDefinitions,
  encodeHermesResult,
  mapExecToHermesTool,
} from "./tool-bridge.mjs";

export const BRIDGE_PROTOCOL_VERSION = 1;

export {
  buildMcpToolDefinitions,
  computeFileSha256,
  ConnectEnvelopeDecoder,
  CursorConnectClient,
  CursorModelCatalog,
  DiagnosticSink,
  encodeConnectEnvelope,
  encodeHermesResult,
  fingerprintHistory,
  generateCursorAuthParams,
  isTokenExpiringSoon,
  loadCredential,
  loadLocalKey,
  loginCursorToFile,
  mapExecToHermesTool,
  openDiagnosticFile,
  OpenAIStreamWriter,
  PendingRunLedger,
  persistCredential,
  pollCursorAuth,
  refreshCursorCredential,
};

function deferred() {
  let resolve;
  let reject;
  const result = {
    settled: false,
    promise: new Promise((resolveValue, rejectValue) => {
      resolve = resolveValue;
      reject = rejectValue;
    }),
  };
  result.resolve = (value) => {
    if (!result.settled) {
      result.settled = true;
      resolve(value);
    }
  };
  result.reject = (error) => {
    if (!result.settled) {
      result.settled = true;
      reject(error);
    }
  };
  return result;
}


function errorWithCode(code) {
  const error = new Error(code);
  error.code = code;
  return error;
}


function messageText(content) {
  if (typeof content === "string") {
    return content;
  }
  if (!Array.isArray(content)) {
    return content == null ? "" : JSON.stringify(content);
  }
  return content.map((part) => {
    if (typeof part === "string") {
      return part;
    }
    if (part?.type === "text") {
      return part.text ?? "";
    }
    return "";
  }).filter(Boolean).join("\n");
}


function rootPromptEntry(message) {
  const text = messageText(message?.content);
  switch (message?.role) {
    case "system":
    case "developer":
      return text ? { role: "system", content: text } : undefined;
    case "user":
      return text
        ? { role: "user", content: [{ type: "text", text }] }
        : undefined;
    case "assistant":
      return text
        ? { role: "assistant", content: [{ type: "text", text }] }
        : undefined;
    case "tool":
      return text
        ? {
            role: "user",
            content: [{ type: "text", text: `[Tool Result]\n${text}` }],
          }
        : undefined;
    default:
      return undefined;
  }
}


export class CursorRunSession {
  constructor({
    client,
    ledger,
    heartbeatIntervalMs = 5_000,
    closeGraceMs = 5_000,
    firstEventTimeoutMs,
    idleTimeoutMs,
    maxBlobBytes = 1024 * 1024,
    maxBlobStoreBytes = 8 * 1024 * 1024,
    onFailure = null,
    onDetachedExec = null,
  }) {
    this.client = client;
    this.ledger = ledger;
    this.heartbeatIntervalMs = heartbeatIntervalMs;
    this.closeGraceMs = closeGraceMs;
    this.firstEventTimeoutMs = firstEventTimeoutMs;
    this.idleTimeoutMs = idleTimeoutMs;
    this.maxBlobBytes = maxBlobBytes;
    this.maxBlobStoreBytes = maxBlobStoreBytes;
    this.onFailure = onFailure;
    this.onDetachedExec = onDetachedExec;
    this.blobs = new Map();
    this.blobBytes = 0;
    this.pendingDescriptors = new Map();
    this.phase = null;
    this.run = null;
    this.transport = null;
    this.writer = null;
    this.tools = [];
    this.heartbeatTimer = null;
    this.sawTurnEnded = false;
    this.terminated = false;
    this.checkpoint = null;
  }

  async start(request) {
    if (this.run || this.transport) {
      throw errorWithCode("CURSOR_RUN_ALREADY_STARTED");
    }
    this.writer = request.writer;
    this.tools = request.tools ?? [];
    this.phase = deferred();

    try {
      this.transport = await this.client.openRun({
        requestSchema: AgentClientMessageSchema,
        responseSchema: AgentServerMessageSchema,
        onMessage: (message) => this.#onServerMessage(message),
        firstEventTimeoutMs: this.firstEventTimeoutMs,
        idleTimeoutMs: this.idleTimeoutMs,
      });
      this.run = this.ledger.create({
        hermesSessionId: request.hermesSessionId,
        modelAlias: request.modelAlias,
        historyFingerprint: request.historyFingerprint,
        cursorStream: this.transport,
        response: this.writer?.response,
      });
      const runMessage = this.#buildRunMessage(request);
      this.transport.done.then(
        () => this.#onTransportEnd(),
        (error) => this.#fail(error?.code ?? "CURSOR_CONNECT_FAILED"),
      );
      this.transport.write(runMessage);
      this.#startHeartbeat();
    } catch (error) {
      this.#fail(error?.code ?? "CURSOR_RUN_START_FAILED");
    }

    return this.phase.promise;
  }

  async resume({
    writer,
    openAIToolCallId,
    toolName,
    toolMessage,
    hermesSessionId,
    modelAlias,
    historyFingerprint,
  }) {
    if (this.terminated || !this.run || !this.transport) {
      throw errorWithCode("CURSOR_RUN_NOT_RESUMABLE");
    }
    const descriptorValue = this.pendingDescriptors.get(openAIToolCallId);
    if (!descriptorValue) {
      throw errorWithCode("CURSOR_PENDING_RESULT_UNKNOWN");
    }
    this.ledger.claimResult({
      openAIToolCallId,
      hermesSessionId,
      modelAlias,
      historyFingerprint,
      toolName,
      role: toolMessage?.role,
    });
    this.writer = writer;
    this.ledger.attachResponse(this.run.id, writer.response);
    this.phase = deferred();
    this.transport.resumeIdle();
    this.pendingDescriptors.delete(openAIToolCallId);

    try {
      const encoded = encodeHermesResult(descriptorValue, toolMessage);
      for (const execClientMessage of (
        Array.isArray(encoded) ? encoded : [encoded]
      )) {
        this.transport.write(create(AgentClientMessageSchema, {
          message: { case: "execClientMessage", value: execClientMessage },
        }));
      }
    } catch (error) {
      this.#fail(error?.code ?? "CURSOR_TOOL_RESULT_INVALID");
    }
    return this.phase.promise;
  }

  abort(code = "CURSOR_RUN_ABORTED") {
    this.#fail(code);
  }

  #buildRunMessage(request) {
    const messages = Array.isArray(request.messages) ? request.messages : [];
    const activeIndex = (
      messages.length > 0
      && ["user", "developer"].includes(messages.at(-1)?.role)
    ) ? messages.length - 1 : -1;
    const systemEntries = messages
      .slice(0, activeIndex < 0 ? messages.length : activeIndex)
      .map(rootPromptEntry)
      .filter(Boolean);
    if (!systemEntries.some((entry) => entry.role === "system")) {
      systemEntries.unshift({
        role: "system",
        content: "You are a helpful assistant.",
      });
    }
    const rootPromptMessagesJson = systemEntries.map((entry) => (
      this.#storeBlob(Buffer.from(JSON.stringify(entry), "utf8"))
    ));
    const conversationState = create(ConversationStateStructureSchema, {
      rootPromptMessagesJson,
      turns: [],
      todos: [],
      pendingToolCalls: [],
      previousWorkspaceUris: [],
      fileStates: {},
      fileStatesV2: {},
      summaryArchives: [],
      turnTimings: [],
      subagentStates: {},
      selfSummaryCount: 0,
      readPaths: [],
    });
    const active = activeIndex >= 0 ? messages[activeIndex] : undefined;
    const activeText = messageText(active?.content).trim();
    const action = create(ConversationActionSchema, {
      action: activeText
        ? {
            case: "userMessageAction",
            value: create(UserMessageActionSchema, {
              userMessage: create(UserMessageSchema, {
                text: activeText,
                messageId: randomUUID(),
              }),
            }),
          }
        : {
            case: "resumeAction",
            value: create(ResumeActionSchema, {}),
          },
    });
    const wireModelId = request.modelRecord?.requestModelId;
    if (typeof wireModelId !== "string" || !wireModelId) {
      throw errorWithCode("CURSOR_WIRE_MODEL_ID_REQUIRED");
    }
    const modelDetails = create(ModelDetailsSchema, {
      modelId: wireModelId,
      displayModelId: request.modelRecord.displayModelId ?? "",
      displayName: request.modelRecord.displayName ?? request.modelAlias,
      maxMode: request.modelRecord.maxMode === true,
    });
    const requestedModel = create(RequestedModelSchema, {
      modelId: wireModelId,
      maxMode: request.modelRecord.maxMode === true,
    });
    const runRequest = create(AgentRunRequestSchema, {
      conversationState,
      action,
      modelDetails,
      requestedModel,
      conversationId: this.run.id,
    });
    request.onModelBound?.(runRequest.modelDetails.modelId);
    return create(AgentClientMessageSchema, {
      message: { case: "runRequest", value: runRequest },
    });
  }

  #storeBlob(value) {
    const data = Buffer.from(value);
    if (data.length > this.maxBlobBytes) {
      throw errorWithCode("CURSOR_BLOB_TOO_LARGE");
    }
    const blobId = createHash("sha256").update(data).digest();
    const key = blobId.toString("hex");
    const previous = this.blobs.get(key);
    const nextBytes = this.blobBytes - (previous?.length ?? 0) + data.length;
    if (nextBytes > this.maxBlobStoreBytes) {
      throw errorWithCode("CURSOR_BLOB_STORE_TOO_LARGE");
    }
    this.blobs.set(key, data);
    this.blobBytes = nextBytes;
    return Uint8Array.from(blobId);
  }

  #startHeartbeat() {
    this.heartbeatTimer = setInterval(() => {
      if (this.terminated || this.transport?.closed) {
        return;
      }
      try {
        this.transport.write(create(AgentClientMessageSchema, {
          message: {
            case: "clientHeartbeat",
            value: create(ClientHeartbeatSchema, {}),
          },
        }));
      } catch {
        this.#fail("CURSOR_HEARTBEAT_FAILED");
      }
    }, this.heartbeatIntervalMs);
    this.heartbeatTimer.unref?.();
  }

  async #onServerMessage(message) {
    if (this.terminated) {
      return;
    }
    try {
      switch (message.message.case) {
        case "interactionUpdate":
          this.#handleInteraction(message.message.value);
          break;
        case "execServerMessage":
          this.#handleExec(message.message.value);
          break;
        case "kvServerMessage":
          this.#handleKv(message.message.value);
          break;
        case "conversationCheckpointUpdate":
          this.checkpoint = message.message.value;
          if (this.run?.state === "AWAITING_HERMES") {
            this.ledger.queueDetached(this.run.id, {
              kind: "checkpoint",
              byteCount: toBinary(
                ConversationStateStructureSchema,
                this.checkpoint,
              ).length,
            });
          }
          break;
        case "execServerControlMessage":
          throw errorWithCode("CURSOR_EXEC_ABORTED");
        case "interactionQuery":
          throw errorWithCode("CURSOR_INTERACTION_UNSUPPORTED");
        default:
          break;
      }
    } catch (error) {
      this.#fail(error?.code ?? "CURSOR_SERVER_MESSAGE_INVALID");
    }
  }

  #handleInteraction(update) {
    const updateCase = update.message.case;
    if (
      this.run?.state === "AWAITING_HERMES"
      && ["textDelta", "thinkingDelta", "turnEnded"].includes(updateCase)
    ) {
      return;
    }
    switch (updateCase) {
      case "textDelta":
        this.writer?.writeText(update.message.value.text);
        break;
      case "thinkingDelta":
        this.writer?.writeReasoning(update.message.value.text);
        break;
      case "turnEnded":
        this.sawTurnEnded = true;
        this.transport.expectClose(this.closeGraceMs);
        break;
      default:
        break;
    }
  }

  #handleExec(execMessage) {
    if (execMessage.message.case === "requestContextArgs") {
      const requestContext = create(RequestContextSchema, {
        rules: [],
        repositoryInfo: [],
        tools: buildMcpToolDefinitions(this.tools),
        gitRepos: [],
        projectLayouts: [],
        mcpInstructions: [],
        fileContents: {},
        customSubagents: [],
      });
      const result = create(RequestContextResultSchema, {
        result: {
          case: "success",
          value: create(RequestContextSuccessSchema, { requestContext }),
        },
      });
      this.#sendExec(execMessage, "requestContextResult", result);
      this.#recordDetachedControl();
      return;
    }
    if (this.run?.state === "AWAITING_HERMES") {
      this.onDetachedExec?.({
        execId: String(execMessage.execId),
        frameType: execMessage.message.case,
      });
      const parallel = mapExecToHermesTool(execMessage, this.tools);
      const encoded = parallel.kind === "unsupported"
        ? parallel.result
        : encodeHermesResult(parallel, {
          role: "tool",
          is_error: true,
          content: JSON.stringify({
            error: "Parallel Cursor exec rejected; retry after the active tool",
          }),
        });
      for (const execClientMessage of (
        Array.isArray(encoded) ? encoded : [encoded]
      )) {
        this.transport.write(create(AgentClientMessageSchema, {
          message: { case: "execClientMessage", value: execClientMessage },
        }));
      }
      this.#recordDetachedControl();
      return;
    }
    const mapped = mapExecToHermesTool(execMessage, this.tools);
    if (mapped.kind === "unsupported") {
      this.transport.write(create(AgentClientMessageSchema, {
        message: { case: "execClientMessage", value: mapped.result },
      }));
      return;
    }
    if (!this.writer) {
      throw errorWithCode("CURSOR_DOWNSTREAM_MISSING");
    }
    const pending = this.ledger.markToolPending(this.run.id, {
      toolName: mapped.toolName,
      cursorExecId: mapped.cursorExecId,
      cursorToolCallId: mapped.cursorToolCallId,
    });
    this.pendingDescriptors.set(pending.openAIToolCallId, mapped);
    this.transport.pauseIdle();
    this.writer.writeToolCall({
      id: pending.openAIToolCallId,
      name: mapped.toolName,
      arguments: JSON.stringify(mapped.arguments ?? {}),
    });
    this.writer.finish("tool_calls");
    this.writer = null;
    this.phase.resolve({
      status: "tool_pending",
      runId: this.run.id,
      openAIToolCallId: pending.openAIToolCallId,
      toolName: mapped.toolName,
    });
  }

  #sendExec(execMessage, messageCase, value) {
    this.transport.write(create(AgentClientMessageSchema, {
      message: {
        case: "execClientMessage",
        value: {
          id: execMessage.id,
          execId: execMessage.execId,
          message: { case: messageCase, value },
        },
      },
    }));
  }

  #recordDetachedControl() {
    if (this.run?.state === "AWAITING_HERMES") {
      this.ledger.queueDetached(this.run.id, {
        kind: "control",
        byteCount: 0,
      });
    }
  }

  #handleKv(kvMessage) {
    const messageCase = kvMessage.message.case;
    if (messageCase === "getBlobArgs") {
      const key = Buffer.from(kvMessage.message.value.blobId).toString("hex");
      const blobData = this.blobs.get(key);
      const result = create(KvClientMessageSchema, {
        id: kvMessage.id,
        message: {
          case: "getBlobResult",
          value: blobData ? { blobData } : {},
        },
      });
      this.transport.write(create(AgentClientMessageSchema, {
        message: { case: "kvClientMessage", value: result },
      }));
      this.#recordDetachedControl();
      return;
    }
    if (messageCase === "setBlobArgs") {
      let value = {};
      try {
        const data = Buffer.from(kvMessage.message.value.blobData);
        if (data.length > this.maxBlobBytes) {
          throw errorWithCode("CURSOR_BLOB_TOO_LARGE");
        }
        const key = Buffer.from(
          kvMessage.message.value.blobId,
        ).toString("hex");
        const previous = this.blobs.get(key);
        const nextBytes = (
          this.blobBytes - (previous?.length ?? 0) + data.length
        );
        if (nextBytes > this.maxBlobStoreBytes) {
          throw errorWithCode("CURSOR_BLOB_STORE_TOO_LARGE");
        }
        this.blobs.set(key, data);
        this.blobBytes = nextBytes;
      } catch (error) {
        value = { error: { message: error?.code ?? "CURSOR_BLOB_REJECTED" } };
      }
      const result = create(KvClientMessageSchema, {
        id: kvMessage.id,
        message: { case: "setBlobResult", value },
      });
      this.transport.write(create(AgentClientMessageSchema, {
        message: { case: "kvClientMessage", value: result },
      }));
      this.#recordDetachedControl();
    }
  }

  #onTransportEnd() {
    if (this.terminated) {
      return;
    }
    if (!this.sawTurnEnded) {
      this.#fail("CURSOR_STREAM_INCOMPLETE");
      return;
    }
    if (this.run?.state === "AWAITING_HERMES") {
      this.#fail("CURSOR_STREAM_ENDED_DURING_TOOL");
      return;
    }
    if (!this.writer?.hasVisibleOutput) {
      this.#fail("CURSOR_EMPTY_RESPONSE");
      return;
    }
    clearInterval(this.heartbeatTimer);
    this.heartbeatTimer = null;
    this.writer.finish("stop");
    this.ledger.complete(this.run.id);
    this.terminated = true;
    this.phase.resolve({ status: "complete", stopReason: "stop" });
  }

  #fail(code) {
    if (this.terminated) {
      return;
    }
    this.terminated = true;
    clearInterval(this.heartbeatTimer);
    this.heartbeatTimer = null;
    const error = errorWithCode(code);
    this.onFailure?.(code);
    this.writer?.failBeforeHeaders(code, 502);
    this.writer = null;
    if (this.run) {
      this.ledger.fail(this.run.id, code);
    } else {
      this.transport?.destroy();
    }
    this.phase?.reject(error);
  }
}


class CursorBridgeError extends Error {
  constructor(code, status = 400) {
    super(code);
    this.name = "CursorBridgeError";
    this.code = code;
    this.status = status;
  }
}


function localKeyMatches(header, expected) {
  if (typeof header !== "string" || !header.startsWith("Bearer ")) {
    return false;
  }
  const actual = Buffer.from(header.slice("Bearer ".length), "utf8");
  const wanted = Buffer.from(expected, "utf8");
  return actual.length === wanted.length && timingSafeEqual(actual, wanted);
}


function continuationFrom(messages) {
  const toolIndex = messages.length - 1;
  const toolMessage = messages[toolIndex];
  if (toolMessage?.role !== "tool" || !toolMessage.tool_call_id) {
    return undefined;
  }
  for (let index = toolIndex - 1; index >= 0; index -= 1) {
    const assistant = messages[index];
    if (assistant?.role !== "assistant") {
      continue;
    }
    const toolCall = assistant.tool_calls?.find(
      (item) => item?.id === toolMessage.tool_call_id,
    );
    if (toolCall) {
      return {
        assistantIndex: index,
        toolCall,
        toolMessage,
      };
    }
  }
  throw new CursorBridgeError("CURSOR_TOOL_HISTORY_INVALID", 409);
}


export class CursorBridgeServer {
  constructor({
    host = "127.0.0.1",
    port = 0,
    localKey,
    build,
    catalog,
    client,
    ledger,
    diagnostics,
    maxBodyBytes = 1024 * 1024,
    sessionOptions = {},
    pendingTtlMs = 900_000,
  }) {
    this.host = host;
    this.port = port;
    this.localKey = localKey;
    this.build = build;
    this.catalog = catalog;
    this.client = client;
    this.ledger = ledger;
    this.diagnostics = diagnostics;
    this.maxBodyBytes = maxBodyBytes;
    this.sessionOptions = sessionOptions;
    this.pendingTtlMs = pendingTtlMs;
    this.httpServer = null;
    this.url = null;
    this.pending = new Map();
    this.activeSessions = new Set();
  }

  async listen() {
    if (!["127.0.0.1", "::1", "localhost"].includes(this.host)) {
      throw new CursorBridgeError("CURSOR_BIND_NOT_LOOPBACK");
    }
    if (typeof this.localKey !== "string" || !this.localKey) {
      throw new CursorBridgeError("CURSOR_LOCAL_KEY_REQUIRED");
    }
    if (
      typeof this.build !== "string"
      || !/^sha256:[a-f0-9]{64}$/.test(this.build)
    ) {
      throw new CursorBridgeError("CURSOR_BUILD_ID_INVALID");
    }
    if (this.httpServer) {
      throw new CursorBridgeError("CURSOR_SERVER_ALREADY_LISTENING");
    }
    await this.catalog.refresh();
    const server = http.createServer((request, response) => {
      void this.#route(request, response);
    });
    server.on("clientError", (_error, socket) => {
      if (socket.writable) {
        socket.end("HTTP/1.1 400 Bad Request\r\nConnection: close\r\n\r\n");
      }
    });
    await new Promise((resolve, reject) => {
      const onError = (error) => {
        server.off("listening", onListening);
        reject(error);
      };
      const onListening = () => {
        server.off("error", onError);
        resolve();
      };
      server.once("error", onError);
      server.once("listening", onListening);
      server.listen(this.port, this.host);
    });
    this.httpServer = server;
    const address = server.address();
    const urlHost = this.host === "::1" ? "[::1]" : this.host;
    this.url = `http://${urlHost}:${address.port}`;
    this.diagnostics?.emit("server_started", { state: "healthy" });
    return this;
  }

  async close() {
    for (const session of this.activeSessions) {
      session.abort("CURSOR_BRIDGE_SHUTDOWN");
    }
    this.activeSessions.clear();
    this.pending.clear();
    const server = this.httpServer;
    this.httpServer = null;
    this.url = null;
    if (!server) {
      return;
    }
    server.closeAllConnections?.();
    await new Promise((resolve) => server.close(resolve));
  }

  async #route(request, response) {
    try {
      const url = new URL(request.url, "http://loopback.invalid");
      if (!localKeyMatches(request.headers.authorization, this.localKey)) {
        throw new CursorBridgeError("CURSOR_LOCAL_AUTH_FAILED", 401);
      }
      if (request.method === "GET" && url.pathname === "/health") {
        this.#json(response, 200, {
          service: "hermes-cursor-direct",
          protocol_version: BRIDGE_PROTOCOL_VERSION,
          build: this.build,
          status: "healthy",
        });
        return;
      }
      if (request.method === "GET" && url.pathname === "/v1/models") {
        await this.catalog.refresh();
        this.#json(response, 200, {
          object: "list",
          data: this.catalog.listOpenAIModels(),
        });
        return;
      }
      if (
        request.method === "POST"
        && url.pathname === "/v1/chat/completions"
      ) {
        const body = await this.#readJson(request);
        await this.#chat(request, response, body);
        return;
      }
      throw new CursorBridgeError("CURSOR_ROUTE_NOT_FOUND", 404);
    } catch (error) {
      if (response.writableEnded) {
        return;
      }
      const code = (
        typeof error?.code === "string"
        ? error.code
        : "CURSOR_BRIDGE_ERROR"
      );
      const status = Number.isInteger(error?.status) ? error.status : 502;
      if (response.headersSent) {
        response.end();
      } else {
        this.#jsonError(response, status, code);
      }
      this.diagnostics?.emit("request_failed", { error_code: code });
    }
  }

  async #readJson(request) {
    const contentLength = Number(request.headers["content-length"] ?? 0);
    if (
      (Number.isFinite(contentLength) && contentLength > this.maxBodyBytes)
      || contentLength < 0
    ) {
      request.resume();
      throw new CursorBridgeError("CURSOR_REQUEST_TOO_LARGE", 413);
    }
    const chunks = [];
    let byteCount = 0;
    await new Promise((resolve, reject) => {
      let settled = false;
      request.on("data", (chunk) => {
        if (settled) {
          return;
        }
        byteCount += chunk.length;
        if (byteCount > this.maxBodyBytes) {
          settled = true;
          request.resume();
          reject(new CursorBridgeError("CURSOR_REQUEST_TOO_LARGE", 413));
          return;
        }
        chunks.push(chunk);
      });
      request.once("end", () => {
        if (!settled) {
          settled = true;
          resolve();
        }
      });
      request.once("error", () => {
        if (!settled) {
          settled = true;
          reject(new CursorBridgeError("CURSOR_REQUEST_READ_FAILED"));
        }
      });
      request.once("aborted", () => {
        if (!settled) {
          settled = true;
          reject(new CursorBridgeError("CURSOR_REQUEST_ABORTED"));
        }
      });
    });
    try {
      return JSON.parse(Buffer.concat(chunks, byteCount).toString("utf8"));
    } catch {
      throw new CursorBridgeError("CURSOR_REQUEST_JSON_INVALID");
    }
  }

  #streamWriter(response, modelAlias, correlationId) {
    return new OpenAIStreamWriter(response, {
      completionId: `chatcmpl-cursor-${randomUUID()}`,
      model: modelAlias,
      onEvent: (event, fields) => {
        this.diagnostics?.emit(event, {
          correlation_id: correlationId,
          model_alias: modelAlias,
          ...fields,
        });
      },
    });
  }

  async #chat(request, response, body) {
    if (body?.stream !== true) {
      throw new CursorBridgeError("CURSOR_STREAM_REQUIRED");
    }
    if (typeof body.model !== "string" || !body.model) {
      throw new CursorBridgeError("CURSOR_MODEL_REQUIRED");
    }
    if (!Array.isArray(body.messages) || body.messages.length === 0) {
      throw new CursorBridgeError("CURSOR_MESSAGES_REQUIRED");
    }
    if (body.tools !== undefined && !Array.isArray(body.tools)) {
      throw new CursorBridgeError("CURSOR_TOOLS_INVALID");
    }
    this.#sweepPending();
    const continuation = continuationFrom(body.messages);
    let correlationId = randomUUID();
    if (continuation) {
      const pending = this.pending.get(continuation.toolMessage.tool_call_id);
      if (pending?.correlationId) {
        correlationId = pending.correlationId;
      }
      const streamWriter = this.#streamWriter(
        response,
        body.model,
        correlationId,
      );
      await this.#resumeChat(body, continuation, streamWriter);
      return;
    }

    const modelRecord = await this.catalog.resolve(body.model);
    const streamWriter = this.#streamWriter(response, body.model, correlationId);
    this.diagnostics?.emit("model_selected", {
      correlation_id: correlationId,
      model_alias: body.model,
      catalog_generation: this.catalog.generation,
    });
    const historyFingerprint = fingerprintHistory(body.messages);
    const hermesSessionId = (
      typeof body.hermes_session_id === "string"
      && body.hermes_session_id
    ) || (
      typeof request.headers["x-hermes-session-id"] === "string"
      && request.headers["x-hermes-session-id"]
    ) || `hermes-${randomUUID()}`;
    const session = new CursorRunSession({
      client: this.client,
      ledger: this.ledger,
      ...this.sessionOptions,
      onFailure: (code) => {
        this.diagnostics?.emit("session_failed", {
          correlation_id: correlationId,
          model_alias: body.model,
          error_code: code,
        });
      },
      onDetachedExec: ({ execId, frameType }) => {
        this.diagnostics?.emit("detached_exec_received", {
          correlation_id: correlationId,
          model_alias: body.model,
          exec_id: execId,
          frame_type: frameType,
        });
      },
    });
    this.activeSessions.add(session);
    try {
      const phase = await session.start({
        writer: streamWriter,
        modelAlias: body.model,
        modelRecord,
        onModelBound: (wireModelId) => {
          this.diagnostics?.emit("model_bound", {
            correlation_id: correlationId,
            model_alias: body.model,
            model_binding_sha256: modelBindingSha256(
              body.model,
              wireModelId,
            ),
          });
        },
        hermesSessionId,
        historyFingerprint,
        messages: body.messages,
        tools: body.tools ?? [],
      });
      if (phase.status === "tool_pending") {
        this.diagnostics?.emit("tool_requested", {
          correlation_id: correlationId,
          model_alias: body.model,
          tool_name: phase.toolName,
        });
        this.#storePending(phase, {
          session,
          hermesSessionId,
          modelAlias: body.model,
          correlationId,
          ledgerHistoryFingerprint: historyFingerprint,
          validationFingerprint: historyFingerprint,
        });
      } else {
        this.activeSessions.delete(session);
      }
    } catch (error) {
      this.activeSessions.delete(session);
      streamWriter.failBeforeHeaders(
        error?.code ?? "CURSOR_RUN_FAILED",
        502,
      );
    }
  }

  async #resumeChat(body, continuation, streamWriter) {
    const openAIToolCallId = continuation.toolMessage.tool_call_id;
    const pending = this.pending.get(openAIToolCallId);
    if (!pending) {
      throw new CursorBridgeError("CURSOR_PENDING_RESULT_UNKNOWN", 409);
    }
    if (pending.modelAlias !== body.model) {
      throw new CursorBridgeError("CURSOR_PENDING_RESULT_MISMATCH", 409);
    }
    if (
      body.hermes_session_id !== undefined
      && body.hermes_session_id !== pending.hermesSessionId
    ) {
      throw new CursorBridgeError("CURSOR_PENDING_RESULT_MISMATCH", 409);
    }
    if (
      continuation.toolCall.function?.name !== pending.toolName
      || fingerprintHistory(
        body.messages.slice(0, continuation.assistantIndex),
      ) !== pending.validationFingerprint
    ) {
      throw new CursorBridgeError("CURSOR_PENDING_RESULT_MISMATCH", 409);
    }
    if (pending.inFlight) {
      throw new CursorBridgeError(
        "CURSOR_PENDING_RESULT_IN_PROGRESS",
        503,
      );
    }
    pending.inFlight = true;
    pending.expiresAt = Number.POSITIVE_INFINITY;
    this.diagnostics?.emit("tool_result_received", {
      correlation_id: pending.correlationId,
      model_alias: pending.modelAlias,
      tool_name: pending.toolName,
    });
    try {
      const phase = await pending.session.resume({
        writer: streamWriter,
        openAIToolCallId,
        toolName: pending.toolName,
        toolMessage: continuation.toolMessage,
        hermesSessionId: pending.hermesSessionId,
        modelAlias: pending.modelAlias,
        historyFingerprint: pending.ledgerHistoryFingerprint,
      });
      this.pending.delete(openAIToolCallId);
      if (phase.status === "tool_pending") {
        this.diagnostics?.emit("tool_requested", {
          correlation_id: pending.correlationId,
          model_alias: pending.modelAlias,
          tool_name: phase.toolName,
        });
        this.#storePending(phase, {
          session: pending.session,
          hermesSessionId: pending.hermesSessionId,
          modelAlias: pending.modelAlias,
          correlationId: pending.correlationId,
          ledgerHistoryFingerprint: pending.ledgerHistoryFingerprint,
          validationFingerprint: fingerprintHistory(body.messages),
        });
      } else {
        this.activeSessions.delete(pending.session);
      }
    } catch (error) {
      pending.inFlight = false;
      pending.expiresAt = Date.now() + this.pendingTtlMs;
      this.activeSessions.delete(pending.session);
      streamWriter.failBeforeHeaders(
        error?.code ?? "CURSOR_RUN_FAILED",
        502,
      );
    }
  }

  #storePending(phase, metadata) {
    this.pending.set(phase.openAIToolCallId, {
      ...metadata,
      toolName: phase.toolName,
      expiresAt: Date.now() + this.pendingTtlMs,
    });
  }

  #sweepPending() {
    const now = Date.now();
    for (const [toolCallId, pending] of this.pending) {
      if (now > pending.expiresAt) {
        this.pending.delete(toolCallId);
        pending.session.abort("CURSOR_PENDING_RESULT_EXPIRED");
        this.activeSessions.delete(pending.session);
      }
    }
    this.ledger.sweepExpired();
  }

  #json(response, status, body) {
    const encoded = Buffer.from(JSON.stringify(body), "utf8");
    response.statusCode = status;
    response.setHeader("content-type", "application/json; charset=utf-8");
    response.setHeader("content-length", String(encoded.length));
    response.setHeader("cache-control", "no-store");
    response.end(encoded);
  }

  #jsonError(response, status, code) {
    this.#json(response, status, {
      error: {
        message: code,
        type: "cursor_direct_error",
        code,
      },
    });
  }
}


function parseMainArgs(argv) {
  const values = new Map();
  const allowed = new Set([
    "--host",
    "--port",
    "--local-key-file",
    "--cursor-credential-file",
    "--cursor-api-key-file",
    "--cursor-access-token-file",
    "--cursor-refresh-token-file",
    "--diagnostics-file",
  ]);
  for (let index = 0; index < argv.length; index += 2) {
    const name = argv[index];
    const value = argv[index + 1];
    if (!allowed.has(name) || typeof value !== "string" || !value) {
      throw new CursorBridgeError("CURSOR_ARGUMENT_INVALID");
    }
    if (values.has(name)) {
      throw new CursorBridgeError("CURSOR_ARGUMENT_DUPLICATE");
    }
    values.set(name, value);
  }
  const port = Number(values.get("--port") ?? 8764);
  if (!Number.isInteger(port) || port < 0 || port > 65_535) {
    throw new CursorBridgeError("CURSOR_PORT_INVALID");
  }
  const localKeyFile = values.get("--local-key-file");
  const credentialFile = values.get("--cursor-credential-file");
  const apiKeyFile = values.get("--cursor-api-key-file");
  const accessTokenFile = values.get("--cursor-access-token-file");
  const refreshTokenFile = values.get("--cursor-refresh-token-file");
  const credentialSources = [
    credentialFile,
    apiKeyFile,
    accessTokenFile,
  ].filter(Boolean);
  if (!localKeyFile || credentialSources.length === 0) {
    throw new CursorBridgeError("CURSOR_ARGUMENT_REQUIRED");
  }
  if (
    credentialSources.length !== 1
    || (refreshTokenFile && !accessTokenFile)
  ) {
    throw new CursorBridgeError("CURSOR_ARGUMENT_CONFLICT");
  }
  return {
    host: values.get("--host") ?? "127.0.0.1",
    port,
    localKeyFile,
    credentialFile,
    apiKeyFile,
    accessTokenFile,
    refreshTokenFile,
    diagnosticsFile: values.get("--diagnostics-file"),
  };
}


export async function main(
  argv = process.argv.slice(2),
  dependencies = {},
) {
  const config = parseMainArgs(argv);
  const localKey = await loadLocalKey(config.localKeyFile);
  let credential = await loadCredential({
    credentialFile: config.credentialFile,
    apiKeyFile: config.apiKeyFile,
    accessTokenFile: config.accessTokenFile,
    refreshTokenFile: config.refreshTokenFile,
  });
  const diagnosticFile = config.diagnosticsFile
    ? await openDiagnosticFile(config.diagnosticsFile)
    : null;
  const diagnostics = dependencies.diagnostics ?? new DiagnosticSink({
    write: diagnosticFile
      ? (value) => diagnosticFile.write(value)
      : (value) => process.stderr.write(value),
  });
  const getAccessToken = async () => {
    if (
      credential.refresh
      && isTokenExpiringSoon(credential.access)
    ) {
      credential = await refreshCursorCredential(credential);
    }
    return credential.access;
  };
  const client = dependencies.client ?? new CursorConnectClient({
    authority: dependencies.authority ?? "https://api2.cursor.sh",
    getAccessToken,
    clientVersion: "cli-2026.01.09-231024f",
    discoveryClientVersion: "cli-2026.02.13-41ac335",
  });
  const catalog = dependencies.catalog ?? new CursorModelCatalog({ client });
  const ledger = dependencies.ledger ?? new PendingRunLedger();
  const bundlePath = dependencies.bundlePath ?? process.argv[1];
  const build = dependencies.build ?? await computeFileSha256(bundlePath);
  const server = new CursorBridgeServer({
    host: config.host,
    port: config.port,
    localKey,
    build,
    catalog,
    client,
    ledger,
    diagnostics,
  });
  try {
    await server.listen();
  } catch (error) {
    await diagnosticFile?.close();
    throw error;
  }
  return {
    server,
    config,
    async close() {
      await server.close();
      await diagnosticFile?.close();
    },
  };
}


const invokedPath = process.argv[1]
  ? pathToFileURL(resolve(process.argv[1])).href
  : "";
if (invokedPath === import.meta.url) {
  main().then((runtime) => {
    let closing = false;
    const close = async () => {
      if (closing) {
        return;
      }
      closing = true;
      await runtime.close();
    };
    process.once("SIGINT", () => {
      void close();
    });
    process.once("SIGTERM", () => {
      void close();
    });
  }).catch((error) => {
    const code = (
      typeof error?.code === "string"
      && /^[A-Z][A-Z0-9_]{0,63}$/.test(error.code)
    ) ? error.code : "CURSOR_BRIDGE_START_FAILED";
    const fatal = {
      event: "fatal",
      error_code: code,
    };
    const upstreamHttpErrors = new Set([
      "CURSOR_CONNECT_HTTP_ERROR",
      "CURSOR_TOKEN_REFRESH_FAILED",
      "CURSOR_AUTH_POLL_FAILED",
    ]);
    if (
      upstreamHttpErrors.has(code)
      && Number.isInteger(error?.status)
    ) {
      fatal.http_status = error.status;
    }
    process.stderr.write(`${JSON.stringify(fatal)}\n`);
    process.exitCode = 1;
  });
}
