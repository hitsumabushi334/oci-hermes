# Hermes Cursor Direct Provider Plugin Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the Cursor CLI/ACP proxy and buffering Adapter with a self-contained Hermes model-provider plugin that talks directly to Cursor AgentService, delegates every model-requested tool to Hermes, selects the exact dynamic Cursor model, and streams incremental deltas.

**Architecture:** A Python Hermes `ProviderProfile` owns lifecycle and exposes the existing OpenAI chat-completions boundary on loopback. A bundled Node runtime speaks Cursor's HTTP/2 Connect+protobuf protocol directly and keeps each Cursor `Run` stream alive across Hermes tool-call/result requests using a bounded pending-run ledger. Cursor MCP/native exec requests become OpenAI `tool_calls`; only Hermes executes them and the bridge writes the correlated result back to the original Cursor stream.

**Tech Stack:** Hermes Agent 0.19.0, Python 3.11/3.13, Node.js >=20.11 (verified with Node 24.18.0), Node `http2`, `@bufbuild/protobuf` 2.12.1, `@bufbuild/protoc-gen-es` 2.12.1, `@bufbuild/buf` 1.72.0, esbuild 0.28.1, pytest 9.x, Node built-in test runner, OpenAI chat-completions SSE.

## Global Constraints

- Do not modify Hermes core.
- Do not launch, download, patch, or depend on Cursor CLI or ACP at runtime.
- Pin OMP protocol provenance to commit `667111575ebba136dadfd6989379e7f67e0d40d9`.
- Pin `agent.proto` to Git blob SHA `766ee0c9419776c0c2f4d3d1cca53cc198a69840`.
- Installations must run the checked-in single-file Node bundle without `npm install`.
- Bind the bridge to loopback only and authenticate every local request.
- Never put Cursor or local bridge credentials in process arguments, logs, health output, model entries, or exceptions.
- The bridge must not execute model-requested shell, file, browser, or network operations.
- Cursor `requestModelId` is `ModelDetails.model_id`; display names/IDs are never substituted on the wire.
- Hermes `session_id`, the opaque bridge tool-call ID, model, history fingerprint, expected tool, and result role must all match before resuming a pending run.
- `InteractionUpdate.text_delta` and `thinking_delta` must be flushed immediately as OpenAI `content` and `reasoning_content` deltas.
- A successful Cursor turn requires both `turn_ended` and a clean HTTP/2/Connect end.
- Preserve the intent of the user's pre-existing plugin changes: load safe runtime file paths from Hermes `.env`, never hydrate the Cursor secret value into the Hermes process, and support CLI autostart.
- Preserve raw Cursor model-ID rejection and the Node catalog's current readable Hermes aliases; do not add dynamic hex alias compatibility, slug truncation, or an empty-slug fallback.
- Keep the final runtime compatible with the installed Hermes path `C:\Users\issho\AppData\Local\hermes`.
- Run the installed E2E with `hermes chat -q ... --cli`, not `-z` or `-Q`.
- Use TDD for every behavior change and make a focused commit after every task.

## File Structure

### New direct-runtime files

- `cursor/provider-plugin/cursor/runtime/package.json` — pinned development/build dependencies and scripts.
- `cursor/provider-plugin/cursor/runtime/package-lock.json` — reproducible npm dependency graph.
- `cursor/provider-plugin/cursor/runtime/buf.yaml` — local protobuf module definition.
- `cursor/provider-plugin/cursor/runtime/buf.gen.yaml` — deterministic Protobuf-ES generation.
- `cursor/provider-plugin/cursor/runtime/proto/agent.proto` — exact pinned OMP Cursor protocol.
- `cursor/provider-plugin/cursor/runtime/gen/agent_pb.js` — generated schema descriptors.
- `cursor/provider-plugin/cursor/runtime/src/connect-framing.mjs` — bounded Connect envelope codec.
- `cursor/provider-plugin/cursor/runtime/src/connect-client.mjs` — HTTP/2 unary and duplex Cursor transport.
- `cursor/provider-plugin/cursor/runtime/src/auth.mjs` — credential file loading, JWT expiry, refresh, and PKCE helpers.
- `cursor/provider-plugin/cursor/runtime/src/diagnostics.mjs` — content-free structured diagnostics and redaction.
- `cursor/provider-plugin/cursor/runtime/src/model-catalog.mjs` — dynamic catalog and readable alias mapping.
- `cursor/provider-plugin/cursor/runtime/src/openai-sse.mjs` — OpenAI chunk writer.
- `cursor/provider-plugin/cursor/runtime/src/pending-ledger.mjs` — suspend/resume state machine.
- `cursor/provider-plugin/cursor/runtime/src/tool-bridge.mjs` — Cursor exec/MCP to Hermes function conversion.
- `cursor/provider-plugin/cursor/runtime/src/cursor-session.mjs` — AgentRunRequest, KV, checkpoints, heartbeat, and server-message dispatch.
- `cursor/provider-plugin/cursor/runtime/src/server.mjs` — authenticated loopback `/health`, `/v1/models`, and `/v1/chat/completions`.
- `cursor/provider-plugin/cursor/runtime/scripts/sync-omp-sources.mjs` — pinned source sync with Git-blob verification.
- `cursor/provider-plugin/cursor/runtime/scripts/build.mjs` — deterministic single-file build.
- `cursor/provider-plugin/cursor/runtime/scripts/check-bundle.mjs` — byte-for-byte bundle verification.
- `cursor/provider-plugin/cursor/runtime/dist/cursor-direct-bridge.mjs` — installation runtime.
- `cursor/provider-plugin/cursor/runtime/test/*.test.mjs` — Node unit/contract/integration tests.
- `cursor/provider-plugin/cursor/THIRD_PARTY_NOTICES.md` — OMP and protobuf provenance/licenses.
- `tests/test_cursor_direct_node.py` — pytest entry point for bundled Node tests.
- `tests/test_cursor_direct_package.py` — package/provenance/no-legacy-runtime contracts.
- `tests/test_cursor_direct_plugin_e2e.py` — Python-to-Node loopback integration.
- `scripts/cursor_direct_acceptance.py` — content-free installed E2E evidence collector.
- `scripts/verify_installed_cursor_models.py` — non-interactive installed catalog verifier.
- `cursor/cursor-direct.env.example` — path-only direct-provider runtime example.
- `api/cursor-direct-provider.openapi.yaml` — local bridge API contract.

### Existing files to modify

- `.gitignore`
- `cursor/provider-plugin/cursor/__init__.py`
- `cursor/provider-plugin/cursor/plugin.yaml`
- `cursor/provider-plugin/cursor/README.md`
- `cursor/README.md`
- `scripts/cursor_canary.py`
- `scripts/validate_artifacts.py`
- `tests/test_cursor_provider_plugin.py`
- `tests/test_cursor_contracts.py`
- `tests/test_cursor_policy_transport.py`
- `tests/test_version_pins.py`
- `tests/test_package_structure.py`
- `tests/test_deployment_contracts.py`
- `config/models.yml`
- `versions.lock.yml`
- `README.md`
- `requirements-index.yml`
- `traceability.md`
- `testing/acceptance.md`
- `deployment/runbook.md`
- `deployment/systemd/hermes-gateway.service`
- `architecture/architecture.md`
- `architecture/independent-review.md`
- `要件定義書/hermes_secretary_requirements_v2_1.md`

### Legacy files to remove after replacement tests are green

- `cursor/adapter.py`
- `cursor/adapter-protocol.md`
- `cursor/protocol-fixtures.json`
- `cursor/proxy-patch.md`
- `cursor/provider_availability.py`
- `cursor/timeout_contract.py`
- `cursor/cursor-adapter.env.example`
- `cursor/hooks/cursor-proxy-supervisor/`
- `scripts/hermes_cursor_adapter.py`
- `api/cursor-adapter.openapi.yaml`
- `tests/test_cursor_adapter.py`
- `tests/test_cursor_integration_e2e.py`
- `tests/test_cursor_proxy_patch_contract.py`
- `tests/test_cursor_proxy_runtime.py`
- `deployment/systemd/cursor-api-proxy.service`
- `deployment/systemd/hermes-cursor-adapter.service`
- `deployment/systemd/hermes-cursor-adapter.service.d/`
- `deployment/systemd/x86-fallback/hermes-cursor-adapter.service.d/`

---

### Task 1: Add the reproducible Node runtime and pinned OMP protocol

**Files:**

- Create: `cursor/provider-plugin/cursor/runtime/package.json`
- Create: `cursor/provider-plugin/cursor/runtime/package-lock.json`
- Create: `cursor/provider-plugin/cursor/runtime/buf.yaml`
- Create: `cursor/provider-plugin/cursor/runtime/buf.gen.yaml`
- Create: `cursor/provider-plugin/cursor/runtime/scripts/sync-omp-sources.mjs`
- Create: `cursor/provider-plugin/cursor/runtime/scripts/build.mjs`
- Create: `cursor/provider-plugin/cursor/runtime/scripts/check-bundle.mjs`
- Create: `cursor/provider-plugin/cursor/runtime/proto/agent.proto`
- Create: `cursor/provider-plugin/cursor/runtime/gen/agent_pb.js`
- Create: `cursor/provider-plugin/cursor/THIRD_PARTY_NOTICES.md`
- Create: `tests/test_cursor_direct_package.py`
- Modify: `.gitignore`

**Interfaces:**

- Consumes: OMP raw source URL at the pinned commit and Git blob SHA `766ee0c9419776c0c2f4d3d1cca53cc198a69840`.
- Produces: `npm run generate`, `npm run build`, `npm run build:check`, and a generated `AgentClientMessageSchema`/`AgentServerMessageSchema` module used by all later tasks.

- [ ] **Step 1: Write the failing package/provenance tests.**

Add these assertions to `tests/test_cursor_direct_package.py`:

```python
import json
from pathlib import Path

ROOT = Path(__file__).parents[1]
RUNTIME = ROOT / "cursor" / "provider-plugin" / "cursor" / "runtime"


def test_cursor_direct_runtime_pins_build_dependencies() -> None:
    package = json.loads((RUNTIME / "package.json").read_text(encoding="utf-8"))
    assert package["engines"]["node"] == ">=20.11"
    assert package["dependencies"] == {"@bufbuild/protobuf": "2.12.1"}
    assert package["devDependencies"] == {
        "@bufbuild/buf": "1.72.0",
        "@bufbuild/protoc-gen-es": "2.12.1",
        "esbuild": "0.28.1",
    }
    assert package["scripts"]["test"] == "node --test"


def test_cursor_protocol_and_install_bundle_are_checked_in() -> None:
    assert (RUNTIME / "proto" / "agent.proto").is_file()
    assert (RUNTIME / "gen" / "agent_pb.js").is_file()
    assert (RUNTIME / "dist" / "cursor-direct-bridge.mjs").is_file()
    notice = (ROOT / "cursor" / "provider-plugin" / "cursor" / "THIRD_PARTY_NOTICES.md")
    assert "667111575ebba136dadfd6989379e7f67e0d40d9" in notice.read_text(encoding="utf-8")
```

- [ ] **Step 2: Run the package tests to verify RED.**

Run:

```powershell
uv run pytest -p no:cacheprovider tests/test_cursor_direct_package.py -q
```

Expected: FAIL because the direct runtime files do not exist.

- [ ] **Step 3: Add the exact package and Buf configuration.**

Use this `package.json`:

```json
{
  "name": "@hermes-secretary/cursor-direct-runtime",
  "private": true,
  "type": "module",
  "engines": {"node": ">=20.11"},
  "scripts": {
    "sync:omp": "node scripts/sync-omp-sources.mjs",
    "generate": "buf generate",
    "build": "node scripts/build.mjs",
    "build:check": "node scripts/check-bundle.mjs",
    "test": "node --test"
  },
  "dependencies": {"@bufbuild/protobuf": "2.12.1"},
  "devDependencies": {
    "@bufbuild/buf": "1.72.0",
    "@bufbuild/protoc-gen-es": "2.12.1",
    "esbuild": "0.28.1"
  }
}
```

Use Buf v2 configuration with `proto/` as the module and generate JavaScript
into `gen/` using `target=js` and `import_extension=js`.

- [ ] **Step 4: Add the pinned-source sync script.**

Implement the Git blob check exactly:

```javascript
import { createHash } from "node:crypto";
import { mkdir, writeFile } from "node:fs/promises";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const COMMIT = "667111575ebba136dadfd6989379e7f67e0d40d9";
const EXPECTED_BLOB = "766ee0c9419776c0c2f4d3d1cca53cc198a69840";
const URL = `https://raw.githubusercontent.com/can1357/oh-my-pi/${COMMIT}/packages/ai/src/providers/cursor/proto/agent.proto`;
const root = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const response = await fetch(URL);
if (!response.ok) throw new Error(`OMP source fetch failed: HTTP ${response.status}`);
const bytes = Buffer.from(await response.arrayBuffer());
const header = Buffer.from(`blob ${bytes.length}\0`);
const actual = createHash("sha1").update(header).update(bytes).digest("hex");
if (actual !== EXPECTED_BLOB) throw new Error(`OMP agent.proto blob mismatch: ${actual}`);
await mkdir(resolve(root, "proto"), { recursive: true });
await writeFile(resolve(root, "proto", "agent.proto"), bytes);
```

The script may log the commit and verified blob SHA, but never credentials.

- [ ] **Step 5: Add deterministic generation/build scripts and ignore only development output.**

`build.mjs` must call esbuild with:

```javascript
await build({
  entryPoints: [resolve(root, "src", "server.mjs")],
  outfile: resolve(root, "dist", "cursor-direct-bridge.mjs"),
  bundle: true,
  platform: "node",
  format: "esm",
  target: "node20",
  sourcemap: false,
  legalComments: "eof",
  charset: "utf8",
});
```

`check-bundle.mjs` must build with `write: false` and byte-compare the output to
the checked-in bundle. Add only `cursor/provider-plugin/cursor/runtime/node_modules/`
and temporary bundle files to `.gitignore`.

- [ ] **Step 6: Install pinned development dependencies, sync, and generate.**

Run from `cursor/provider-plugin/cursor/runtime`:

```powershell
npm install --ignore-scripts
npm run sync:omp
npm run generate
```

Expected: `package-lock.json`, the verified proto, and generated JavaScript are
created. Inspect the lockfile to confirm every direct dependency is exact.

- [ ] **Step 7: Add provenance notice and a temporary buildable server entry.**

Add the OMP MIT attribution, pinned commit, source paths, protobuf runtime
license, and local modification notice. Add `src/server.mjs` exporting:

```javascript
export const BRIDGE_PROTOCOL_VERSION = 1;
export async function main() {
  throw new Error("cursor direct bridge is not initialized");
}
```

Build once so the package test has an installation bundle.

- [ ] **Step 8: Run GREEN checks and commit.**

Run:

```powershell
npm run build
npm run build:check
uv run pytest -p no:cacheprovider tests/test_cursor_direct_package.py -q
```

Expected: PASS.

Commit:

```powershell
git add .gitignore cursor/provider-plugin/cursor/runtime cursor/provider-plugin/cursor/THIRD_PARTY_NOTICES.md tests/test_cursor_direct_package.py
git commit -m "build: scaffold pinned Cursor direct runtime"
```

---

### Task 2: Implement bounded Connect framing

**Files:**

- Create: `cursor/provider-plugin/cursor/runtime/src/connect-framing.mjs`
- Create: `cursor/provider-plugin/cursor/runtime/test/connect-framing.test.mjs`
- Modify: `cursor/provider-plugin/cursor/runtime/src/server.mjs`
- Modify: `cursor/provider-plugin/cursor/runtime/dist/cursor-direct-bridge.mjs`

**Interfaces:**

- Produces: `encodeConnectEnvelope(payload, flags?) -> Buffer`.
- Produces: `ConnectEnvelopeDecoder({maxFrameBytes}).push(chunk) -> Array<{flags, payload, endStream}>`.
- Consumes later: raw HTTP/2 chunks from `CursorConnectClient`.

- [ ] **Step 1: Write failing framing tests.**

```javascript
import assert from "node:assert/strict";
import test from "node:test";
import {
  ConnectEnvelopeDecoder,
  encodeConnectEnvelope,
} from "../dist/cursor-direct-bridge.mjs";

test("decodes a frame split across arbitrary chunks", () => {
  const encoded = encodeConnectEnvelope(Buffer.from("abc"));
  const decoder = new ConnectEnvelopeDecoder({ maxFrameBytes: 16 });
  assert.deepEqual(decoder.push(encoded.subarray(0, 2)), []);
  assert.deepEqual(decoder.push(encoded.subarray(2, 6)), []);
  const [frame] = decoder.push(encoded.subarray(6));
  assert.equal(frame.flags, 0);
  assert.equal(frame.payload.toString(), "abc");
});

test("rejects compression and oversized frames before allocation", () => {
  const decoder = new ConnectEnvelopeDecoder({ maxFrameBytes: 2 });
  assert.throws(() => decoder.push(encodeConnectEnvelope(Buffer.from("abc"))), /frame too large/);
  assert.throws(() => new ConnectEnvelopeDecoder({ maxFrameBytes: 8 }).push(
    encodeConnectEnvelope(Buffer.from("x"), 0x01)
  ), /compression is unsupported/);
});
```

- [ ] **Step 2: Run RED.**

```powershell
npm run build
node --test test/connect-framing.test.mjs
```

Expected: FAIL because the exports do not exist.

- [ ] **Step 3: Implement the incremental codec.**

Use a five-byte header, `readUInt32BE(1)`, compression bit `0x01`, and
end-stream bit `0x02`. Keep only incomplete bytes between `push` calls and
reject any declared length greater than `maxFrameBytes` before concatenating
the payload.

- [ ] **Step 4: Build, run GREEN, and commit.**

```powershell
npm run build
node --test test/connect-framing.test.mjs
npm run build:check
git add cursor/provider-plugin/cursor/runtime
git commit -m "feat: add bounded Cursor Connect framing"
```

---

### Task 3: Implement credential refresh and content-free diagnostics

**Files:**

- Create: `cursor/provider-plugin/cursor/runtime/src/auth.mjs`
- Create: `cursor/provider-plugin/cursor/runtime/src/diagnostics.mjs`
- Create: `cursor/provider-plugin/cursor/runtime/test/auth-diagnostics.test.mjs`
- Modify: `cursor/provider-plugin/cursor/runtime/src/server.mjs`
- Modify: `cursor/provider-plugin/cursor/runtime/dist/cursor-direct-bridge.mjs`

**Interfaces:**

- Produces: `loadCredential(config) -> Promise<{access, refresh?, expires}>`.
- Produces: `refreshCursorCredential(credential, fetchImpl)`.
- Produces: `persistCredential(path, credential)` using an atomic same-directory
  replacement and user-only file permissions where the operating system supports
  them.
- Produces: `isTokenExpiringSoon(token, nowMs, thresholdSeconds)`.
- Produces: `DiagnosticSink.emit(event, fields)` with a strict field allowlist.

- [ ] **Step 1: Write failing auth and redaction tests.**

Cover:

```javascript
test("loads a plain access token only from the configured file", async () => {
  const credential = await loadCredential({
    accessTokenFile: fixture("access-token"),
    legacyApiKeyFile: undefined,
  });
  assert.equal(credential.access, "header.payload.signature");
});

test("refresh never includes upstream response text in an error", async () => {
  const secret = "refresh-secret";
  await assert.rejects(
    refreshCursorCredential(
      { access: "expired", refresh: secret, expires: 0 },
      async () => new Response(`leaked ${secret}`, { status: 401 }),
    ),
    error => error.code === "CURSOR_TOKEN_REFRESH_FAILED"
      && !String(error).includes(secret),
  );
});

test("diagnostics reject prompt, arguments, results, and token fields", () => {
  const lines = [];
  const sink = new DiagnosticSink({ write: line => lines.push(JSON.parse(line)) });
  assert.throws(() => sink.emit("run_started", { prompt: "secret" }), /forbidden diagnostic field/);
  sink.emit("run_started", { correlation_id: "r1", model_alias: "cursor-model-composer-2-5@1" });
  assert.equal(lines[0].correlation_id, "r1");
});

test("persists refreshed credentials atomically", async () => {
  const path = fixturePath("credential.json");
  await persistCredential(path, {
    access: "new-access",
    refresh: "new-refresh",
    expires: 1_800_000_000,
  });
  assert.deepEqual(JSON.parse(await readFile(path, "utf8")), {
    access: "new-access",
    refresh: "new-refresh",
    expires: 1_800_000_000,
  });
  assert.deepEqual(await siblingTemporaryFiles(path), []);
});
```

- [ ] **Step 2: Run RED.**

```powershell
npm run build
node --test test/auth-diagnostics.test.mjs
```

- [ ] **Step 3: Implement OMP-compatible expiry and refresh.**

Decode JWT payload with base64url, subtract a five-minute safety window, and
default malformed/non-JWT tokens to one hour. Refresh with:

```javascript
await fetchImpl("https://api2.cursor.sh/auth/exchange_user_api_key", {
  method: "POST",
  headers: {
    authorization: `Bearer ${credential.refresh}`,
    "content-type": "application/json",
  },
  body: "{}",
});
```

Persist a successful refresh before returning it to callers. The credential
file may be either a legacy plain access-token file or the JSON form above;
never rewrite a plain file unless refresh material is configured separately.
Return only stable error codes/statuses. Do not include response bodies.

- [ ] **Step 4: Implement optional PKCE helpers without browser side effects.**

Export `generateCursorAuthParams()` and `pollCursorAuth()` using
`loginDeepControl` and `/auth/poll`. They return the login URL or credentials;
opening a browser remains an explicit caller action. Unit-test UUID/challenge
shape with injected randomness and fetch. Add a bundle `--login` subcommand
that prints only the login URL, polls after the user completes login, and writes
the resulting credential through `persistCredential`; it must never auto-open
a browser or print either token.

- [ ] **Step 5: Implement the diagnostic allowlist.**

Allow only correlation/session IDs, event name, monotonic timestamp, model
alias/display/request IDs, catalog generation, tool name, exec ID, frame type,
byte count, state, retryability, and stable error code.

- [ ] **Step 6: Build, run GREEN, and commit.**

```powershell
npm run build
node --test test/auth-diagnostics.test.mjs
npm run build:check
git add cursor/provider-plugin/cursor/runtime
git commit -m "feat: add Cursor credential and diagnostic boundaries"
```

---

### Task 4: Implement HTTP/2 unary transport and dynamic model catalog

**Files:**

- Create: `cursor/provider-plugin/cursor/runtime/src/connect-client.mjs`
- Create: `cursor/provider-plugin/cursor/runtime/src/model-catalog.mjs`
- Create: `cursor/provider-plugin/cursor/runtime/test/model-catalog.test.mjs`
- Modify: `cursor/provider-plugin/cursor/runtime/src/server.mjs`
- Modify: `cursor/provider-plugin/cursor/runtime/dist/cursor-direct-bridge.mjs`

**Interfaces:**

- Produces: `CursorConnectClient.unary(path, requestSchema, request, responseSchema)`.
- Produces: `CursorModelCatalog.refresh()` and `resolve(alias)`.
- Produces: `listOpenAIModels()`, which exposes aliases but not secret values.
- Consumes: `GetUsableModelsRequestSchema`, `GetUsableModelsResponseSchema`.

- [ ] **Step 1: Write the failing HTTP/2/catalog contract test.**

Use an h2c `http2.createServer()` fixture. Decode the received protobuf and
return:

```javascript
create(GetUsableModelsResponseSchema, {
  models: [{
    modelId: "wire-composer-2-5-202607",
    displayModelId: "composer-2.5",
    displayName: "Composer 2.5",
    aliases: ["composer-2.5"],
  }],
});
```

Assert:

```javascript
const record = await catalog.resolve("cursor-model-composer-2-5@1");
assert.equal(record.requestModelId, "wire-composer-2-5-202607");
assert.equal(record.displayModelId, "composer-2.5");
assert.equal(requestHeaders.authorization, "Bearer test-token");
assert.equal(requestHeaders["x-ghost-mode"], "true");
assert.equal(requestHeaders["x-cursor-client-type"], "cli");
assert.equal(openAIModels[0].id, "cursor-model-composer-2-5@1");
```

Also test deterministic `-2` collision suffixes and a missing alias raising
`CURSOR_MODEL_NOT_FOUND` without default fallback.

- [ ] **Step 2: Run RED.**

```powershell
npm run build
node --test test/model-catalog.test.mjs
```

- [ ] **Step 3: Implement `CursorConnectClient.unary`.**

Send `POST /agent.v1.AgentService/GetUsableModels` with `application/proto`,
Bearer auth, ghost mode, client version, and client type. Accept either the
plain protobuf body or the first non-end Connect frame, cap response bytes, and
destroy the session on timeout or non-2xx status.

- [ ] **Step 4: Implement readable alias construction without wire-ID leakage.**

Build the base slug from this ordered source:

```javascript
const display = details.displayName
  || details.displayNameShort
  || details.displayModelId
  || details.aliases?.[0]
  || details.modelId;
```

Normalize to lowercase ASCII alphanumerics/hyphens and emit
`cursor-model-${slug}@1`. Sort by `modelId` before collision numbering. Store
`modelId` only as `requestModelId` internally. Do not truncate the slug. Reject
an empty slug and do not decode legacy dynamic hex aliases.

- [ ] **Step 5: Add catalog generation and freshness rules.**

Atomically replace the map after full validation, increment generation, retain
the last good catalog only for the configured short TTL, and fail closed after
TTL rather than accepting an unknown alias.

- [ ] **Step 6: Build, run GREEN, and commit.**

```powershell
npm run build
node --test test/model-catalog.test.mjs
npm run build:check
git add cursor/provider-plugin/cursor/runtime
git commit -m "feat: add direct Cursor model discovery"
```

---

### Task 5: Implement immediate OpenAI SSE conversion and the Grok empty-response regression

**Files:**

- Create: `cursor/provider-plugin/cursor/runtime/src/openai-sse.mjs`
- Create: `cursor/provider-plugin/cursor/runtime/test/openai-sse.test.mjs`
- Modify: `cursor/provider-plugin/cursor/runtime/src/server.mjs`
- Modify: `cursor/provider-plugin/cursor/runtime/dist/cursor-direct-bridge.mjs`

**Interfaces:**

- Produces: `OpenAIStreamWriter`.
- Produces: `writeText`, `writeReasoning`, `writeToolCall`, `finish`, and
  `failBeforeHeaders`.
- Consumes later: each decoded `InteractionUpdate`.

- [ ] **Step 1: Write failing incremental-stream tests.**

Use a fake response whose `write()` records chunks and monotonic timestamps.
Assert that a first `writeText("GROK")` is visible before the promise permitting
`writeText("_LOW_OK")` resolves:

```javascript
const writer = new OpenAIStreamWriter(response, {
  completionId: "chatcmpl-test",
  model: "cursor-model-cursor-grok-4-5-low@1",
  now: () => clock++,
});
writer.writeText("GROK");
assert.match(response.chunks.join(""), /"content":"GROK"/);
writer.writeReasoning("thinking");
assert.match(response.chunks.join(""), /"reasoning_content":"thinking"/);
writer.writeText("_LOW_OK");
writer.finish("stop");
assert.match(response.chunks.at(-1), /\[DONE\]/);
```

Add a one-token/minimal response test that asserts non-empty text is never
discarded.

- [ ] **Step 2: Run RED.**

```powershell
npm run build
node --test test/openai-sse.test.mjs
```

- [ ] **Step 3: Implement one flushed SSE event per model delta.**

Write `data: ${JSON.stringify(chunk)}\n\n`, call `flushHeaders()` once when
available, and call `response.flush()` when provided. Never accumulate content
for later synthesis. Emit `reasoning_content` exactly because Hermes 0.19.0
reads that streaming field.

- [ ] **Step 4: Implement final chunks and errors.**

Use `finish_reason: "stop"` or `"tool_calls"` in a separate chunk and then
`[DONE]`. Once headers/deltas are sent, convert later failures to an SSE error
event and close; before headers, send the stable OpenAI JSON error body.

- [ ] **Step 5: Build, run GREEN, and commit.**

```powershell
npm run build
node --test test/openai-sse.test.mjs
npm run build:check
git add cursor/provider-plugin/cursor/runtime
git commit -m "feat: stream Cursor deltas without buffering"
```

---

### Task 6: Implement the pending-run suspend/resume ledger

**Files:**

- Create: `cursor/provider-plugin/cursor/runtime/src/pending-ledger.mjs`
- Create: `cursor/provider-plugin/cursor/runtime/test/pending-ledger.test.mjs`
- Modify: `cursor/provider-plugin/cursor/runtime/src/server.mjs`
- Modify: `cursor/provider-plugin/cursor/runtime/dist/cursor-direct-bridge.mjs`

**Interfaces:**

- Produces: `PendingRunLedger.create`, `markToolPending`, `claimResult`,
  `attachResponse`, `complete`, `fail`, and `sweepExpired`.
- Produces: opaque IDs shaped `call_cursor_<base64url>`.
- Consumes: Hermes session ID, model alias, history fingerprint, tool name, and
  Cursor exec identifiers.

- [ ] **Step 1: Write failing state-machine tests.**

Cover:

```javascript
const ledger = new PendingRunLedger({ now: () => now, toolTtlMs: 30_000, maxRuns: 2 });
const run = ledger.create({
  hermesSessionId: "session-1",
  modelAlias: "cursor-model-composer-2-5@1",
  historyFingerprint: "history-a",
  cursorStream: fakeCursorStream,
});
const pending = ledger.markToolPending(run.id, {
  toolName: "read_file",
  cursorExecId: 7,
  cursorToolCallId: "cursor-call",
});
assert.match(pending.openAIToolCallId, /^call_cursor_/);
assert.equal(ledger.claimResult({
  openAIToolCallId: pending.openAIToolCallId,
  hermesSessionId: "session-1",
  modelAlias: "cursor-model-composer-2-5@1",
  historyFingerprint: "history-a",
  toolName: "read_file",
  role: "tool",
}).run.id, run.id);
assert.throws(() => ledger.claimResult(/* same result */), /already claimed/);
```

Add mismatch, TTL, capacity, disconnect, and no-replay tests.

- [ ] **Step 2: Run RED.**

```powershell
npm run build
node --test test/pending-ledger.test.mjs
```

- [ ] **Step 3: Implement strict states and correlation.**

Use `RUNNING`, `TOOL_PENDING`, `AWAITING_HERMES`, `RUNNING_RESUMED`, `ENDED`,
and `FAILED`. Compute the history fingerprint from canonical JSON with SHA-256;
never log the input. A claim must compare every field named in Global
Constraints before mutating state.

- [ ] **Step 4: Implement bounded queues and expiry.**

While detached from a downstream Hermes response, allow only bounded protocol
control frames and heartbeat/checkpoint metadata. Fail the run if model text
exceeds the detached queue limit. Tool-wait TTL pauses the upstream idle timer
but not the explicit tool TTL.

- [ ] **Step 5: Build, run GREEN, and commit.**

```powershell
npm run build
node --test test/pending-ledger.test.mjs
npm run build:check
git add cursor/provider-plugin/cursor/runtime
git commit -m "feat: add correlated Cursor run continuation"
```

---

### Task 7: Translate Cursor MCP/native exec requests into Hermes tool calls

**Files:**

- Create: `cursor/provider-plugin/cursor/runtime/src/tool-bridge.mjs`
- Create: `cursor/provider-plugin/cursor/runtime/test/tool-bridge.test.mjs`
- Modify: `cursor/provider-plugin/cursor/runtime/src/server.mjs`
- Modify: `cursor/provider-plugin/cursor/runtime/dist/cursor-direct-bridge.mjs`

**Interfaces:**

- Produces: `buildMcpToolDefinitions(openAITools)`.
- Produces: `mapExecToHermesTool(execMessage, openAITools)`.
- Produces: `encodeHermesResult(execDescriptor, toolMessage)`.
- Consumes: generated Cursor `ExecServerMessage`/result schemas and the pending
  ledger.

- [ ] **Step 1: Write failing MCP and native mapping tests.**

Define Hermes tools `read_file`, `search_files`, `write_file`, `patch`, and
`terminal`. Assert:

```javascript
assert.deepEqual(mapNativeExec(readArgs("a.txt"), tools), {
  toolName: "read_file",
  arguments: { path: "a.txt" },
  cursorResultCase: "readResult",
});
assert.deepEqual(mapNativeExec(grepArgs("needle", "src"), tools).arguments, {
  target: "content",
  pattern: "needle",
  path: "src",
});
assert.equal(mapNativeExec(shellArgs("Write-Output ok"), tools).toolName, "terminal");
assert.equal(mapMcpExec(mcpArgs("custom_tool"), tools).toolName, "custom_tool");
```

Assert an absent capability produces an encoded unsupported/rejected Cursor
result and never calls `fs`, `child_process`, `fetch`, or a supplied execution
callback.

- [ ] **Step 2: Write the schema advertisement test.**

Convert OpenAI function JSON Schema to Cursor `McpToolDefinition.input_schema`
using protobuf `ValueSchema`. Assert names, descriptions, provider identifier
`hermes`, tool name, and decoded schema exactly match the input.

- [ ] **Step 3: Run RED.**

```powershell
npm run build
node --test test/tool-bridge.test.mjs
```

- [ ] **Step 4: Implement argument mapping and MCP byte decoding.**

Decode each `McpArgs.args` byte value as protobuf `Value`, falling back to JSON
UTF-8 only when the protobuf decode fails. Map:

- read -> `read_file`;
- grep -> `search_files(target="content")`;
- ls/glob -> `search_files(target="files")`;
- write -> `write_file` for whole-content writes, otherwise `patch`;
- shell/shell-stream -> `terminal`;
- delete -> a guarded `terminal` call only when `terminal` is advertised;
- diagnostics -> an exact advertised diagnostics tool or an unsupported result;
- MCP -> exact advertised name.

- [ ] **Step 5: Implement result conversion.**

Convert Hermes JSON/text results into the matching Cursor result oneof. Preserve
stdout/stderr/exit code for terminal, content/line count for reads, file lists
for search, and `is_error` for MCP. Cap result bytes before protobuf encoding.

- [ ] **Step 6: Prove the sidecar has no model-requested executor import.**

Add a package test that scans runtime source and fails if `node:child_process`
is imported or if `readFile`/`writeFile` is used outside configuration,
diagnostics, build, and test modules. The tool bridge may construct terminal
arguments but must never execute them.

- [ ] **Step 7: Build, run GREEN, and commit.**

```powershell
npm run build
node --test test/tool-bridge.test.mjs
npm run build:check
git add cursor/provider-plugin/cursor/runtime tests/test_cursor_direct_package.py
git commit -m "feat: delegate Cursor tools to Hermes"
```

---

### Task 8: Implement the duplex Cursor run session

**Files:**

- Modify: `cursor/provider-plugin/cursor/runtime/src/connect-client.mjs`
- Create: `cursor/provider-plugin/cursor/runtime/src/cursor-session.mjs`
- Create: `cursor/provider-plugin/cursor/runtime/test/cursor-session.test.mjs`
- Modify: `cursor/provider-plugin/cursor/runtime/src/server.mjs`
- Modify: `cursor/provider-plugin/cursor/runtime/dist/cursor-direct-bridge.mjs`

**Interfaces:**

- Produces: `CursorConnectClient.openRun`.
- Produces: `CursorRunSession.start(request)` and `resume(toolResult)`.
- Consumes: catalog record, OpenAI messages/tools, SSE writer, ledger, tool
  bridge, and generated AgentService schemas.

- [ ] **Step 1: Write a failing fake-AgentService text-stream test.**

The h2c server must:

1. decode `AgentClientMessage.run_request`;
2. assert both `model_details.model_id` and `requested_model.model_id` equal
   `"wire-composer-2-5-202607"`;
3. send separate `text_delta` frames `"STREAM_"` and `"OK"`;
4. send `turn_ended`; and
5. send a clean Connect end envelope.

Assert the client observes the first text callback before the second frame is
released and reports a successful complete turn.

- [ ] **Step 2: Write a failing request-context/KV/heartbeat test.**

Have the server send `request_context_args`, set/get blob requests, and wait for
a client heartbeat. Decode returned client messages and assert:

- request context contains the Hermes MCP definitions and no file contents;
- set/get blob round-trips within the byte cap;
- heartbeat arrives at the injected interval; and
- no user-visible SSE chunk is generated for these control messages.

- [ ] **Step 3: Write a failing tool suspend/resume test.**

Have the server send native `read_args`. Assert the first Hermes HTTP phase ends
with `finish_reason=tool_calls`, the Cursor HTTP/2 request remains open, and
`resume()` sends `ExecClientMessage.read_result` on that exact stream before
the server emits final text.

- [ ] **Step 4: Run RED.**

```powershell
npm run build
node --test test/cursor-session.test.mjs
```

- [ ] **Step 5: Implement `openRun` and heartbeat.**

Open:

```text
POST /agent.v1.AgentService/Run
content-type: application/connect+proto
connect-protocol-version: 1
authorization: Bearer ${accessToken}
x-ghost-mode: true
x-cursor-client-version: ${clientVersion}
x-cursor-client-type: cli
```

Keep the request writable, decode frames incrementally, use first-event and idle
timers, and send `ClientHeartbeat` every five seconds. Clear every timer and
listener on all exit paths.

- [ ] **Step 6: Build `AgentRunRequest` without a textual tool protocol.**

Populate:

- conversation state/history blobs;
- user action;
- exact `ModelDetails` and `RequestedModel`;
- MCP tool definitions;
- an unguessable conversation ID; and
- no custom system prompt that attempts to encode tools.

- [ ] **Step 7: Implement server-message dispatch.**

Forward `text_delta` and `thinking_delta` immediately; accumulate usage only;
handle request context, KV, checkpoint, exec, heartbeat, and `turn_ended`.
Treat interaction tool-call updates as display/correlation metadata only so
they cannot execute twice.

- [ ] **Step 8: Enforce clean completion and bounded failures.**

An HTTP end without `turn_ended` raises `CURSOR_INCOMPLETE_TURN`. A
`turn_ended` without clean Connect/HTTP end waits only the close grace period.
Authentication, frame, timeout, and protocol errors retain stable codes and
retryability.

- [ ] **Step 9: Build, run GREEN, and commit.**

```powershell
npm run build
node --test test/cursor-session.test.mjs
npm run build:check
git add cursor/provider-plugin/cursor/runtime
git commit -m "feat: implement duplex Cursor AgentService runs"
```

---

### Task 9: Expose the authenticated OpenAI-compatible loopback bridge

**Files:**

- Modify: `cursor/provider-plugin/cursor/runtime/src/server.mjs`
- Create: `cursor/provider-plugin/cursor/runtime/test/server-integration.test.mjs`
- Create: `tests/test_cursor_direct_node.py`
- Create: `tests/test_cursor_direct_plugin_e2e.py`
- Modify: `cursor/provider-plugin/cursor/runtime/dist/cursor-direct-bridge.mjs`

**Interfaces:**

- Produces: `GET /health`, `GET /v1/models`, `POST /v1/chat/completions`.
- Produces: process startup contract `--host`, `--port`, `--local-key-file`,
  `--cursor-credential-file`, `--diagnostics-file`.
- Consumes: every runtime component from Tasks 2-8.

- [ ] **Step 1: Write failing server security tests.**

Assert:

- non-loopback bind values are rejected before listen;
- missing/wrong local bearer key returns 401;
- health returns exact service/protocol/build metadata and no secrets;
- a foreign health identity is distinguishable;
- non-streaming chat requests return a stable unsupported error because Hermes
  uses streaming for agent turns; and
- request/frame/body limits return 413/structured errors.

- [ ] **Step 2: Write the full fake-Cursor integration test.**

Start the bridge on port 0 with injected h2c Cursor authority. Send:

1. an OpenAI request with `hermes_session_id`, Composer alias, and Hermes tools;
2. receive multiple content deltas or a tool call;
3. send the correlated Hermes `tool` result in the next request; and
4. receive the resumed final deltas.

Assert the fake Cursor server received the exact request model ID and tool
result on one HTTP/2 stream.

- [ ] **Step 3: Add pytest Node-test entry point.**

```python
def test_bundled_cursor_direct_runtime() -> None:
    test_files = sorted((RUNTIME / "test").glob("*.test.mjs"))
    assert test_files
    result = subprocess.run(
        ["node", "--test", *(str(path) for path in test_files)],
        cwd=RUNTIME,
        text=True,
        encoding="utf-8",
        capture_output=True,
        check=False,
        shell=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
```

Use explicit file enumeration on Windows instead of relying on shell glob
expansion.

- [ ] **Step 4: Run RED.**

```powershell
npm run build
npm test
uv run pytest -p no:cacheprovider tests/test_cursor_direct_node.py tests/test_cursor_direct_plugin_e2e.py -q
```

- [ ] **Step 5: Implement request parsing, routing, and lifecycle.**

Parse JSON with byte caps, validate model/messages/tools/stream, require the
local key, inject the current credential/catalog/session dependencies, and
abort a non-resumable Cursor run when the Hermes client disconnects.

- [ ] **Step 6: Implement health and model responses.**

Health fields:

```json
{
  "service": "hermes-cursor-direct",
  "protocol_version": 1,
  "build": "sha256:computed-from-the-running-bundle",
  "status": "healthy"
}
```

`/v1/models` lists readable aliases, `owned_by: "cursor-direct"`, and
content-free capabilities without access/refresh tokens or local key material.
At runtime, replace the explanatory `build` value above with the lowercase
SHA-256 digest of the exact invoked bundle bytes.

- [ ] **Step 7: Make the bundle executable and test-importable.**

Run `main()` only when `import.meta.url` matches the invoked entry. Export the
pure classes/functions needed by bundled tests. Send all process logs as UTF-8
JSON lines through `DiagnosticSink`.

- [ ] **Step 8: Run GREEN and commit.**

```powershell
npm run build
npm test
npm run build:check
uv run pytest -p no:cacheprovider tests/test_cursor_direct_node.py tests/test_cursor_direct_plugin_e2e.py -q
git add cursor/provider-plugin/cursor/runtime tests/test_cursor_direct_node.py tests/test_cursor_direct_plugin_e2e.py
git commit -m "feat: expose Cursor direct bridge API"
```

---

### Task 10: Replace the Python provider plugin lifecycle

**Files:**

- Modify: `cursor/provider-plugin/cursor/__init__.py`
- Modify: `cursor/provider-plugin/cursor/plugin.yaml`
- Modify: `cursor/provider-plugin/cursor/README.md`
- Modify: `tests/test_cursor_provider_plugin.py`

**Interfaces:**

- Produces: `CursorDirectProfile(ProviderProfile)`.
- Produces: `_start_cursor_direct_runtime`, `_direct_runtime_is_healthy`,
  `_hydrate_runtime_env`, and `build_extra_body(session_id=...)`.
- Consumes: checked-in Node bundle and local bridge/credential file paths.

- [ ] **Step 1: Preserve and extend the user's existing failing tests.**

Carry forward the current `.env` hydration tests but change the allowlist to
direct-runtime file paths. Add:

```python
def test_profile_injects_session_id_without_prompt_content(monkeypatch) -> None:
    module, profile = _load_plugin_module(monkeypatch)
    extra = profile.build_extra_body(session_id="session-123")
    assert extra == {"hermes_session_id": "session-123"}


def test_cli_autostart_launches_checked_in_node_bundle(monkeypatch, tmp_path) -> None:
    module, _ = _load_plugin_module(monkeypatch)
    launched = {}
    monkeypatch.setattr(module.subprocess, "Popen", lambda **kw: launched.update(kw) or FakeProcess())
    assert module._start_cursor_direct_runtime(_direct_env(tmp_path)) is True
    assert launched["args"][0].endswith(("node", "node.exe"))
    assert launched["args"][1].endswith("cursor-direct-bridge.mjs")
    assert "CURSOR_ACCESS_TOKEN" not in launched["env"]
```

Assert stdout/stderr are UTF-8 log files rather than `PIPE`/`DEVNULL`, and
provider-name compatibility aliases remain accepted. This compatibility does
not include legacy dynamic model hex aliases.

- [ ] **Step 2: Run RED.**

```powershell
uv run pytest -p no:cacheprovider tests/test_cursor_provider_plugin.py -q
```

- [ ] **Step 3: Implement the profile subclass.**

```python
class CursorDirectProfile(ProviderProfile):
    def build_extra_body(
        self, *, session_id: str | None = None, **context: object
    ) -> dict[str, str]:
        return {"hermes_session_id": session_id} if session_id else {}
```

Register one profile with `api_mode="chat_completions"`,
`base_url="http://127.0.0.1:8764/v1"`, local-key auth env, dynamic models, and
backward-compatible aliases `cursor-direct`, `cursor-proxy`, and
`cursor-adapter`.

- [ ] **Step 4: Implement safe configuration hydration.**

Hydrate only direct bind/port, Node path, bundle path, local key-file path,
Cursor credential-file path, diagnostic-file path, and explicit autostart
flags. The Cursor token value must remain absent from `os.environ` and child
process arguments.

- [ ] **Step 5: Implement startup and strict health reuse.**

Launch Node with explicit file paths and no secret values. On Windows use
`CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP`; direct stdout/stderr to a UTF-8
log file. Reuse only health identity `hermes-cursor-direct` with protocol 1 and
the expected bundle SHA-256. Fail provider discovery on a foreign listener or
startup timeout.

- [ ] **Step 6: Update manifest and README.**

Set plugin version `2.0.0`, description to direct AgentService transport, list
Node >=20.11 and credential-file setup, and state that no Cursor CLI/ACP is
used.

- [ ] **Step 7: Run GREEN and commit the integrated user changes.**

```powershell
uv run pytest -p no:cacheprovider tests/test_cursor_provider_plugin.py tests/test_cursor_direct_package.py -q
git diff --check
git add cursor/provider-plugin/cursor tests/test_cursor_provider_plugin.py
git commit -m "feat: replace Cursor provider lifecycle with direct bridge"
```

Before committing, compare against the original dirty diff and confirm its safe
dotenv/autostart intent remains covered by tests.

---

### Task 11: Remove legacy proxy/Adapter contracts and migrate the package

**Files:**

- Create: `cursor/cursor-direct.env.example`
- Create: `api/cursor-direct-provider.openapi.yaml`
- Modify: configuration, documentation, validators, deployment docs, and tests
  listed in the File Structure section.
- Remove: every legacy file listed in the File Structure section.

**Interfaces:**

- Produces: a repository whose only Cursor runtime is the provider plugin's
  direct bundle.
- Consumes: final configuration variables and API behavior from Tasks 9-10.

- [ ] **Step 1: Write failing no-legacy-artifact and version-pin tests.**

Update `tests/test_cursor_direct_package.py`:

```python
def test_no_cursor_cli_proxy_or_adapter_runtime_remains() -> None:
    forbidden = [
        ROOT / "cursor" / "adapter.py",
        ROOT / "cursor" / "hooks" / "cursor-proxy-supervisor",
        ROOT / "scripts" / "hermes_cursor_adapter.py",
        ROOT / "deployment" / "systemd" / "cursor-api-proxy.service",
    ]
    assert not [str(path) for path in forbidden if path.exists()]
```

Update version tests to require:

```yaml
cursor_direct_provider:
  version: "2.0.0"
  omp_commit: "667111575ebba136dadfd6989379e7f67e0d40d9"
  agent_proto_blob: "766ee0c9419776c0c2f4d3d1cca53cc198a69840"
  update_gate: "canary_contract_suite"
```

- [ ] **Step 2: Run RED.**

```powershell
uv run pytest -p no:cacheprovider tests/test_cursor_direct_package.py tests/test_version_pins.py tests/test_package_structure.py -q
```

- [ ] **Step 3: Replace the environment and OpenAPI contracts.**

First copy the safe path-hydration and CLI-autostart intent from the user's
pre-existing `cursor/cursor-adapter.env.example` changes into
`cursor/cursor-direct.env.example`. Then remove the legacy example together
with the remaining Adapter artifacts; do not discard those semantics.

Document only:

- `HERMES_CURSOR_DIRECT_AUTOSTART`;
- `HERMES_CURSOR_DIRECT_NODE`;
- `HERMES_CURSOR_DIRECT_HOST=127.0.0.1`;
- `HERMES_CURSOR_DIRECT_PORT=8764`;
- `HERMES_CURSOR_DIRECT_KEY_FILE`;
- `CURSOR_ACCESS_TOKEN_FILE`;
- `CURSOR_REFRESH_TOKEN_FILE`;
- `HERMES_CURSOR_DIRECT_DIAGNOSTICS_FILE`; and
- time/size/concurrency limits.

The new OpenAPI contract defines health, model listing, streaming chat
completions, stable error codes, and `hermes_session_id`; it removes textual
nonce/tool headers and Adapter/proxy terminology.

- [ ] **Step 4: Remove legacy source, archives, hooks, services, and tests.**

Use patch-based file deletion for tracked text/binary metadata and remove the
tracked proxy archives only after verifying their exact repository paths.
Replace old adapter/proxy tests with the direct tests; do not weaken raw-ID,
classification, loopback, credential, size, timeout, or failure-closed
coverage.

- [ ] **Step 5: Update configuration, version lock, validators, and canary.**

Keep `config/models.yml` on loopback port 8764 but identify it as the direct
provider. Make `scripts/cursor_canary.py` verify health identity, dynamic
models, multiple SSE chunks, and stable error codes. Make artifact validation
check:

- pinned proto provenance;
- checked-in bundle and `npm run build:check`;
- absence of legacy proxy files;
- plugin version/health/API agreement; and
- direct provider version lock.

- [ ] **Step 6: Update architecture, requirements, traceability, deployment, and acceptance docs.**

Replace every operational claim that Cursor CLI owns a sandbox/tool boundary
with:

```text
Cursor AgentService requests execution -> bridge emits OpenAI tool_call ->
Hermes policy/tool executor runs it -> bridge returns ExecClientMessage.
```

Document that plugin autostart replaces the two systemd services. Retain
classification rules and raw-ID rejection.

- [ ] **Step 7: Run migration tests and search for stale runtime references.**

```powershell
uv run pytest -p no:cacheprovider tests/test_cursor_contracts.py tests/test_cursor_policy_transport.py tests/test_cursor_direct_package.py tests/test_version_pins.py tests/test_package_structure.py tests/test_deployment_contracts.py -q
rg -n "cursor-api-proxy|CURSOR_BRIDGE_USE_ACP|_consume_upstream_tool_stream|cursor-proxy-supervisor" -g "!docs/superpowers/**" .
```

Expected: tests PASS and the search returns no active runtime/config/doc
references.

- [ ] **Step 8: Commit migration.**

```powershell
git add -A -- cursor scripts api deployment tests config versions.lock.yml README.md requirements-index.yml traceability.md testing architecture 要件定義書
git commit -m "refactor: retire Cursor CLI proxy and Adapter"
```

---

### Task 12: Add installed Hermes acceptance evidence

**Files:**

- Create: `scripts/cursor_direct_acceptance.py`
- Create: `scripts/verify_installed_cursor_models.py`
- Modify: `testing/acceptance.md`
- Modify: `cursor/provider-plugin/cursor/README.md`
- Modify: `scripts/validate_artifacts.py`
- Test: `tests/test_cursor_direct_plugin_e2e.py`

**Interfaces:**

- Produces: a JSON evidence report with no prompt/tool content or credentials.
- Consumes: bridge diagnostic JSONL, Hermes `agent.log`, and non-interactive CLI
  stdout timing.

- [ ] **Step 1: Write failing acceptance-parser tests.**

Use synthetic diagnostics/Hermes logs and assert:

```python
report = audit_evidence(
    model_alias="cursor-model-composer-2-5@1",
    bridge_events=events,
    hermes_events=hermes_events,
)
assert report["hermes_tool"]["passed"] is True
assert report["wire_model"]["request_model_id"] == "wire-composer-2-5-202607"
assert report["streaming"]["delta_count"] >= 2
assert report["streaming"]["timestamps_are_distinct"] is True
assert report["cursor_native_execution"]["count"] == 0
```

Add a test that fails when only the final response exists or when a sidecar
execution event appears.

- [ ] **Step 2: Run RED.**

```powershell
uv run pytest -p no:cacheprovider tests/test_cursor_direct_plugin_e2e.py -q
```

- [ ] **Step 3: Implement content-free acceptance collection.**

The script:

1. records start monotonic/wall timestamps and log offsets;
2. invokes the exact Hermes executable with `chat -q`, `--cli`, provider
   `cursor`, target model, and a harmless deterministic terminal marker;
3. captures stdout incrementally with UTF-8 decoding and timestamps;
4. reads only new bridge/Hermes log entries by correlation/session ID;
5. verifies Hermes `agent.tool_executor` completion;
6. verifies bridge tool request -> OpenAI tool call -> Hermes result ->
   ExecClientMessage;
7. verifies dynamic wire request model ID;
8. verifies two pre-final text deltas with distinct timestamps; and
9. writes a redacted report under a caller-selected evidence directory.

Do not include the marker command, arguments, output, credentials, or response
body in the report.

- [ ] **Step 4: Add Grok 4.5 low mode.**

Run a separate non-tool prompt with
`cursor-model-cursor-grok-4-5-low@1`. Require non-empty final output and bridge
`text_delta` evidence. Fail if Hermes records an empty-response retry.

- [ ] **Step 5: Run test fixtures GREEN and commit.**

```powershell
uv run pytest -p no:cacheprovider tests/test_cursor_direct_plugin_e2e.py -q
git add scripts/cursor_direct_acceptance.py tests/test_cursor_direct_plugin_e2e.py testing/acceptance.md cursor/provider-plugin/cursor/README.md scripts/validate_artifacts.py
git commit -m "test: add installed Cursor direct acceptance audit"
```

---

### Task 13: Verify, install, and run the real Composer/Grok E2E

**Files:**

- Modify only if verification exposes a tested defect.
- Install artifact to:
  `C:\Users\issho\AppData\Local\hermes\plugins\model-providers\cursor`
- Write evidence under a new explicit subdirectory of `C:\tmp`.

**Interfaces:**

- Produces: final proof for every goal requirement.
- Consumes: committed plugin artifact and acceptance script.

- [ ] **Step 1: Run fresh runtime and focused suites.**

```powershell
npm ci --ignore-scripts
npm test
npm run build:check
uv run pytest -p no:cacheprovider tests/test_cursor_direct_package.py tests/test_cursor_direct_node.py tests/test_cursor_direct_plugin_e2e.py tests/test_cursor_provider_plugin.py tests/test_cursor_contracts.py tests/test_cursor_policy_transport.py -q
```

Expected: all PASS.

- [ ] **Step 2: Run repository validation and the fresh full suite.**

```powershell
uv run python scripts/validate_artifacts.py .
uv run pytest -p no:cacheprovider -q
git diff --check
```

Expected: validation passes, every collected test passes, and no diff errors.
If inaccessible historical pytest-temp directories still produce warnings,
use a fresh explicit temp base and report the environment warning separately
without treating skipped assertions as passing evidence.

- [ ] **Step 3: Request independent review.**

Use `superpowers:requesting-code-review` and give the reviewer:

- the confirmed design;
- this implementation plan;
- the full diff;
- focused/full test evidence;
- special attention requests for HTTP/2 lifecycle, pending tool correlation,
  secret handling, no sidecar execution, and migration completeness.

Resolve every valid finding with a failing test first and rerun affected suites.

- [ ] **Step 4: Build a clean install artifact and verify its contents.**

Copy only:

- `__init__.py`;
- `plugin.yaml`;
- `README.md`;
- `THIRD_PARTY_NOTICES.md`; and
- `runtime/dist/cursor-direct-bridge.mjs`.

Verify there is no `node_modules`, Cursor CLI archive, ACP patch, test fixture,
credential, or diagnostic log in the artifact.

- [ ] **Step 5: Install into Hermes with a recoverable backup.**

Resolve the exact existing plugin directory, copy it to a timestamped backup
under the Hermes plugin parent, install the new artifact, and verify file hashes.
Do not delete the backup during this task.

- [ ] **Step 6: Verify plugin discovery and dynamic models.**

`hermes model` is interactive and Hermes 0.19.0 has no `hermes models`
subcommand. Verify discovery non-interactively by loading the installed
provider profile in the Hermes virtualenv and calling its `fetch_models`
contract, then corroborate the same catalog through the authenticated bridge
`GET /v1/models`. The verification command must print only aliases and stable
wire IDs, never credentials.

Use an equivalent bounded script to:

```powershell
& 'C:\Users\issho\AppData\Local\hermes\hermes-agent\venv\Scripts\python.exe' scripts/verify_installed_cursor_models.py
```

Confirm Composer 2.5 and Grok 4.5 low readable aliases are listed by the direct
bridge and health identity is `hermes-cursor-direct`.

- [ ] **Step 7: Run Composer 2.5 non-interactive tool/streaming acceptance.**

Invoke `scripts/cursor_direct_acceptance.py` with:

- provider `cursor`;
- model `cursor-model-composer-2-5@1`;
- Hermes `chat -q ... --cli`;
- toolset `terminal`; and
- an explicit new evidence directory.

Require all four report checks:

```json
{
  "hermes_tool": {"passed": true},
  "cursor_native_execution": {"count": 0},
  "wire_model": {"passed": true},
  "streaming": {"passed": true}
}
```

- [ ] **Step 8: Run Grok 4.5 low regression acceptance.**

Require a non-empty response, at least one direct text delta, no empty-response
retry, and clean turn completion.

- [ ] **Step 9: Audit process/runtime removal.**

Verify no running process command line or installed plugin file references:

- Cursor Agent CLI;
- `cursor-api-proxy`;
- `cursor-proxy-supervisor`;
- `hermes_cursor_adapter.py`; or
- ACP.

- [ ] **Step 10: Perform the final requirement-by-requirement audit.**

Map authoritative evidence to:

1. Grok 4.5 low non-empty output;
2. Composer 2.5 Hermes tool execution;
3. zero Cursor-native execution;
4. exact Composer 2.5 wire request model;
5. incremental pre-final streaming;
6. no Cursor CLI/ACP/proxy dependency;
7. stable clean completion/error behavior;
8. focused/full tests;
9. artifact validation; and
10. installed plugin file hashes.

Do not claim completion for any row with indirect or missing evidence.

- [ ] **Step 11: Commit any final tested corrections and record completion.**

If verification required no corrections, do not create an empty commit. If it
did, list the exact tested paths from `git diff --name-only`, stage only those
paths, and commit with message `fix: close Cursor direct acceptance gaps`.

Then mark the persistent goal complete only after every audit row passes.
