# Cursor proxy startup hook

This Hermes Gateway hook starts the pinned, offline `cursor-api-proxy` runtime before
Cursor Adapter traffic is used.

## Install

Copy this directory to:

```text
$HERMES_HOME/hooks/cursor-proxy-supervisor/
```

The hook requires Node.js 18 or newer on `PATH`. It does not run npm, contact the
network, or install packages at startup. `proxy/cursor-api-proxy-runtime-1.2.0.tgz`
is the runtime bundle and contains `package/dist/cli.js` plus the statically imported
`chrome-launcher` dependency tree. `proxy/archive.sha512` is the only archive digest
used by the hook. The upstream npm archive is retained beside it only as provenance;
it is not launched directly.

## Startup contract

On `gateway:startup`, the hook:

1. Reuses a healthy `127.0.0.1:8765` listener when one already exists.
2. Otherwise verifies the runtime archive SHA-512 digest.
3. Rejects links, devices, FIFOs, absolute paths, and traversal members before extraction.
4. Extracts atomically into `$HERMES_CURSOR_PROXY_CACHE/<digest>` or
   `~/.cache/hermes-secretary/cursor-api-proxy/<digest>`.
5. Reads `CURSOR_API_KEY_FILE`, strips the trailing newline, and sets child-only
   `CURSOR_API_KEY` and `CURSOR_AUTH_TOKEN` from that secret.
6. Starts `node package/dist/cli.js` with `shell=False` and waits for a strict
   `/v1/models` health response.
7. Terminates only the child process owned by this hook during shutdown or failed readiness.
8. Writes Cursor provider availability to the state file API.

A digest mismatch, unsafe archive, missing runtime dependency, unreadable API key file,
or failed readiness check marks Cursor aliases unavailable. The Gateway continues
running; there is no implicit fallback to another provider.

## Alias fail-closed

Proxy失敗時の挙動:

- Cursor Aliasは選択不能になる（`available=false` を state file へ書き込む）
- Gatewayは継続する
- 暗黙Fallbackは行わない
- unavailable 状態を state file で明示する

Provider availability state path resolution:

1. `HERMES_CURSOR_PROVIDER_AVAILABILITY_FILE` when set
2. otherwise `$HERMES_HOME/state/cursor-provider-availability.json`
3. otherwise `~/.cache/hermes-secretary/cursor-provider-availability.json`

## Environment

Only the following source variables are forwarded to the child:

- `CURSOR_API_KEY_FILE`: Cursor API key file consumed by the proxy.
- `CURSOR_BRIDGE_PORT`: optional local port override; default `8765`.
- `HERMES_CURSOR_MAX_TURN_SECONDS` / `CURSOR_BRIDGE_TIMEOUT_MS`: paired via
  `cursor/timeout_contract.py` (`bridge_ms = turn_seconds * 1000`, max 900000). When
  `CURSOR_BRIDGE_TIMEOUT_MS` is omitted, the supervisor derives `turn_seconds * 1000`
  and injects it into the child. A bridge timeout shorter than the adapter turn window
  is rejected at startup.
- `CURSOR_BRIDGE_VERBOSE`: optional diagnostic logging flag.
- `HOME`, `PATH`, and the explicitly documented bridge variables.

The hook forces loopback binding, Ask mode, chat-only workspace mode, no force mode,
no MCP approval, no content logging, and `telemetry-only` sanitization. The Hermes
adapter credential (`HERMES_CURSOR_ADAPTER_KEY`) is never forwarded to the proxy.
Child startup reads `CURSOR_API_KEY_FILE` and injects `CURSOR_API_KEY` and
`CURSOR_AUTH_TOKEN`; the adapter key is never passed through.

The Cursor provider plugin and Adapter remain separate installables. Install
`cursor/provider-plugin/cursor/` under `$HERMES_HOME/plugins/model-providers/cursor/`
and configure the adapter URL/key as documented in `cursor/provider-plugin/cursor/README.md`.
Do not run a second proxy service on port `8765` unless it is the healthy listener this
hook is intentionally configured to reuse.

## Hermes startup coupling

On Gateway startup the hook starts/reuses the proxy first, then starts/reuses
`HERMES_CURSOR_ADAPTER_PORT` (default `8764`) when `HERMES_CURSOR_ADAPTER_KEY_FILE is configured unless HERMES_CURSOR_ADAPTER_AUTOSTART=false`. The adapter process is health-checked against `/health` and
is tracked together with the proxy for shutdown. A failed adapter bootstrap marks Cursor
unavailable without blocking the Gateway.

The child proxy is forced through ACP (`CURSOR_BRIDGE_USE_ACP=true`) and the extracted pinned
runtime receives a fail-closed native-tool deny policy. The supervisor also patches ACP model
resolution so Cursor's wire `modelId` is matched independently from its display name, following
OMP's model contract. This is the CLI equivalent of OMP's provider-side tool boundary: Cursor
never becomes the Hermes Tool executor.

Startup coupling: the hook starts or reuses the Adapter when HERMES_CURSOR_ADAPTER_KEY_FILE is configured. Set HERMES_CURSOR_ADAPTER_AUTOSTART=false to opt out.

## CLI without Gateway

Set `HERMES_CURSOR_CLI_AUTOSTART=true` and install the provider plugin.
Keep this separate from `HERMES_CURSOR_ADAPTER_AUTOSTART`; the latter controls only the Gateway hook. During provider discovery, the plugin starts
`runtime_supervisor.py` as a detached foreground child, waits for Adapter `/health`, and then
continues model discovery. `HERMES_CURSOR_RUNTIME_SUPERVISOR_SCRIPT` may override the script
path; by default it is resolved under `$HERMES_HOME/hooks/cursor-proxy-supervisor/`.
