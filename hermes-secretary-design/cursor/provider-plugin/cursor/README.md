# Cursor Hermes model-provider plugin

Drop-in Hermes 0.19.0 model-provider plugin that routes chat-completions traffic to the
local Hermes Cursor Adapter.

## Install

Copy this directory to:

```text
$HERMES_HOME/plugins/model-providers/cursor/
```

Expected layout:

```text
cursor/
├─ __init__.py
├─ plugin.yaml
└─ README.md
```

Hermes discovers the plugin on the next provider load. No Hermes core edits are required.

## Required environment

| Variable | Purpose |
|---|---|
| `HERMES_CURSOR_ADAPTER_KEY` | Bearer token for the loopback adapter (`/v1/chat/completions`) |
| `HERMES_CURSOR_ADAPTER_BASE_URL` | Optional override for the adapter OpenAI base URL (defaults to `http://127.0.0.1:8764/v1`) |

The real Cursor API key stays on `cursor-api-proxy` only. Hermes never receives it.

Set the adapter key in the environment or via your secret manager before selecting a Cursor
alias in `models.yml`.

## Certified policy aliases

The plugin exposes only certified policy aliases for catalog fallback and auxiliary tasks:

- `cursor-auto@1`
- `cursor-confidential@1`

Raw Cursor model IDs are not published through this plugin. Adapter certification and
classification enforcement remain in the Hermes model-policy guard and adapter catalog.

## Capabilities

- Transport: `chat_completions`
- Vision: unsupported (`supports_vision=false`)
- Model catalog: resolved from `{HERMES_CURSOR_ADAPTER_BASE_URL or base_url}/models`
