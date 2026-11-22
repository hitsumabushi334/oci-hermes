# oci-hermes v3.0 cross-slice contract (LOCKED)

Hermes target: **0.22.4 / 2026.9.24 / 4d04303818b61bf3aa09278af48356315515965b**
Do not pin `main`. Do not fork Hermes. Do not patch `message_agent` authorization.

## Boundary

```
oci-hermes = Policy / Governance / Approval / Domain tools / Cross-Bot refs / Audit / Security
Hermes 0.22.4 = Profiles=Bots, sessions/state.db, memory, toolsets/skills/MCP,
                Bot Chat, delegation, Kanban, Cron, Gateway, peer
```

Specialist = Hermes Bot = Hermes Profile. No custom agent loop / memory / session DB / kanban / cron scheduler.

## Communication classification

| Class | Use | Mechanism |
|---|---|---|
| A persistent specialist (calendar, mail, …) | Bot Chat continuity | Desktop Bot Chat: native `message_agent`. Discord / non-Bot-Chat: `message_specialist` bridge |
| B short fresh-context | `delegate_task` (Hermes) | inherit parent tools — NEVER use for discussion_moa |
| C durable multi-agent | Worker profile + Hermes Kanban | `~/.hermes/kanban.db` |
| D machine/gateway boundary | `hermes peer` | not for in-OCI profile RPC |

### Why a bridge exists

Upstream `message_agent` (`tools/bot_mode_dm.py` @ 2026.9.24) injects **only** when `session title == "Bot Chat"` AND Bot-Mode-managed install. Discord General sessions are not Bot Chat. Official delivery used by Hermes itself:

```
hermes -p <target> chat --in ~ -c "Bot Chat" --create-if-missing -Q --query-file <file>
```

There is no official non-Bot-Chat toolset named `message_agent`. Do not POST `/p/{id}/v1/runs` as the primary path (child/stateless RPC breaks calendar/mail continuity).

### `message_specialist` (oci-hermes bridge)

- Plugin dir: `plugins/secretary_bridge/` (replace `plugins/secretary_invoke/`)
- Tool name: `message_specialist` — **never** `invoke_profile`
- Class: `SpecialistMessenger` in `runtime/router.py` (replace `ProfileInvoker`)
- Duties only: target validation, caller/target policy, deliver into canonical Bot Chat via official CLI, timeout/cancel, minimal result, audit metadata
- Policy: `policy/profiles.yml` only (`allowed_initiators` / `allowed_targets`). No `config/profiles.yml` fallback.
- Caller: Hermes 0.22.4 `model_tools._execute_tool` passes `session_id`/`task_id` into `registry.dispatch` → handler `**kwargs`. Production identity is ContextVar `get_hermes_home_override` + `profile_name_for_home` (`hermes_constants.py` @ 2026.9.24; 0.22.4 `tools/registry.check_fn_cache_scope` keys on `get_hermes_home_override` + `serves_routed_profile` instead). Tests may inject a resolver of those ids. `get_session_env('HERMES_SESSION_PROFILE')` is not used (os.environ fallback). Missing ids or unresolved identity is deny.
- `HERMES_PROFILE`, `HERMES_ACTIVE_PROFILE`, and `HERMES_BOT_NAME` are **not** authorization sources.
- Env for transport only: `HERMES_HOME`, `HERMES_BIN` (default `hermes`), timeout seconds
- **Never** write `state.db`. Never spawn agent loop.
- `conversation_hint` goes only into the new user turn (the `--query-file` payload), as `[conversation_hint]…[/conversation_hint]` followed by `Current user request:` and the message. Never into the system prompt, tools, argv, or earlier Bot Chat history (prefix-cache stability). Hint markers inside the hint are defused.

### General Router (sticky routing)

- `plugins/secretary_router` + `router_layer`: `post_gateway_admission` runs once per admitted message, **after** Hermes authorization, bot admission, pause and slash-command dispatch (Hermes 0.22.4, `gateway/run_inbound_consumer.py`). The router adds no auth, bot, pause or slash-command guard of its own and returns `{"action": "handled"}` to consume a routed message.
- Routing state per (platform, chat_id, session_key): `current_target` (None | general | specialist). Thresholds in `config/router.yml`: `initial_threshold` 0.6 (legacy `threshold`), `switch_threshold` 0.8, `domain_change_threshold` 0.8 with `domain_change_target_threshold` 0.6 (noul question in the same System One request). Classifier failure keeps the current target; with none, General.
- General is never a `message_specialist` target: General turns return to the normal gateway flow (a specialist → General switch carries the handoff as one-shot `pre_llm_call` context).
- One per-thread `transcript` (user turns, specialist replies, General replies) is the only short-term buffer. Before recording the new turn the hook takes one deterministic, bounded snapshot of it (`handoff_max_messages` 6, `handoff_max_chars` 6000, `USER:` / `ASSISTANT via <profile>:` provenance, unfilled reply slots skipped). Jev gets `Recent conversation:` + snapshot + `Current user request:` + message; a target change hands over the same snapshot behind the `Origin:` line. The current request is never inside the snapshot. No LLM summarizer.
- Handoff only on a target change.
- General replies are captured from Hermes `post_llm_call` (final text after `transform_llm_output`), matched to a reserved General slot by the `user_message` General was given; ambiguous matches across lanes are dropped.
- The transcript is process-local and lost on restart. Only the sticky routing metadata (`current_target`, turn, last switch turn; never message text) is written through to the router's own SQLite store at `$HERMES_HOME/secretary_router/state.db` (override: `SECRETARY_ROUTER_STATE_DB`), owned by the gateway user, so a restart keeps each thread's target for `state_ttl_seconds` (default 7 days, at most 4096 threads). An unreadable or foreign-schema file is quarantined as `state.db.corrupt-<ts>`; deleting the file resets all routing. Without `HERMES_HOME` or with an unusable DB the router falls back to process-local state. No conversation DB, no writes to Hermes' own state.db, no Shared Reference Registry use.

Default allow from env is NOT calendar,researcher-only; load policy file.

## Profiles (Bots)

`general`, `worker` (NEW orchestrator), `calendar`, `mail`, `researcher`, `analysis`, `librarian`, `ops`, `discussion`, `discussion_moa`, `briefing`

General routing:
- light → self
- one specialist persistent → `message_specialist`
- short independent parallel → `delegate_task`
- multi-agent / deps / restart / review / human / long → Worker + Kanban

General MUST NOT have: Google Calendar/Gmail creds, Obsidian write, OCI privileged, host root, raw shell, docker socket.

`discussion_moa`: moa only; no web/browser/shell/business creds/shared-ref write/recursive moa/`message_specialist`.

Worker: kanban toolset; no business credentials.

## Policy layout

Canonical oci-hermes policy:

- `policy/profiles.yml` — role, classification_ceiling, allowed_capabilities, allowed_initiators, allowed_targets, discord_binding *names* (IDs stay env placeholders)
- `policy/permissions.yml` — may keep `config/permissions.yml` as copy OR move and update tests; prefer `policy/permissions.yml` AND keep `config/permissions.yml` re-exporting same content if tests still require config/ until Tests slice updates
- `policy/capability-expectations.yml` — what each profile MAY have (for tests + bootstrap renderer). Not live Hermes tool loader SoT.
- `policy/governance.yml` — approval rules, no IAM mutation, no arbitrary shell, etc.

Keep `config/models.yml` (Cursor/OpenCodex aliases).
Slim `config/profiles.yml` and `config/toolsets.yml` as bootstrap overlay for the Hermes config renderer. Runtime authorization reads `policy/profiles.yml` only. Remove fields: `api_profile`, `profile_prefix_template`, `run_path`, `session_mode`, `invocation_mode`.

schema_version: **"3.0.0"**

Hermes pin in versions.lock.yml and profiles hermes block.

## Renderer (`runtime/config.py`)

Bootstrap generator only: writes initial Hermes `config.yaml` / `profiles/<id>/config.yaml`.
- Gateway plugins: `secretary_time`, `secretary_calendar`, `secretary_bridge` (not invoke)
- general toolsets include `secretary_bridge` not `secretary_invoke`
- worker profile: kanban, no calendar/gmail
- `agent.bot_mode_protocol: true` on gateway
- `kanban.dispatch_in_gateway: true`
- Keep docker terminal for general code_execution isolation (not host root)

## Shared reference

Retain service. Role = **Cross-Bot Resource Identity Registry** only.
Intra-bot "さっきの予定" → Hermes session/memory.
Destructive ops → re-fetch Google/Gmail truth.
Calendar-agent `tools/Calendar-agent/shared_reference/` stays domain identity; do not merge domain validation into central service.

## Control plane

Keep as Policy Enforcement Layer wrapping Hermes CLI (`hermes profile`, `hermes cron`, skills). Do not reimplement Hermes runtime. Do not delete the EXT design IDs 02–09; mark as thin wrappers.

## Cron / Briefing

Hermes cron is SoT. Briefing remains a Bot. Cron jobs should target briefing/specialist via Hermes cron (fresh session ≠ Bot Chat unless configured). Do not invent continuity DB. Delivery: Hermes cron fixed delivery, not custom Delivery Relay as required path. EXT-10: demote to optional/compatibility; prefer Hermes delivery.

## Cursor / OpenCodex

Keep. No deletion.

## Docs deliverables

1. `docs/hermes-0.22.4-capability-audit.md` — matrix: feature / upstream / oci-hermes / overlap / migrate / delete
2. `docs/migration-v2.3-to-v3.0.md` — Removed, Replaced by Hermes, Retained, Changed, Security impact, Data migration, Rollback
3. `要件定義書/hermes_secretary_requirements_v3_0.md` — full v3.0 spec (architecture boundary). v2.3 remains historical.
4. Update architecture.md mermaid (main path + Discord bridge as auxiliary)
5. README: Current spec = v3.0; v2.3 superseded; pin 0.22.4
6. extensions.md EXT-01 = message_specialist bridge; keep EXT-01..16 unique IDs
7. traceability + requirements-index
8. testing/acceptance.md E2E cases from the order (isolation, calendar continuity, discord dispatch, kanban, cron, state.db, runtime inventory)

## Tests

- Zero remaining **current-design** references to `invoke_profile`, `ProfileInvoker`, `profile-invocation`, `profile-result` except historical v2.1/v2.3 requirements files and the migration/audit docs.
- `test_version_pins.py` expects 0.22.4 / 2026.9.24 / 4d04303818b61bf3aa09278af48356315515965b
- PROFILE_IDS includes `worker`
- package structure: require `policy/profiles.yml`, `要件定義書/hermes_secretary_requirements_v3_0.md`; schemas: add `specialist-message.schema.json`; drop requirement for profile-invocation/profile-result if deleted
- architecture conformance: keep EXT-01..16; update non-goals to include 独自Agent Loop, 独自Kanban, state.db write, message_agent patch
- New `tests/test_runtime_capability_inventory.py` from policy expectations (Calendar has calendar+time, not terminal/gmail/browser/web/ops; Mail gmail+time not calendar; etc.)
- Live E2E: skip unless `HERMES_E2E=1` — do not fake PASS
- SpecialistMessenger unit tests mock CLI runner, not HTTP /v1/runs

## Dead symbols

Final tree (excluding v2.x historical reqs and migration notes): `rg invoke_profile|ProfileInvoker` should not hit runtime/plugins/config/current architecture except migration/audit/historical.

## Language

Docs: Japanese matching existing package. Code identifiers: English.
