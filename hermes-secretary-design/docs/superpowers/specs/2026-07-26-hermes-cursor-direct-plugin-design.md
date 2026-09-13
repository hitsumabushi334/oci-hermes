# Hermes Cursor Direct Provider Plugin Design

- Date: 2026-07-26
- Status: Approved concept; awaiting written-spec review
- Target Hermes: 0.19.0
- Target verification model: Composer 2.5
- Reference implementation: Oh My Pi commit `667111575ebba136dadfd6989379e7f67e0d40d9`

## 1. Problem statement

The current Cursor integration is not a direct model-provider transport. It is a
multi-process compatibility chain:

```text
Hermes OpenAI client
  -> Python OpenAI-compatible adapter
  -> patched Cursor CLI / ACP proxy
  -> Cursor agent service
```

This chain has four observed failures.

1. Grok 4.5 low returns an empty assistant response.
2. Composer 2.5 invokes Cursor-owned Read/Shell tools instead of Hermes tools.
3. Tool-enabled responses are buffered and returned as one synthetic SSE chunk.
4. Process, encoding, sandbox, and protocol translation failures make the
   integration generally unstable.

### 1.1 Live reproduction evidence

The following tests were run against the installed Hermes 0.19.0 instance at
`C:\Users\issho\AppData\Local\hermes`.

| Session | Observation |
| --- | --- |
| `20260726_181721_e783de` | Grok 4.5 low produced `out=1` twice, but Hermes found neither content nor reasoning and ended with `response_len=0`. |
| `20260726_181959_f746b3` | Composer 2.5 described attempts to use Cursor Read and Shell, while Hermes recorded `tool_turns=0`. |
| `20260726_181550_356bbf` | Composer 2.5 did invoke Hermes `terminal`, but the terminal result reader raised a Windows cp932 `UnicodeDecodeError`. |

The batching behavior is also explicit in the current implementation:

- `cursor/adapter.py::_consume_upstream_tool_stream` consumes the complete
  upstream SSE response before parsing it.
- `CursorAdapter.process_chat` replaces that stream with one collected string.
- `cursor/adapter.py::_stream_response` synthesizes one content or tool-call
  event followed by a final event.

## 2. Goals

The replacement must:

1. connect directly to Cursor's AgentService using the OMP transport pattern;
2. ship entirely as a Hermes model-provider plugin, with no Hermes core patch;
3. remove all runtime dependence on Cursor CLI, ACP, and the patched proxy;
4. make Hermes the sole executor and policy owner for model-requested tools;
5. stream model text and reasoning deltas as they arrive;
6. select the exact dynamic Cursor wire model requested by the Hermes alias;
7. handle Grok 4.5 low without dropping its response;
8. preserve Cursor OAuth refresh, model discovery, heartbeat, KV/blob, and
   reconnect behavior required for stable AgentService operation;
9. provide deterministic diagnostics that prove tool ownership, model
   selection, and incremental streaming without logging credentials or prompt
   content; and
10. pass focused tests, the complete repository test suite, artifact
    validation, and installed Hermes CLI end-to-end verification.

## 3. Non-goals

- Modifying Hermes core to add a new in-process transport API.
- Executing Cursor native tools inside the plugin sidecar.
- Preserving the existing Cursor CLI archive download or patching mechanism.
- Treating `hermes -z` or `hermes chat -Q` as a streaming test. Both modes
  intentionally expose only the final response.
- Hard-coding a display model name as the Cursor wire model ID.

## 4. Constraints and architectural decision

Hermes model-provider plugins currently register a declarative
`ProviderProfile`. Client construction and streaming remain in Hermes'
`AIAgent`, so a plugin cannot replace the OpenAI transport directly.

The selected design therefore keeps the standard Hermes provider boundary but
makes the plugin own a stateful loopback transport process:

```mermaid
flowchart LR
    H["Hermes AIAgent"]
    P["Cursor provider plugin"]
    B["Plugin-owned direct bridge"]
    C["Cursor AgentService"]
    T["Hermes tool executor"]

    H -->|"OpenAI chat-completions SSE"| B
    P -->|"lifecycle, auth, model catalog"| B
    B <-->|"HTTP/2 Connect + protobuf"| C
    B -->|"OpenAI tool_calls"| H
    H --> T
    T -->|"tool result in next request"| H
    H -->|"correlated tool result"| B
```

The bridge is part of the plugin artifact and is not the legacy Cursor proxy:

- it does not launch or control Cursor CLI;
- it speaks Cursor's AgentService protocol directly;
- it never executes model-requested filesystem or shell operations;
- its OpenAI-compatible surface exists only because that is Hermes 0.19.0's
  stable provider boundary.

### 4.1 Considered alternatives

#### Hermes core transport extension

This would provide the cleanest in-process callback model, but it would require
a carried Hermes patch and would not be a self-contained plugin.

#### OMP-style sidecar that executes tools itself

This is simpler because the Cursor HTTP/2 stream can receive tool results
immediately. It is rejected because Hermes would no longer own tool execution,
approval, sandboxing, logging, and policy enforcement.

#### Selected: stateful tool-turn bridge

The plugin keeps the Cursor HTTP/2 stream open across multiple Hermes
chat-completion requests. Cursor tool requests are surfaced as OpenAI
`tool_calls`; the next Hermes request supplies the result, which the bridge
writes back into the still-open Cursor stream.

## 5. Plugin package

The replacement plugin directory contains:

```text
cursor/
  __init__.py
  plugin.yaml
  README.md
  runtime/
    package.json
    package-lock.json
    dist/
      cursor-direct-bridge.mjs
    src/
      server.mjs
      connect-client.mjs
      cursor-session.mjs
      model-catalog.mjs
      auth.mjs
      openai-sse.mjs
      tool-bridge.mjs
      diagnostics.mjs
    gen/
      agent_pb.mjs
```

The Node runtime is selected because:

- Node provides a native full-duplex HTTP/2 client;
- OMP's proven implementation is TypeScript/JavaScript and uses the same
  protobuf schema;
- the installed environment already has Node available;
- avoiding Cursor CLI removes its agent sandbox, ACP, and console encoding
  behavior even though the bridge itself is a Node process.

Runtime packages and generated protobuf code are pinned by the lockfile. The
checked-in `dist/cursor-direct-bridge.mjs` is a deterministic single-file
bundle containing the pinned protobuf runtime. The installation artifact must
be reproducible and must not run `npm install`, download dependencies, or fetch
and patch Cursor CLI on the user's machine. Source and lockfile builds are
verified in development and artifact validation.

## 6. Provider lifecycle

`__init__.py` remains a normal Hermes model-provider plugin.

1. Register the `cursor` `ProviderProfile`.
2. Load only non-secret runtime configuration into the Hermes process.
3. Start one detached bridge instance when the provider is first discovered.
4. Bind only to an IPv4 or IPv6 loopback address.
5. Protect the loopback API with a randomly generated local bearer key stored
   in a user-only file.
6. Probe a versioned health endpoint before publishing the provider as usable.
7. Reuse a healthy compatible bridge; reject a foreign or incompatible
   listener.
8. Record the bridge PID and protocol version for safe lifecycle management.
9. On version mismatch, fail closed rather than silently reusing an old
   runtime.

The plugin must report a clear provider-unavailable error when Node,
credentials, protobuf assets, or AgentService connectivity are unavailable.

## 7. Cursor authentication

The authentication implementation follows OMP's Cursor registry flow:

- PKCE login via `https://cursor.com/loginDeepControl`;
- polling via `https://api2.cursor.sh/auth/poll`;
- token exchange/refresh via
  `https://api2.cursor.sh/auth/exchange_user_api_key`;
- bearer authentication to `https://api2.cursor.sh`.

The non-interactive verification reuses an existing valid credential. An
expired credential may be refreshed without opening an interactive browser.
Credential values must never appear in:

- process arguments;
- Hermes or bridge logs;
- health responses;
- model catalog entries;
- exception messages; or
- test artifacts.

## 8. Cursor Connect transport

The bridge opens an HTTP/2 request to:

```text
POST https://api2.cursor.sh/agent.v1.AgentService/Run
content-type: application/connect+proto
connect-protocol-version: 1
authorization: Bearer <redacted>
x-ghost-mode: true
```

Each Connect envelope is decoded incrementally:

```text
1 byte flags | 4 byte big-endian length | protobuf payload
```

The request remains writable while response messages are read. The client
sends:

- the initial `AgentClientMessage.run_request`;
- `ExecClientMessage` tool results;
- `KvClientMessage` blob/KV results;
- interaction responses when supported; and
- a client heartbeat every five seconds while the turn is active.

The response parser handles:

- `InteractionUpdate`;
- `ExecServerMessage`;
- `KvServerMessage`;
- conversation checkpoint updates;
- interaction queries; and
- Connect end-stream and error envelopes.

A turn is successful only when a `turn_ended` update is observed and the
HTTP/2 stream ends cleanly. An HTTP end without `turn_ended` is an incomplete
turn and must be reported as retryable.

## 9. Model discovery and selection

The bridge calls
`/agent.v1.AgentService/GetUsableModels` over the same authenticated HTTP/2
transport.

Each model record retains separate identifiers:

- Hermes readable alias;
- Cursor display model ID/name; and
- Cursor `requestModelId`, which is authoritative on the wire.

Readable aliases are generated from `displayName`, `displayNameShort`,
`displayModelId`, the first upstream alias, then `modelId`, in that order. The
Node bridge applies NFKD normalization, strips combining marks, lowercases ASCII,
replaces non-`[a-z0-9]` runs with hyphens, and rejects an empty slug. Slugs are
not length-limited. Collisions are numbered after sorting by raw `modelId`.
Legacy dynamic hex aliases are not accepted; provider-name compatibility aliases
are handled separately by the Hermes Plugin.

For each `Run` request:

1. Resolve the Hermes alias only against the fresh authenticated and
   schema-validated bridge catalog.
2. Set both `AgentRunRequest.model_details` and
   `AgentRunRequest.requested_model`.
3. Put the catalog's `requestModelId` in `RequestedModel.model_id`.
4. Emit a content-free diagnostic event containing the Hermes alias,
   display ID, request ID, catalog generation, and request correlation ID.

Unknown or stale aliases fail closed. They must never fall back to Cursor's
default model.

## 10. OpenAI request conversion

For a new Hermes turn, the bridge:

1. validates the OpenAI request and local bearer key;
2. separates system, user, assistant, tool-call, and tool-result messages;
3. constructs Cursor conversation state and action messages;
4. converts every supplied Hermes function schema into a Cursor MCP tool
   definition;
5. consumes the Hermes `session_id` injected by the profile's
   `build_extra_body` hook and includes only safe request-context metadata;
6. resolves the exact model IDs from the current catalog; and
7. opens the Cursor `Run` stream.

The bridge must not use process-global current-directory state as a
cross-session workspace authority. Relative native-tool paths are forwarded to
Hermes, whose per-task file/terminal environment resolves them. If an explicit
workspace root is available from a session-scoped field, it may be included
after validation; otherwise it is omitted.

No textual nonce envelope or prompt-based tool protocol is used.

## 11. Streaming conversion

`InteractionUpdate` messages are converted immediately:

| Cursor update | OpenAI SSE output |
| --- | --- |
| `text_delta` | `choices[0].delta.content` |
| `thinking_delta` | `choices[0].delta.reasoning_content`, which Hermes 0.19.0 consumes during streaming |
| token usage delta | accumulated usage metadata |
| `turn_ended` | final chunk with `finish_reason=stop` |
| heartbeat | no user-visible chunk |

The bridge writes and flushes one downstream SSE event for each received model
delta. It must not wait for the full Cursor response, parse a textual tool
envelope, or synthesize one combined content event.

Streaming diagnostics record monotonic timestamps and byte counts only. The
acceptance test requires at least two non-empty content deltas at distinct
timestamps before the final event.

## 12. Hermes-owned tool bridge

### 12.1 Authority

`ExecServerMessage` is the authoritative execution request. Tool-call
interaction updates may be used for display/correlation but must not cause
duplicate execution.

The bridge itself is forbidden from:

- reading or writing the requested path;
- spawning the requested shell command;
- invoking a network tool requested by the model; or
- bypassing Hermes approval or sandbox policy.

### 12.2 MCP tools

Hermes OpenAI function definitions are advertised to Cursor as MCP tools.
When Cursor sends `mcp_args`:

1. resolve `tool_name` against the exact tools supplied by Hermes;
2. decode its arguments;
3. create an OpenAI tool-call ID mapped to the Cursor exec ID and tool-call ID;
4. stream the OpenAI `tool_calls` delta;
5. end that downstream response with `finish_reason=tool_calls`; and
6. leave the Cursor HTTP/2 stream open and waiting.

### 12.3 Cursor native tools

Cursor may still request native exec operations. They are translated into
Hermes tools by capability, never executed locally:

| Cursor request | Preferred Hermes tool |
| --- | --- |
| `read_args` | `read_file` |
| `grep_args` | `search_files` with `target=content` |
| `ls_args` / glob | `search_files` with `target=files` |
| `write_args` | `write_file` or `patch`, based on operation semantics |
| `shell_args` / `shell_stream_args` | `terminal` |
| `delete_args` | guarded `terminal` call when available; otherwise an explicit unsupported result |
| `diagnostics_args` | matching advertised diagnostic tool, otherwise an explicit unsupported result |
| `mcp_args` | exact advertised Hermes function |

Mapping is allowed only when the target Hermes tool appears in the current
request. Missing capabilities produce a structured Cursor error result; they
must not trigger a sidecar fallback.

### 12.4 Suspend and resume

Each active Cursor run has this state machine:

```mermaid
stateDiagram-v2
    [*] --> Running
    Running --> ToolPending: ExecServerMessage
    ToolPending --> AwaitingHermes: emit OpenAI tool_calls
    AwaitingHermes --> Running: correlated tool result
    Running --> Ended: turn_ended + clean HTTP end
    Running --> Failed: timeout / protocol error
    AwaitingHermes --> Failed: result TTL / disconnect
    Ended --> [*]
    Failed --> [*]
```

When Hermes sends the next chat-completion request:

1. locate the pending run by the unguessable bridge call ID;
2. verify Hermes session ID, model, conversation fingerprint, expected tool
   name, and result role;
3. claim the pending result exactly once;
4. encode the appropriate `ExecClientMessage`;
5. write it into the existing Cursor HTTP/2 request;
6. attach the new downstream SSE response to the resumed run; and
7. continue forwarding deltas.

Unknown, duplicate, expired, or mismatched results fail closed.

## 13. State, concurrency, and recovery

The bridge maintains an in-memory pending-run ledger with:

- correlation ID;
- Hermes session ID;
- Cursor conversation and exec IDs;
- selected display and request model IDs;
- tool-call mapping;
- Cursor HTTP/2 stream handle;
- latest checkpoint and KV state;
- downstream attachment state;
- monotonic activity timestamps; and
- explicit lifecycle state.

Safeguards:

- bounded active-run count;
- bounded decoded frame and accumulated tool-argument sizes;
- first-event and idle timeouts;
- no idle timeout while waiting on an active Hermes tool within its TTL;
- five-second heartbeat;
- single-claim tool results;
- cancellation when the Hermes client disconnects before a resumable tool
  boundary;
- clean failure of every pending request if the sidecar exits; and
- no automatic replay of non-idempotent tool results.

## 14. KV, blob, and checkpoint handling

Cursor KV/blob requests are protocol support operations, not model-requested
Hermes tools. The bridge handles them internally with a bounded per-run store.

- Validate IDs and lengths before allocation.
- Cap total bytes per run.
- Expire data with the run ledger.
- Retain the latest conversation checkpoint needed for tool continuation.
- Never persist prompt or tool content in diagnostic logs.

## 15. Error behavior

Errors are classified as:

- authentication;
- catalog/model resolution;
- Connect/protobuf compatibility;
- incomplete stream;
- pending tool mismatch/expiry;
- Cursor upstream availability; and
- local bridge lifecycle.

OpenAI-compatible error bodies include a stable code and retryability flag.
Credential, prompt, response, and tool-result bodies are redacted.

Grok 4.5 low is not treated specially by model name. Its fix is structural:
all supported `AgentServerMessage` text/reasoning updates are decoded directly,
instead of depending on Cursor CLI's final OpenAI-style text conversion.

## 16. Diagnostics and acceptance evidence

The bridge exposes an opt-in content-free JSONL diagnostic sink. Required
events include:

- `run_started`;
- `model_resolved`;
- `cursor_frame_received`;
- `sse_delta_flushed`;
- `cursor_tool_requested`;
- `hermes_tool_call_emitted`;
- `hermes_tool_result_forwarded`;
- `turn_ended`; and
- `run_failed`.

Every event includes a correlation ID and monotonic timestamp. Tool names and
model IDs may be logged; arguments, results, credentials, and message content
may not.

The final installed E2E must prove:

1. **Hermes tool ownership**
   - Composer 2.5 requests a deterministic harmless tool action.
   - Hermes `agent.tool_executor` records the tool completion.
   - Bridge events show request -> OpenAI tool call -> Hermes result ->
     `ExecClientMessage`.
   - No sidecar path that executes a model-requested filesystem or shell
     operation exists or is invoked.
2. **Correct model**
   - Hermes selects the Composer 2.5 readable alias.
   - `model_resolved` records the corresponding dynamic
     `requestModelId`.
   - The encoded `AgentRunRequest.requested_model.model_id` matches it.
3. **Incremental streaming**
   - `hermes chat -q ... --cli` is used without `-Q`.
   - At least two non-empty content deltas are flushed before the final event.
   - Their monotonic timestamps differ.
4. **Grok regression**
   - Grok 4.5 low produces a non-empty assistant response.
5. **Stability**
   - no Cursor CLI/ACP process is launched;
   - no cp932 reader exception occurs;
   - a dropped or incomplete Cursor stream becomes a bounded retryable error,
     not a silent empty response.

## 17. Test strategy

Implementation follows TDD.

### Unit tests

- Connect envelope encode/decode and partial-frame handling.
- Protobuf message conversion.
- dynamic display/request model mapping.
- OpenAI SSE delta formatting.
- native and MCP tool mapping.
- pending-result correlation, single claim, mismatch, and expiry.
- redaction and bounded diagnostics.

### Contract tests

A local fake HTTP/2 Cursor AgentService will exercise:

- multiple text deltas;
- thinking and usage deltas;
- MCP tool suspend/resume;
- Cursor native Read/Shell translation;
- KV/blob requests;
- heartbeat;
- clean and incomplete turn endings;
- authentication and protocol errors; and
- Grok-like minimal delta sequences.

### Integration tests

- plugin discovery and lifecycle;
- loopback authentication and foreign-listener rejection;
- dynamic `/models`;
- Hermes-style first request, tool result continuation, and final response;
- bridge restart and stale-ledger behavior; and
- proof that no Cursor CLI path or archive is required.

### Final verification

1. focused new tests;
2. existing Cursor/provider tests updated for the direct plugin;
3. full `uv run pytest -p no:cacheprovider -q`;
4. `uv run python scripts/validate_artifacts.py .`;
5. install to `C:\Users\issho\AppData\Local\hermes`;
6. installed Hermes non-interactive Composer 2.5 E2E;
7. installed Grok 4.5 low regression E2E; and
8. requirement-by-requirement evidence audit.

## 18. Migration

The migration removes or retires:

- Cursor CLI archive pinning and extraction;
- the ACP proxy patch;
- the adapter textual tool protocol;
- the adapter's buffered SSE synthesis;
- proxy/adapter dual-process supervision; and
- legacy configuration that exists only for those components.

The provider name and readable model aliases remain stable where possible.
Obsolete variables produce explicit migration warnings rather than silently
changing behavior.

## 19. Security

- Bind loopback only and authenticate every local request.
- Store local and Cursor credentials in user-only files.
- Never place secrets in command-line arguments.
- Reject foreign listeners and incompatible health versions.
- Validate protobuf/Connect frame sizes before allocation.
- Treat all Cursor tool arguments as untrusted.
- Execute tools only through Hermes' registered tool executor.
- Preserve Hermes approval, sandbox, path, and command guards.
- Do not log prompts, response text, tool arguments, or tool results by
  default.

## 20. References

- OMP Cursor provider:
  `packages/ai/src/providers/cursor.ts` at
  `667111575ebba136dadfd6989379e7f67e0d40d9`
- OMP Cursor OAuth registry:
  `packages/ai/src/registry/oauth/cursor.ts` at the same commit
- OMP Cursor protocol:
  `packages/ai/src/providers/cursor/proto/agent.proto` at the same commit
- OMP Cursor native-tool tests:
  `packages/coding-agent/test/cursor-exec.test.ts` at the same commit
- Hermes provider profile:
  `C:\Users\issho\AppData\Local\hermes\hermes-agent\providers\base.py`
- Existing adapter:
  `cursor/adapter.py`
- Existing provider plugin:
  `cursor/provider-plugin/cursor/__init__.py`
