# Hermes Secretary v3 deployment runbook

This runbook deploys the Hermes 1.0.0 (`2026.9.24`, commit
`2e0157dd930767521e3f9ed1a7f61a7b59a0576d`) gateway with the oci-hermes policy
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
logic remains a thin policy layer (no separate unit): it renders or applies
policy-controlled configuration and approval state, but it is not a second Bot
runtime or a second profile registry. Hermes and its `$HERMES_HOME` remain the runtime
source of truth.

Required systemd units are:

- `hermes-secretary-minimal.service` — the single Hermes multiplex gateway
  (installed by `deployment/oci/install.sh`). Policy rendering and the
  shared-reference registry run in-process or via the privileged applier, not
  as separate units.
- `opencodex.service` — only when a resolved profile uses OpenCodex.
- `hermes-secretary-calendar-retention.timer` — calendar reference retention.

Keep all units hardened with `NoNewPrivileges`, `PrivateTmp`,
`ProtectSystem=strict`, `ProtectHome`, `RestrictSUIDSGID`, and
`LockPersonality`. Never expose a privileged shell, OCI IAM mutation, or the
Docker socket to General.

## Host prerequisites

1. OCI Ubuntu ARM64 instance, preferably Ampere A1 Flex, with a fixed public IP.
2. Hermes 1.0.0 installed at `/opt/hermes/venv` (the installer does not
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
sudo cp deployment/oci/gateway.env.example \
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
sudo deployment/oci/install.sh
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
sudo npm install -g --prefix /opt/opencodex @bitkyc08/opencodex@2.100.29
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
independent of Cursor Direct health. Researcher and Calendar use the
`opencode-go/deepseek-v4.1-flash` route; follow the
[OpenCode Go setup](oci/README.md#opencode-goresearcher--calendar) to
register and authenticate that upstream in OpenCodex.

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

## Shared LLM Wiki (P0)

Terraform creates a 1 OCPU / 6 GB Hermes host and a same-size private Wiki
host. Install the server from `hitsumabushi334/hermes-wiki` using the
`wiki_ssh_command` output. Provision an HTTPS certificate trusted by Hermes;
the Wiki has no public IP. Its NAT route permits HTTPS egress for OpenRouter
and package downloads. No tokens or TLS keys belong in Terraform.

In the root-owned gateway environment file, configure `SHARED_WIKI_URL`
(the HTTPS origin) and `SHARED_WIKI_TOKEN`. This token authenticates Hermes
to Wiki, not the person talking to Hermes. In the deployment checkout's
`config/memory.yml`, replace `shared_wiki.owner_identities: {}` with an ingress
mapping, e.g. `owner_identities: {discord: ["123456789012345678"]}`. Use your
own numeric Discord account ID as a quoted string. If upgrading, move the
old `SHARED_WIKI_OWNER_USER_ID` value there and remove that variable and
`SHARED_WIKI_PRIVATE_CHANNEL_IDS`. An empty/invalid mapping fails configuration.

P0 enables General and Worker by default; adjust `shared_wiki.profiles` as
needed, without enabling Supermemory or widening existing tool permissions.
**Only use Wiki-enabled profiles in owner-only Discord channels or threads,
or in DMs with the owner.** This is a deployment requirement, not a Wiki
visibility check. A shared channel shows the owner's reply to other readers,
and a shared session can replay earlier recall or tool results to later turns
even when those turns cannot contact Wiki. Shared channels would need a
private reply path and isolated history. Wiki no longer changes auto-thread
or mention settings; existing gateway routing and channel restrictions still
apply. Run install again.

Check the generated Profile has `memory.provider: shared-wiki` and the
`shared-wiki-memory` skill. From an owner-only conversation, save a test
preference, wait for `committed`, and ask about it in a new session. Verify
that a transient chat did not create a write. To disable, remove Wiki
configuration from the gateway environment file and rerun install.

For another ingress, add its platform and owner ID only after verifying
that its adapter binds the ID to authenticated per-turn sender metadata.
A future Hermes iOS integration is not enabled by default; a shared token
with a client-supplied sender ID is not an authenticated sender binding.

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

## Automatic GitHub PR review (`github-pr-review`)

Uses only standard Hermes Cron plus the `github-pr-review` Skill
(`services/skills/github-pr-review/SKILL.md`) under the read-only `reviewer`
profile. Hermes ships no dedicated code-review skill; the bundled
`software-development/github` skill is the reference for `gh` usage.

1. Edit `config/github_review.yml`: set the `repositories` allowlist
   (`<owner>/<repo>`), `mode` (`poll` default; `webhook` is documented only),
   `poll_schedule`, `deliver`, and `discord_route` (a route name from
   `config/discord-routes.yml`).
2. Ensure `config/discord-routes.yml` lists that route with a numeric
   `chat_id` and `enabled: true`. `build_cron_argv` / `build_webhook_subscribe_argv`
   resolve `discord_route` → `--deliver discord:<chat_id>` and fail closed when
   the route is missing, disabled, or still a `${created:...}` placeholder.
   Env-based default Discord routes are not used here.
3. Create a fine-grained personal access token limited to the allowlisted
   repositories with exactly: Contents: Read, Pull requests: Read and write.
   Do NOT grant repository write (Contents: Write), Administration, or Workflows,
   even though upstream docs suggest broader scopes. Store it as `GH_TOKEN` in
   the secret store (`gateway.env`); it is never rendered into config, cron
   prompts, logs, or Git. Set `reviewer_login` in `config/github_review.yml`
   to the login that owns this token (`gh api user --jq .login`): only reviews
   from that account count as dedupe markers, so a wrong value makes every
   tick re-review the same head SHA.
4. `install.sh` installs the skill at
   `$HERMES_HOME/profiles/reviewer/skills/github-pr-review/SKILL.md`.
   Before registering the job, run `hermes -p reviewer skills list` as the
   service user and verify `github-pr-review` is present. Register the job from
   the argv built by `runtime.github_review.build_cron_argv` (example shape;
   the real `--deliver` value is `discord:<chat_id>` after route resolution):
   `hermes -p reviewer cron create "*/15 * * * *" "<prompt>" --name github-pr-review --deliver discord:<chat_id> --skill github-pr-review --script github_review_pending.py`
   `install.sh` places the pre-run shim in
   `$HERMES_HOME/profiles/reviewer/scripts/` (Hermes rejects cron scripts
   outside the profile `scripts/` directory). Its stdout lists only PRs whose
   current head SHA has no marker, computed by `runtime.github_review`, so
   duplicate detection does not depend on the model. Unverified on OCI: whether
   the cron script environment passes `GH_TOKEN` and `PYTHONPATH` through; if
   not, set `HERMES_SECRETARY_PREFIX` and the token in the reviewer profile `.env`.
5. Webhook alternative (not enabled by default):
   `hermes webhook subscribe github-pr-review --prompt ... --events pull_request --skills github-pr-review --deliver discord:<chat_id> --deliver-chat-id <id> --route-profile reviewer --secret <secret>`;
   Hermes de-duplicates `X-GitHub-Delivery` for 1 hour.
6. Duplicate protection: each review body embeds
   `<!-- oci-hermes-review sha=<head_sha> -->`; the pre-run script excludes a
   PR whose current head SHA already carries the marker (state lives on GitHub).

The reviewer has no terminal. It reads PRs with `github_pr_view` and
`github_pr_diff` and posts with `github_review_post`: reviewer-only non-shell
tools with fixed argv, repository allowlist validation, integer PR numbers and
(for posting) a current-head check. Prompt-injected PR text therefore cannot run
other commands or read `GH_TOKEN`. Cron's `cron_mode: deny` and empty command
allowlist are unchanged; no shell approval bypass is needed. Pull requests:
write can still technically approve or merge-queue through the API; keep
branch protection and required human review on every allowlisted repository.

## Verification

Run the package smoke test after installation:

```bash
sudo deployment/oci/smoke-test.sh
```

Then inspect the single gateway:

```bash
sudo systemctl status hermes-secretary-minimal.service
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

Live E2E: run `tests/test_live_e2e_gate.py` on the OCI host as described in
`testing/verification-status.md` and keep the JSONL report with the release.

## Upgrade and rollback

Hermes can migrate its persisted state on start. Re-pinning an older Hermes
against migrated state is not a rollback; restore the backup instead.

1. Before upgrading, stop the gateway and take a backup as the `hermes` user:

   ```bash
   sudo systemctl stop hermes-secretary-minimal.service
   sudo -u hermes "${HERMES_BIN:-hermes}" backup -l pre-upgrade-$(date +%F)
   sudo sh -c 'umask 077 && tar -czf "/var/backups/hermes-secretary-$(date +%F).tgz" \
     /var/lib/hermes-secretary /opt/hermes-secretary'
   ```

   The `umask 077` keeps the archive at mode `0600`; without it root's default
   umask makes the copy of private state world-readable.

   `hermes backup` covers the Hermes home (config, `state.db`, cron, auth,
   profile homes and the router sticky-state DB under `$HERMES_HOME`). The
   tarball covers oci-hermes state outside it: control-plane audit and
   approvals, registry-applier records, domain data, and the installed package
   with Bot Admin registry changes (`.registry-managed`). Record the current
   `versions.lock.yml` commit of this repository.
2. Upgrade Hermes to the pinned version, run `install.sh`, then
   `python -m runtime.preflight` (version, release, commit and required CLI
   subcommands must match `versions.lock.yml`) and `smoke-test.sh`.
3. Start the gateway and run the live E2E `Ops` and `restart recovery` cases.
4. Rollback when preflight, smoke test or E2E fails:
   - stop the gateway;
   - reinstall the previous Hermes version and check out the previous
     oci-hermes commit (its `versions.lock.yml` pins that version);
   - restore the pre-upgrade `hermes backup` archive and the tarball;
   - run `install.sh`, preflight and `smoke-test.sh`, then start the gateway.

   The router sticky-state DB may be deleted instead of restored; the router
   quarantines an unreadable DB and starts with empty state.

For Terraform provisioning, keep OCI credentials in the operator's normal OCI
CLI configuration or secret manager. Never put Discord, Google, provider, or
Hermes credentials into Terraform state, user-data, logs, or Git.
