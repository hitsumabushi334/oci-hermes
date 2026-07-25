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
5. Starts `node package/dist/cli.js` with `shell=False` and waits for `/v1/models`.
6. Terminates only the child process owned by this hook during shutdown or failed readiness.

A digest mismatch, unsafe archive, missing runtime dependency, or failed readiness check
fails gateway startup. The hook never falls back to an unverified archive or an external
proxy host.

## Environment

Only the following source variables are forwarded to the child:

- `CURSOR_API_KEY_FILE`: Cursor API key file consumed by the proxy.
- `CURSOR_BRIDGE_PORT`: optional local port override; default `8765`.
- `CURSOR_BRIDGE_VERBOSE`: optional diagnostic logging flag.
- `HOME`, `PATH`, and the explicitly documented bridge variables.

The hook forces loopback binding, Ask mode, chat-only workspace mode, no force mode,
no MCP approval, no content logging, and `telemetry-only` sanitization. The Hermes
adapter credential (`HERMES_CURSOR_ADAPTER_KEY`) is never forwarded to the proxy.

The Cursor provider plugin and Adapter remain separate installables. Install
`cursor/provider-plugin/cursor/` under `$HERMES_HOME/plugins/model-providers/cursor/`
and configure the adapter URL/key as documented in `cursor/provider-plugin/cursor/README.md`.
Do not run a second proxy service on port `8765` unless it is the healthy listener this
hook is intentionally configured to reuse.
