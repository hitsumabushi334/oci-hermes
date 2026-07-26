import { createHash, randomUUID } from "node:crypto";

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
  buildMcpToolDefinitions,
  encodeHermesResult,
  mapExecToHermesTool,
} from "./tool-bridge.mjs";

export const BRIDGE_PROTOCOL_VERSION = 1;

export { CursorConnectClient } from "./connect-client.mjs";
export { CursorModelCatalog } from "./model-catalog.mjs";
export { OpenAIStreamWriter } from "./openai-sse.mjs";
export {
  fingerprintHistory,
  PendingRunLedger,
} from "./pending-ledger.mjs";
export {
  buildMcpToolDefinitions,
  encodeHermesResult,
  mapExecToHermesTool,
} from "./tool-bridge.mjs";
export {
  generateCursorAuthParams,
  isTokenExpiringSoon,
  loadCredential,
  loginCursorToFile,
  persistCredential,
  pollCursorAuth,
  refreshCursorCredential,
} from "./auth.mjs";
export { DiagnosticSink } from "./diagnostics.mjs";
export {
  ConnectEnvelopeDecoder,
  encodeConnectEnvelope,
} from "./connect-framing.mjs";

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
  }) {
    this.client = client;
    this.ledger = ledger;
    this.heartbeatIntervalMs = heartbeatIntervalMs;
    this.closeGraceMs = closeGraceMs;
    this.firstEventTimeoutMs = firstEventTimeoutMs;
    this.idleTimeoutMs = idleTimeoutMs;
    this.maxBlobBytes = maxBlobBytes;
    this.maxBlobStoreBytes = maxBlobStoreBytes;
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
      throw errorWithCode("CURSOR_DETACHED_MODEL_OUTPUT");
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
      throw errorWithCode("CURSOR_DETACHED_MODEL_OUTPUT");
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


export async function main() {
  throw new Error("cursor direct bridge is not initialized");
}
