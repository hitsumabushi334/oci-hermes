# Cursor Direct Hermes model-provider plugin

Hermes 0.22.4 model-provider plugin that connects directly to Cursor's
`AgentService` over HTTP/2 Connect + protobuf. The plugin owns a loopback
OpenAI-compatible bridge; Cursor never executes tools locally.

## Requirements

- Hermes CLI 0.22.4
- Node.js 20.11 or newer
- Cursor API-key file, or OAuth access-token and optional refresh-token files
- A random local bearer key stored in a file readable only by the current user

This implementation does not use the Cursor CLI or ACP. All model-requested
file, search, patch, and terminal operations are emitted as OpenAI tool calls
and executed only by Hermes.

## Install

Copy this directory, including `runtime/dist/cursor-direct-bridge.mjs`, to:

```text
$HERMES_HOME/plugins/model-providers/cursor/
```

Expected layout:

```text
cursor/
|-- __init__.py
|-- plugin.yaml
|-- README.md
`-- runtime/
    `-- dist/cursor-direct-bridge.mjs
```

Hermes discovers the plugin on the next provider load. No Hermes core edits are
required.

## Configuration

Set these file paths in Hermes' managed `.env`:

| Variable | Purpose |
|---|---|
| `HERMES_CURSOR_DIRECT_AUTOSTART` | Start the checked-in Node bridge during provider discovery; defaults to enabled when the key file is configured |
| `HERMES_CURSOR_DIRECT_NODE` | Optional Node executable path; defaults to `node` |
| `HERMES_CURSOR_DIRECT_HOST` | Loopback bind; defaults to `127.0.0.1` |
| `HERMES_CURSOR_DIRECT_PORT` | Loopback port; defaults to `8764` |
| `HERMES_CURSOR_DIRECT_KEY_FILE` | File containing the local loopback bearer key |
| `CURSOR_API_KEY_FILE` | Opaque Cursor API-key file; exchanged through Cursor's OAuth endpoint at startup without overwriting the source file |
| `CURSOR_ACCESS_TOKEN_FILE` | Alternative OAuth access-token file owned by the bridge |
| `CURSOR_REFRESH_TOKEN_FILE` | Optional OAuth refresh-token file; valid only with `CURSOR_ACCESS_TOKEN_FILE` |
| `HERMES_CURSOR_DIRECT_DIAGNOSTICS_FILE` | Optional content-free JSONL diagnostics path |

Only flags and file paths are hydrated from `.env`. Cursor API-key, access-token,
and refresh-token values are never copied into Hermes' environment or placed on
the Node command line. API keys follow OMP's `exchange_user_api_key` flow; the
returned OAuth tokens remain in the bridge process and the source key file is
not modified. The local bridge key is loaded for Hermes authentication but
is removed from the child-process environment; the child receives its key-file
path. Every loopback route, including `/health`, requires this bearer so a
foreign local listener cannot be mistaken for the managed runtime.

## Models and streaming

`GET /v1/models` is built from Cursor's live `GetUsableModels` response. Hermes
therefore selects readable aliases such as `cursor-model-composer-2-5@1` while
the bridge keeps the exact Cursor wire model ID internal. A content-free SHA-256
binding is exposed and logged to prove that the live alias maps to the wire ID
actually encoded in `AgentRunRequest`. Composer 2.5 is not rewritten to `auto`
or a raw model ID.

Alias input prefers `displayName`, `displayNameShort`, `displayModelId`, the
first upstream alias, then `modelId`. NFKD normalization removes combining marks,
lowercases ASCII, and collapses non-alphanumeric runs to hyphens. Slugs are not
truncated; an empty slug invalidates the catalog. Legacy dynamic hex aliases,
unknown aliases, and raw wire IDs are rejected.

Agent turns require streaming. Text and reasoning deltas are flushed as soon as
Cursor sends them. When Cursor requests a tool, the first Hermes response ends
with an ordinary OpenAI `tool_calls` delta; the next Hermes tool-result request
resumes the same Cursor HTTP/2 stream.

The provider name aliases `cursor-direct`, `cursor-proxy`, and `cursor-adapter`
remain accepted for configuration compatibility. They all resolve to this one
direct runtime.
