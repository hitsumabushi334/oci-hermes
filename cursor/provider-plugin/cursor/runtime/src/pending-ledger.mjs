import { createHash, randomBytes } from "node:crypto";

const TERMINAL_STATES = new Set(["ENDED", "FAILED"]);
const DETACHED_KINDS = new Set(["heartbeat", "checkpoint", "control"]);


class PendingRunError extends Error {
  constructor(code, message) {
    super(message);
    this.name = "PendingRunError";
    this.code = code;
  }
}


function canonicalize(value, seen = new Set()) {
  if (
    value === null
    || typeof value === "string"
    || typeof value === "boolean"
    || (typeof value === "number" && Number.isFinite(value))
  ) {
    return value;
  }
  if (Array.isArray(value)) {
    if (seen.has(value)) {
      throw new TypeError("history contains a cycle");
    }
    seen.add(value);
    const result = value.map((item) => canonicalize(item, seen));
    seen.delete(value);
    return result;
  }
  if (value && Object.getPrototypeOf(value) === Object.prototype) {
    if (seen.has(value)) {
      throw new TypeError("history contains a cycle");
    }
    seen.add(value);
    const result = {};
    for (const key of Object.keys(value).sort()) {
      if (value[key] === undefined) {
        throw new TypeError("history contains undefined");
      }
      result[key] = canonicalize(value[key], seen);
    }
    seen.delete(value);
    return result;
  }
  throw new TypeError("history contains a non-JSON value");
}


export function fingerprintHistory(history) {
  const canonical = JSON.stringify(canonicalize(history));
  return createHash("sha256").update(canonical).digest("hex");
}


export class PendingRunLedger {
  constructor({
    now = Date.now,
    toolTtlMs = 900_000,
    maxRuns = 16,
    maxDetachedBytes = 64 * 1024,
    randomBytes: randomBytesImpl = randomBytes,
  } = {}) {
    this.now = now;
    this.toolTtlMs = toolTtlMs;
    this.maxRuns = maxRuns;
    this.maxDetachedBytes = maxDetachedBytes;
    this.randomBytes = randomBytesImpl;
    this.runs = new Map();
    this.pendingByToolCall = new Map();
  }

  create({
    hermesSessionId,
    modelAlias,
    historyFingerprint,
    history,
    cursorStream,
    response,
  }) {
    if (this.runs.size >= this.maxRuns) {
      throw new PendingRunError(
        "CURSOR_RUN_CAPACITY_EXCEEDED",
        "run capacity exceeded",
      );
    }
    const run = {
      id: this.#opaqueId("run_cursor_"),
      hermesSessionId,
      modelAlias,
      historyFingerprint: (
        historyFingerprint ?? fingerprintHistory(history)
      ),
      cursorStream,
      response: null,
      state: "RUNNING",
      createdAt: this.now(),
      updatedAt: this.now(),
      idlePaused: false,
      pending: null,
      detachedBytes: 0,
      detachedQueue: [],
      errorCode: null,
    };
    this.runs.set(run.id, run);
    if (response) {
      this.attachResponse(run.id, response);
    }
    return run;
  }

  markToolPending(runId, {
    toolName,
    cursorExecId,
    cursorToolCallId,
  }) {
    const run = this.#requireRun(runId);
    if (run.state === "RUNNING_RESUMED" && run.pending?.claimed) {
      this.pendingByToolCall.delete(run.pending.openAIToolCallId);
      run.pending = null;
    }
    if (!["RUNNING", "RUNNING_RESUMED"].includes(run.state) || run.pending) {
      throw new PendingRunError(
        "CURSOR_RUN_STATE_INVALID",
        "run cannot wait for a tool result",
      );
    }
    run.state = "TOOL_PENDING";
    const pending = {
      openAIToolCallId: this.#opaqueId("call_cursor_"),
      toolName,
      cursorExecId,
      cursorToolCallId,
      expectedRole: "tool",
      expiresAt: this.now() + this.toolTtlMs,
      claimed: false,
    };
    run.pending = pending;
    run.state = "AWAITING_HERMES";
    run.idlePaused = true;
    run.updatedAt = this.now();
    this.pendingByToolCall.set(pending.openAIToolCallId, run);
    return pending;
  }

  claimResult({
    openAIToolCallId,
    hermesSessionId,
    modelAlias,
    historyFingerprint,
    toolName,
    role,
  }) {
    const run = this.pendingByToolCall.get(openAIToolCallId);
    if (!run) {
      throw new PendingRunError(
        "CURSOR_PENDING_RESULT_UNKNOWN",
        "unknown pending result",
      );
    }
    const pending = run.pending;
    if (pending.claimed) {
      throw new PendingRunError(
        "CURSOR_PENDING_RESULT_ALREADY_CLAIMED",
        "pending result already claimed",
      );
    }
    if (this.now() > pending.expiresAt) {
      this.#terminate(run, "FAILED", "CURSOR_PENDING_RESULT_EXPIRED", true);
      throw new PendingRunError(
        "CURSOR_PENDING_RESULT_EXPIRED",
        "pending result expired",
      );
    }
    const matches = (
      run.state === "AWAITING_HERMES"
      && run.hermesSessionId === hermesSessionId
      && run.modelAlias === modelAlias
      && run.historyFingerprint === historyFingerprint
      && pending.toolName === toolName
      && pending.expectedRole === role
    );
    if (!matches) {
      throw new PendingRunError(
        "CURSOR_PENDING_RESULT_MISMATCH",
        "pending result mismatch",
      );
    }

    pending.claimed = true;
    run.state = "RUNNING_RESUMED";
    run.idlePaused = false;
    run.updatedAt = this.now();
    return { run, pending };
  }

  attachResponse(runId, response) {
    const run = this.#requireRun(runId);
    run.response = response;
    response.once?.("close", () => {
      run.response = null;
      if (TERMINAL_STATES.has(run.state)) {
        return;
      }
      if (run.state !== "AWAITING_HERMES") {
        this.fail(run.id, "CURSOR_DOWNSTREAM_DISCONNECTED");
      }
    });
    return run;
  }

  queueDetached(runId, item) {
    const run = this.#requireRun(runId);
    if (run.state !== "AWAITING_HERMES") {
      throw new PendingRunError(
        "CURSOR_RUN_STATE_INVALID",
        "run is not detached for a tool result",
      );
    }
    if (!DETACHED_KINDS.has(item.kind)) {
      this.#terminate(run, "FAILED", "CURSOR_DETACHED_MODEL_OUTPUT", true);
      throw new PendingRunError(
        "CURSOR_DETACHED_MODEL_OUTPUT",
        "detached model output is forbidden",
      );
    }
    if (!Number.isSafeInteger(item.byteCount) || item.byteCount < 0) {
      throw new PendingRunError(
        "CURSOR_DETACHED_SIZE_INVALID",
        "detached byte count is invalid",
      );
    }
    if (run.detachedBytes + item.byteCount > this.maxDetachedBytes) {
      this.#terminate(run, "FAILED", "CURSOR_DETACHED_QUEUE_TOO_LARGE", true);
      throw new PendingRunError(
        "CURSOR_DETACHED_QUEUE_TOO_LARGE",
        "detached queue is too large",
      );
    }
    run.detachedBytes += item.byteCount;
    run.detachedQueue.push(item);
  }

  drainDetached(runId) {
    const run = this.#requireRun(runId);
    const items = run.detachedQueue;
    run.detachedQueue = [];
    run.detachedBytes = 0;
    return items;
  }

  complete(runId) {
    const run = this.#requireRun(runId);
    if (!["RUNNING", "RUNNING_RESUMED"].includes(run.state)) {
      throw new PendingRunError(
        "CURSOR_RUN_STATE_INVALID",
        "run cannot complete in its current state",
      );
    }
    return this.#terminate(run, "ENDED", null, false);
  }

  fail(runId, errorCode = "CURSOR_RUN_FAILED") {
    const run = this.runs.get(runId);
    if (!run) {
      return undefined;
    }
    return this.#terminate(run, "FAILED", errorCode, true);
  }

  sweepExpired() {
    const failed = [];
    for (const run of [...this.runs.values()]) {
      if (
        run.state === "AWAITING_HERMES"
        && run.pending
        && this.now() > run.pending.expiresAt
      ) {
        this.#terminate(
          run,
          "FAILED",
          "CURSOR_PENDING_RESULT_EXPIRED",
          true,
        );
        failed.push(run.id);
      }
    }
    return failed;
  }

  #opaqueId(prefix) {
    return `${prefix}${this.randomBytes(24).toString("base64url")}`;
  }

  #requireRun(runId) {
    const run = this.runs.get(runId);
    if (!run) {
      throw new PendingRunError("CURSOR_RUN_NOT_FOUND", "run not found");
    }
    return run;
  }

  #terminate(run, state, errorCode, destroyStream) {
    run.state = state;
    run.errorCode = errorCode;
    run.idlePaused = false;
    run.updatedAt = this.now();
    if (run.pending) {
      this.pendingByToolCall.delete(run.pending.openAIToolCallId);
    }
    this.runs.delete(run.id);
    if (destroyStream) {
      if (typeof run.cursorStream?.destroy === "function") {
        run.cursorStream.destroy();
      } else {
        run.cursorStream?.close?.();
      }
    }
    return run;
  }
}
