# Hermes Secretary v3 deployment runbook

This runbook deploys the Hermes 0.21.2 (`2026.9.11`, commit
`939e45c91d751fadd94dcd1b873ac3cb44846213`) gateway with the oci-hermes policy
layer. Hermes owns Bot profiles, Bot Chat sessions, `state.db`, memory, tools,
delegation, Kanban, cron, and gateway multiplexing. oci-hermes owns policy,
governance, approvals, domain boundaries, cross-Bot identity, and audit data.

## Topology and service boundary

Use one multiplexed Hermes gateway in OCI:

```text
Discord -> Hermes Gateway (all Bots + native routing + Kanban dispatch)
                    |
                    +-> message_specialist policy bridge -> Hermes CLI Bot Chat
                    +-> Hermes-native delegation / MoA / Kanban
                    +-> Cross-Bot Resource Identity Registry (identity only)
```

`message_specialist` is an auxiliary bridge for Discord and other non-Bot-Chat
callers. It validates the caller and target against `policy/profiles.yml`, then
delivers a query to the target's canonical Bot Chat session with the official
Hermes CLI. It does not call a private HTTP run endpoint, create an agent loop,
or write Hermes `state.db`.

The canonical delivery command is:

```bash
"${HERMES_BIN:-hermes}" -p TARGET chat --in ~ -c "Bot Chat" \
  --create-if-missing -Q --query-file FILE
```
For the discussion flow, the bridge target is restricted to `discussion_moa`;
`discussion_moa` itself has no bridge capability and can only run Hermes-native
MoA.

The bridge receives `HERMES_HOME`, `HERMES_BIN` (default `hermes`), and a
bounded timeout from the service environment. Target and caller authorization
comes from policy, not from an environment allowlist or an API URL.

The OCI deployment does not add a peer process for in-OCI profile delivery.
`hermes peer` is reserved for a machine/gateway boundary. The profile manager
unit remains a thin policy wrapper: it renders or applies policy-controlled
configuration and approval state, but it is not a second Bot runtime or a
second profile registry. Hermes and its `$HERMES_HOME` remain the runtime
source of truth.

Required systemd units are:

- `hermes-secretary-minimal.service` (or the equivalent
  `hermes-gateway.service`) — the single Hermes multiplex gateway.
- `hermes-profile-manager.service` — policy wrapper only.
- `hermes-shared-reference.service` — cross-Bot resource identity registry only.
- `opencodex.service` — only when a resolved profile uses OpenCodex.
- `hermes-secretary-calendar-retention.timer` — calendar reference retention.

Keep all units hardened with `NoNewPrivileges`, `PrivateTmp`,
`ProtectSystem=strict`, `ProtectHome`, `RestrictSUIDSGID`, and
`LockPersonality`. Never expose a privileged shell, OCI IAM mutation, or the
Docker socket to General.

## Host prerequisites

1. OCI Ubuntu ARM64 instance, preferably Ampere A1 Flex, with a fixed public IP.
2. Hermes 0.21.2 installed at `/opt/hermes/venv` (the installer does not
   install the Hermes distribution).
3. Python 3 for the oci-hermes preflight and calendar tools.
4. Node.js 20.11 or later only when profiles resolve to Cursor. The
   `HERMES_CURSOR_DIRECT_NODE` setting must resolve to an executable.
5. Google Calendar service-account access when `CALENDAR_PROVIDER=google`.
6. Discord permissions for View Channel, Send Messages, Read Message History,
   and Create Public Threads when auto-threading is enabled.

Copy `deployment/oci/gateway.env.example` to
`/etc/hermes-secretary/gateway.env`, set mode 0600, and provide values through
that file. Keep credential contents in `/etc/hermes-secrets/` and reference
only paths from the environment file.

```bash
sudo install -d -m 0750 /etc/hermes-secretary
sudo cp hermes-secretary-design/deployment/oci/gateway.env.example \
  /etc/hermes-secretary/gateway.env
sudo chmod 600 /etc/hermes-secretary/gateway.env
sudoedit /etc/hermes-secretary/gateway.env
```

The environment file needs `HERMES_HOME`, `HERMES_BIN`, Discord channel IDs,
`HERMES_TIMEZONE`, and the provider/domain values required by the profiles that
are actually enabled. Do not add an API key or loopback URL for profile
messaging; the bridge uses the official CLI and the Hermes home directory.

## Install and bootstrap

Install the pinned package and copy the design assets:

```bash
sudo hermes-secretary-design/deployment/oci/install.sh
```

The installer copies the policy/config overlay, domain plugins, and provider
plugins. It never overwrites operator-managed Bot prompt files. It installs
profile assets for every profile declared by `config/profiles.yml`, including
`worker`, and renders initial Hermes configuration from the overlay.

The worker is the durable orchestrator. Enable Hermes Kanban dispatch in the
single gateway and use the Hermes-managed `~/.hermes/kanban.db`; do not add an
oci-hermes Kanban database or a worker-side agent loop. Worker has no Calendar,
Gmail, or other business credential scope.

The `discussion_moa` Bot is internal and MoA-only. It receives no web,
browser, shell, business credential, shared-reference write, or specialist
message capability. A discussion flow uses Hermes-native MoA and returns to
`discussion` for the user-facing answer.

## Discord prerequisites

Enable **Message Content Intent** in the Discord Developer Portal before
routing production traffic:

1. Open the Bot application in the Developer Portal.
2. Open **Bot -> Privileged Gateway Intents**.
3. Turn **Message Content Intent** **ON**.

Without this intent, ordinary channel messages are not available and only
mentions may reach the gateway. `general` and `calendar` can be configured as
mention-free channels; all other routes should retain `require_mention: true`.

The configured channel names are policy binding names. Actual Discord IDs stay
in environment or generated runtime configuration and are not policy identity
keys.

## Provider setup

### OpenCodex (conditional)

When profiles resolve to `opencodex`, install the pinned package from
`versions.lock.yml` and authenticate it as its service user:

```bash
sudo npm install -g --prefix /opt/opencodex @bitkyc08/opencodex@2.9.1
sudo -u opencodex env OPENCODEX_HOME=/var/lib/opencodex /opt/opencodex/bin/ocx init
sudo -u opencodex env OPENCODEX_HOME=/var/lib/opencodex /opt/opencodex/bin/ocx login
sudo systemctl daemon-reload
sudo systemctl enable --now opencodex.service
curl --fail http://127.0.0.1:10100/healthz
curl --fail http://127.0.0.1:10100/v1/responses
```

`HERMES_OPENCODEX_KEY` is a Hermes-local placeholder for the provider
runtime. It is not an upstream vendor credential. A healthy process without a
successful authenticated canary is not deploy-ready. OpenCodex health is
independent of Cursor Direct health.

### Cursor Direct (conditional)

When profiles resolve to `cursor`, install
`cursor/provider-plugin/cursor/` under
`${HERMES_HOME}/plugins/model-providers/cursor/` and provide exactly one
upstream credential file: `CURSOR_API_KEY_FILE` or
`CURSOR_ACCESS_TOKEN_FILE`. Set `HERMES_CURSOR_DIRECT_AUTOSTART=true`.

The provider plugin starts the checked-in Node bridge on loopback, verifies the
`hermes-cursor-direct` health identity, protocol version, and bundle digest.
There is no separate Cursor systemd unit, proxy, or adapter. A foreign listener,
missing credential path, stale bundle, or startup timeout fails closed.

The tool boundary is:

```text
Cursor AgentService requests execution -> bridge emits OpenAI tool_call ->
Hermes policy/tool executor runs it -> bridge returns ExecClientMessage.
```

The bridge does not import a filesystem or subprocess executor. Diagnostics are
content-free and must not contain prompts, tool results, or credential values.

## Calendar and shared reference

With `CALENDAR_PROVIDER=google`, install the Google auth dependency in the
Hermes environment and provide the service-account JSON at the path in
`GOOGLE_SERVICE_ACCOUNT_FILE`. For a disposable smoke test, use
`CALENDAR_PROVIDER=fake` and `CALENDAR_REFERENCE_DB=:memory:`; fake state is
lost on restart and is not a production readiness check.

Every business Bot uses `secretary_current_datetime` for explicit timezone,
date, and weekday anchoring. `discussion_moa` is the sole exception because
its tool inventory is MoA-only.

The shared-reference service is a Cross-Bot Resource Identity Registry. It
stores identity and provenance needed to resolve a resource across Bots; it is
not a transcript or conversation-memory store. Intra-Bot continuity belongs to
Hermes Bot Chat sessions and memory. Re-fetch Google/Gmail truth before a
destructive operation.

Install and enable calendar retention:

```bash
sudo systemctl enable --now hermes-secretary-calendar-retention.timer
sudo systemctl list-timers hermes-secretary-calendar-retention.timer
```

## Verification

Run the package smoke test after installation:

```bash
sudo hermes-secretary-design/deployment/oci/smoke-test.sh
```

Then inspect the single gateway and policy wrapper:

```bash
sudo systemctl status hermes-secretary-minimal.service
sudo systemctl status hermes-profile-manager.service
sudo journalctl -u hermes-secretary-minimal.service -f
```

Confirm the following before enabling production traffic:

- Hermes reports all canonical profiles, including `worker` and
  `discussion_moa`.
- The gateway has `agent.bot_mode_protocol: true` and
  `kanban.dispatch_in_gateway: true`.
- `general` has no business credentials, host root, raw shell, or Docker socket.
- Calendar has calendar and time only; Mail has Gmail and time only;
  Researcher has web/browser but no Calendar/Gmail send/ops.
- `discussion_moa` exposes MoA only and cannot recurse or message a specialist.
- A bridge canary creates or reuses target `Bot Chat` and returns a minimal
  success or failure result without exposing provider output or credentials.
- Cursor health is `hermes-cursor-direct` when a Cursor profile is in use.
- OpenCodex health and its authenticated canary pass when an OpenCodex profile
  is in use.
- No in-OCI peer process, private profile RPC endpoint, or extra profile runtime
  is enabled.

For Terraform provisioning, keep OCI credentials in the operator's normal OCI
CLI configuration or secret manager. Never put Discord, Google, provider, or
Hermes credentials into Terraform state, user-data, logs, or Git.
