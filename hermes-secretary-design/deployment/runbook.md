# Hermes Secretary deployment runbook

## Shared temporal plugin

Every Profile must load the self-contained `secretary_time` plugin. Copy `plugins/secretary_time/` into `$HERMES_HOME/plugins/secretary_time/`, then enable it with `hermes plugins enable secretary_time`.

The plugin registers `secretary_current_datetime`. Calls default to `Asia/Tokyo`; pass an explicit IANA timezone only when the user requests another timezone. Verify with `hermes tools` and a live tool call before enabling Discord traffic.


## Model/provider registry

The model and provider Source of Truth is `config/models.yml`; profile inheritance
and routing come from `config/profiles.yml`, and toolsets come from
`config/toolsets.yml`. Every profile inherits `profile_model_defaults`, with
`profile_model_overrides` applied only where declared. `HERMES_MODEL` is not
required. Change `model_aliases.*.upstream_model` in `models.yml` instead of
setting a model environment variable.

Only the registered `opencodex` and `cursor` providers are valid. Preflight
resolves each profile's effective alias through the provider registry and fails
closed for unknown aliases, disabled providers, classification mismatches, or
provider typos. `HERMES_MODEL`, `HERMES_MODEL_PROVIDER`, `OPENAI_BASE_URL`, and
`HERMES_CUSTOM_PROVIDERS_JSON` are legacy overrides, not the normal source of
truth. If present, they are validated only as an explicit legacy path after
registry resolution.

OpenCodex is a local loopback provider on `127.0.0.1:10100`; verify it separately:

```bash
curl --fail http://127.0.0.1:10100/healthz
```

Its health is independent of Cursor Direct on `127.0.0.1:8764`: an OpenCodex
failure must not block Cursor-only readiness, and a Cursor failure must not block
OpenCodex-only readiness. Do not place upstream vendor credentials in the
gateway environment; `HERMES_OPENCODEX_KEY` is only the local loopback key when
the provider requires one.

## Cursor Direct provider

Install `cursor/provider-plugin/cursor/` under
`$HERMES_HOME/plugins/model-providers/cursor/` and copy the path-only values
from `cursor/cursor-direct.env.example` into Hermes' managed `.env`.

Set `HERMES_CURSOR_DIRECT_AUTOSTART=true`. Provider discovery starts the
checked-in Node bundle, verifies the exact `hermes-cursor-direct` health
identity, protocol version 1, and the SHA-256 of the invoked bundle. There is no
separate Cursor systemd service.

The bridge binds only to `127.0.0.1:8764`. A foreign listener, stale bundle,
missing credential path, startup timeout, or unavailable model leaves Cursor
aliases fail-closed without blocking the primary Opencodex/builtin provider.

## Tool boundary

```text
Cursor AgentService requests execution -> bridge emits OpenAI tool_call ->
Hermes policy/tool executor runs it -> bridge returns ExecClientMessage.
```

The bridge never imports a filesystem or subprocess executor. Logs and JSONL
diagnostics are content-free and must not contain prompts, tool results, or
credential values.

## Verification

1. `GET /health` must return service `hermes-cursor-direct`, protocol 1, and
   the installed bundle digest.
2. Authenticated `GET /v1/models` must list
   `cursor-model-composer-2-5@1` and no raw wire IDs.
3. A non-interactive Hermes CLI turn must show more than one SSE content delta.
4. A forced file-read prompt must produce a Hermes `read_file` tool call and
   complete after the result is returned on the same Cursor stream.
5. RESTRICTED data remains denied for every external Cursor alias.

Keep the three ordinary Hermes services hardened with the checked-in systemd
units. The Cursor provider needs no additional service enablement.
