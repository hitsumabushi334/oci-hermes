import assert from "node:assert/strict";
import { EventEmitter } from "node:events";
import test from "node:test";

import {
  fingerprintHistory,
  PendingRunLedger,
} from "../dist/cursor-direct-bridge.mjs";


function fakeCursorStream() {
  return {
    destroyed: false,
    destroy() {
      this.destroyed = true;
    },
  };
}


function createPendingRun(ledger, overrides = {}) {
  const cursorStream = fakeCursorStream();
  const run = ledger.create({
    hermesSessionId: "session-1",
    modelAlias: "cursor-model-composer-2-5@1",
    historyFingerprint: "history-a",
    cursorStream,
    ...overrides,
  });
  const pending = ledger.markToolPending(run.id, {
    toolName: "read_file",
    cursorExecId: "7",
    cursorToolCallId: "cursor-call",
  });
  return { cursorStream, pending, run };
}


function validClaim(pending, overrides = {}) {
  return {
    openAIToolCallId: pending.openAIToolCallId,
    hermesSessionId: "session-1",
    modelAlias: "cursor-model-composer-2-5@1",
    historyFingerprint: "history-a",
    toolName: "read_file",
    role: "tool",
    ...overrides,
  };
}


test("claims a fully correlated Hermes tool result exactly once", () => {
  let now = 1_000;
  const ledger = new PendingRunLedger({
    now: () => now,
    toolTtlMs: 30_000,
    maxRuns: 2,
  });
  const { pending, run } = createPendingRun(ledger);

  assert.match(pending.openAIToolCallId, /^call_cursor_[A-Za-z0-9_-]+$/);
  const claimed = ledger.claimResult(validClaim(pending));

  assert.equal(claimed.run.id, run.id);
  assert.equal(claimed.run.state, "RUNNING_RESUMED");
  assert.throws(
    () => ledger.claimResult(validClaim(pending)),
    /already claimed/,
  );
});


test("checks every correlation field before mutating pending state", () => {
  const ledger = new PendingRunLedger({
    now: () => 1_000,
    toolTtlMs: 30_000,
    maxRuns: 2,
  });
  const { pending, run } = createPendingRun(ledger);
  const mismatches = [
    { hermesSessionId: "session-other" },
    { modelAlias: "cursor-model-other@1" },
    { historyFingerprint: "history-other" },
    { toolName: "terminal" },
    { role: "assistant" },
  ];

  for (const mismatch of mismatches) {
    assert.throws(
      () => ledger.claimResult(validClaim(pending, mismatch)),
      /pending result mismatch/,
    );
    assert.equal(run.state, "AWAITING_HERMES");
    assert.equal(pending.claimed, false);
  }

  assert.equal(ledger.claimResult(validClaim(pending)).run.id, run.id);
});


test("expires a pending tool without replaying it", () => {
  let now = 1_000;
  const ledger = new PendingRunLedger({
    now: () => now,
    toolTtlMs: 100,
    maxRuns: 2,
  });
  const { cursorStream, pending, run } = createPendingRun(ledger);
  now = 1_101;

  assert.throws(
    () => ledger.claimResult(validClaim(pending)),
    /pending result expired/,
  );
  assert.equal(run.state, "FAILED");
  assert.equal(cursorStream.destroyed, true);
  assert.throws(
    () => ledger.claimResult(validClaim(pending)),
    /pending result expired|unknown pending result/,
  );
});


test("bounds active capacity and releases terminal runs", () => {
  const ledger = new PendingRunLedger({
    now: () => 1_000,
    toolTtlMs: 100,
    maxRuns: 2,
  });
  const first = ledger.create({
    hermesSessionId: "s1",
    modelAlias: "m",
    historyFingerprint: "h1",
    cursorStream: fakeCursorStream(),
  });
  ledger.create({
    hermesSessionId: "s2",
    modelAlias: "m",
    historyFingerprint: "h2",
    cursorStream: fakeCursorStream(),
  });

  assert.throws(
    () => ledger.create({
      hermesSessionId: "s3",
      modelAlias: "m",
      historyFingerprint: "h3",
      cursorStream: fakeCursorStream(),
    }),
    /run capacity exceeded/,
  );

  ledger.complete(first.id);
  const replacement = ledger.create({
    hermesSessionId: "s3",
    modelAlias: "m",
    historyFingerprint: "h3",
    cursorStream: fakeCursorStream(),
  });
  assert.equal(replacement.state, "RUNNING");
});


test("fails a running request on downstream disconnect but preserves a tool wait", () => {
  const ledger = new PendingRunLedger({
    now: () => 1_000,
    toolTtlMs: 100,
    maxRuns: 2,
  });
  const runningStream = fakeCursorStream();
  const running = ledger.create({
    hermesSessionId: "s1",
    modelAlias: "m",
    historyFingerprint: "h1",
    cursorStream: runningStream,
  });
  const runningResponse = new EventEmitter();
  ledger.attachResponse(running.id, runningResponse);
  runningResponse.emit("close");

  assert.equal(running.state, "FAILED");
  assert.equal(runningStream.destroyed, true);

  const { run } = createPendingRun(ledger, {
    hermesSessionId: "session-1",
  });
  const toolResponse = new EventEmitter();
  ledger.attachResponse(run.id, toolResponse);
  toolResponse.emit("close");
  assert.equal(run.state, "AWAITING_HERMES");
});


test("allows only bounded control metadata while detached", () => {
  const ledger = new PendingRunLedger({
    now: () => 1_000,
    toolTtlMs: 100,
    maxRuns: 2,
    maxDetachedBytes: 8,
  });
  const { run } = createPendingRun(ledger);

  ledger.queueDetached(run.id, {
    kind: "heartbeat",
    byteCount: 2,
    payload: { sequence: 1 },
  });
  ledger.queueDetached(run.id, {
    kind: "checkpoint",
    byteCount: 6,
    payload: { checkpointId: "c1" },
  });
  assert.equal(ledger.drainDetached(run.id).length, 2);

  assert.throws(
    () => ledger.queueDetached(run.id, {
      kind: "text",
      byteCount: 1,
      payload: "must-not-buffer",
    }),
    /detached model output/,
  );
  assert.equal(run.state, "FAILED");
});


test("supports a second sequential tool without replaying the first", () => {
  const ledger = new PendingRunLedger({
    now: () => 1_000,
    toolTtlMs: 100,
    maxRuns: 2,
  });
  const { pending, run } = createPendingRun(ledger);
  ledger.claimResult(validClaim(pending));

  const second = ledger.markToolPending(run.id, {
    toolName: "terminal",
    cursorExecId: "8",
    cursorToolCallId: "cursor-call-2",
  });

  assert.notEqual(second.openAIToolCallId, pending.openAIToolCallId);
  assert.equal(run.state, "AWAITING_HERMES");
  assert.throws(
    () => ledger.claimResult(validClaim(pending)),
    /unknown pending result|already claimed/,
  );
});


test("does not complete a run while a Hermes tool result is pending", () => {
  const ledger = new PendingRunLedger({
    now: () => 1_000,
    toolTtlMs: 100,
    maxRuns: 2,
  });
  const { run } = createPendingRun(ledger);

  assert.throws(
    () => ledger.complete(run.id),
    /run cannot complete/,
  );
  assert.equal(run.state, "AWAITING_HERMES");
});


test("fingerprints canonical history without key-order variance", () => {
  const left = fingerprintHistory([
    { role: "user", content: "hello", metadata: { b: 2, a: 1 } },
  ]);
  const right = fingerprintHistory([
    { metadata: { a: 1, b: 2 }, content: "hello", role: "user" },
  ]);

  assert.match(left, /^[a-f0-9]{64}$/);
  assert.equal(left, right);
  assert.notEqual(
    left,
    fingerprintHistory([{ role: "user", content: "different" }]),
  );
});



test("keeps a Hermes tool result pending for the full turn window", () => {
  let now = 0;
  const ledger = new PendingRunLedger({ now: () => now, maxRuns: 1 });
  const { pending } = createPendingRun(ledger);

  assert.equal(pending.expiresAt, 900_000);
  now = 899_999;
  assert.equal(ledger.claimResult(validClaim(pending)).run.state, "RUNNING_RESUMED");
});
