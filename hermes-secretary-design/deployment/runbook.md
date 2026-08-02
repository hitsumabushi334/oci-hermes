# Hermes Secretary deployment runbook

## Shared temporal plugin

Every Profile must load the self-contained `secretary_time` plugin. Copy `plugins/secretary_time/` into `$HERMES_HOME/plugins/secretary_time/`, then enable it with `hermes plugins enable secretary_time`.

The plugin registers `secretary_current_datetime`. Calls default to `Asia/Tokyo`; pass an explicit IANA timezone only when the user requests another timezone. Verify with `hermes tools` and a live tool call before enabling Discord traffic.

## Discord prerequisites

Enable **Message Content Intent** in the Discord Developer Portal before routing production traffic:

1. Open the Bot application in the Developer Portal.
2. Go to **Bot → Privileged Gateway Intents**.
3. Turn **Message Content Intent** **ON**.

Without this intent, Hermes cannot read ordinary channel messages and the gateway will only see mentions. With the intent enabled, `general` and `calendar` are configured as **mention-free** channels via `discord.free_response_channels` (derived from `DISCORD_GENERAL_CHANNEL_ID` and `DISCORD_CALENDAR_CHANNEL_ID`). Other Discord routes keep `require_mention: true`.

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

Provider credentials are **profile-conditional**:

- **OpenCodex** is required only when generated profiles resolve to `opencodex` (the default registry).
- **Cursor Direct** is required only when generated profiles resolve to `cursor`.

## OpenCodex loopback provider

OpenCodex is a local loopback gateway on `127.0.0.1:10100`. Hermes uses
`HERMES_OPENCODEX_KEY` (or `HERMES_OPENCODEX_KEY_FILE`) as a Hermes-only local placeholder to satisfy the api_key runtime path — not a vendor credential and not an OpenCodex upstream/API auth token. Vendor upstream credentials are owned by OpenCodex itself.

### Install and init (distinguish installed vs authenticated)

1. **Pin install** the npm package from `versions.lock.yml` (currently `@bitkyc08/opencodex@2.9.1`) into `/opt/opencodex`:

   ```bash
   sudo npm install -g --prefix /opt/opencodex @bitkyc08/opencodex@2.9.1
   ```

   Install prefix is `/opt/opencodex`. Runtime state uses `OPENCODEX_HOME=/var/lib/opencodex` (same as the systemd unit). After install, `/opt/opencodex/bin/ocx` must exist. **Installed** means the binary and systemd unit are present; it does not mean upstream auth is complete.

2. **Initialize OpenCodex state** (interactive, as the `opencodex` user):

   ```bash
   sudo -u opencodex env OPENCODEX_HOME=/var/lib/opencodex /opt/opencodex/bin/ocx init
   sudo -u opencodex env OPENCODEX_HOME=/var/lib/opencodex /opt/opencodex/bin/ocx login
   ```

   `ocx init` prepares local state. `ocx login` completes vendor authentication. A host can be **installed** but **not authenticated** until `ocx login` succeeds.

3. **Enable the system unit** (installed by `deployment/oci/install.sh`):

   ```bash
   sudo systemctl daemon-reload
   sudo systemctl enable --now opencodex.service
   ```

4. **Health check** (process up):

   ```bash
   curl --fail http://127.0.0.1:10100/healthz
   ```

5. **Authenticated canary** (low-quota `POST /v1/responses`):

   ```bash
   curl --fail -X POST http://127.0.0.1:10100/v1/responses \
     -H "Authorization: Bearer ${HERMES_OPENCODEX_KEY}" \
     -H "Content-Type: application/json" \
     -d '{"model":"gpt-5.6-sol","input":"ping","max_output_tokens":1}'
   ```

   `/healthz` succeeding with a failed canary means **installed but NOT PASS for deploy-ready** until authentication is fixed.

6. **Hermes → OpenCodex E2E canary** (required; direct OpenCodex success is not enough):

   ```bash
   curl --fail -X POST "${HERMES_GATEWAY_BASE_URL:-http://127.0.0.1:8642}/v1/chat/completions" \
     -H "Authorization: Bearer ${API_SERVER_KEY}" \
     -H "Content-Type: application/json" \
     -d '{"model":"gpt-5.6-sol","messages":[{"role":"user","content":"Reply exactly OK"}],"stream":false,"max_tokens":16}'
   ```

   Expect HTTP 2xx and a non-empty `choices[0].message.content`. This path exercises
   Hermes → OpenCodex provider plugin → OpenCodex → upstream model.

OpenCodex health is independent of Cursor Direct on `127.0.0.1:8764`: an OpenCodex
failure must not block Cursor-only readiness, and a Cursor failure must not block
OpenCodex-only readiness.

The systemd unit runs `/opt/opencodex/bin/ocx start --port 10100` (not a separate standalone gateway binary).

## Cursor Direct provider (only when profiles resolve to cursor)

Install `cursor/provider-plugin/cursor/` under
`$HERMES_HOME/plugins/model-providers/cursor/` and copy the path-only values
from `cursor/cursor-direct.env.example` into Hermes' managed `.env`.

Set `HERMES_CURSOR_DIRECT_AUTOSTART=true`. Provider discovery starts the
checked-in Node bundle, verifies the exact `hermes-cursor-direct` health
identity, protocol version 1, and the SHA-256 of the invoked bundle. There is no
separate Cursor systemd service.

The bridge binds only to `127.0.0.1:8764`. A foreign listener, stale bundle,
missing credential path, startup timeout, or unavailable model leaves Cursor
aliases fail-closed without blocking OpenCodex-only profiles.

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
   the installed bundle digest (Cursor profiles only).
2. Authenticated `GET /v1/models` must list
   `cursor-model-composer-2-5@1` and no raw wire IDs (Cursor profiles only).
3. A non-interactive Hermes CLI turn must show more than one SSE content delta.
4. A forced file-read prompt must produce a Hermes `read_file` tool call and
   complete after the result is returned on the same Cursor stream.
5. RESTRICTED data remains denied for every external Cursor alias.

Keep the checked-in systemd units hardened. Enable `opencodex.service` when OpenCodex profiles are in use; the Cursor provider needs no additional service enablement beyond plugin autostart.
