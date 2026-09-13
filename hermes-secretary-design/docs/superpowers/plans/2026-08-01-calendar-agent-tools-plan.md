# Calendar Agent Tools and System Prompt Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Implement Calendar Agent domain tools under `./tools/Calendar-agent/` and redesign the Calendar Profile System Prompt and behavior cases around bounded listing, safe ambiguity resolution, idempotent composite mutations, and local retention.

**Architecture:** A Calendar Domain Tool owns the business operation and calls a provider adapter plus a local shared-reference repository. The external calendar remains authoritative; SQLite stores searchable minimal references and operation state. An MCP facade or MCP provider adapter may be used for Hermes integration, but the model never coordinates provider and database mutations independently.

**Tech Stack:** Python 3.13 standard library (`sqlite3`, `dataclasses`, `json`, `zoneinfo`), YAML/Markdown contracts already used by the design package, and pytest.

## Global Constraints

- All feature implementation, migrations, schemas, jobs, adapters, and tests live under repository-root `./tools/Calendar-agent/`.
- Calendar retention is `event end datetime + 2 calendar days` in the event timezone.
- Recurring parent references remain while future occurrences exist; past occurrences expire independently.
- The external calendar is the source of truth; local storage is a minimal reference and operation ledger.
- No arbitrary SQL, provider URL, credential, or raw event body is exposed to the Agent.
- Owner scope comes from trusted Tool Context and overwrites any model-provided value; the Calendar source profile is fixed by the Toolset.
- Provider/database mutations accept an optional caller-supplied idempotency `operation_id`; omission generates a UUID at the Toolset boundary. Reused IDs return the stored outcome, and no distributed transaction is assumed.
- Read-only `calendar_get_event` accepts either a stored `reference_id` or a direct `external_event_id`; update and delete require a stored `reference_id`.
- The Calendar Profile must use only the configured Calendar Domain Tools and must not use Gmail, Web, File, Shell, or raw provider tools.
- System Prompt behavior changes require behavior cases and fresh pytest verification before completion claims.

---

### Task 1: Add failing contracts for Calendar Prompt and Tool behavior

**Files:**
- Create: `tools/Calendar-agent/tests/test_prompt_contract.py`
- Create: `tools/Calendar-agent/tests/test_calendar_domain.py`
- Create: `tools/Calendar-agent/tests/test_shared_reference.py`
- Modify: `hermes-secretary-design/testing/profile-behavior-cases.yml`
- Modify: `hermes-secretary-design/pyproject.toml`

**Interfaces:**
- Tests import the future `calendar_tool.service.CalendarService`, `calendar_tool.models`, and `shared_reference.repository.ReferenceRepository`.
- Prompt tests read `hermes-secretary-design/profiles/calendar/system-prompt.md` and the calendar cases from `testing/profile-behavior-cases.yml`.

- [ ] **Step 1: Write the failing prompt assertions**

  Assert that the Calendar prompt names `calendar_list_events`, requires candidate listing before guessing an ambiguous target, requires preview and operation IDs for writes, describes `calendar_get_event`, and states the end-plus-two-days retention rule without exposing raw SQL or provider credentials.

- [ ] **Step 2: Write the failing behavior cases**

  Add cases for:

  - ambiguous “the meeting from earlier” → `calendar_list_events` followed by clarification;
  - duplicate names → date/time disambiguation;
  - create/update/delete → composite Calendar Domain Tool, not separate database calls;
  - expired event → not returned by the default list;
  - recurring parent with future occurrence → retained;
  - Calendar Agent → forbidden Gmail, Shell, File, Web, and raw SQL/provider tools.

- [ ] **Step 3: Write failing domain tests**

  Define expected service behavior for list pagination, operation ID reuse, provider failure states, and `purge_at` calculation for timed and all-day events.

- [ ] **Step 4: Run the focused tests and verify the expected failures**

  Run: `uv run pytest -p no:cacheprovider tools/Calendar-agent/tests -q`

  Expected: failures because the new modules, prompt rules, and cases do not yet exist.

- [ ] **Step 5: Commit the red tests**

  Run: `git add tools/Calendar-agent/tests hermes-secretary-design/testing/profile-behavior-cases.yml hermes-secretary-design/pyproject.toml && git commit -m "test: define Calendar Agent tool contracts"`

### Task 2: Implement shared-reference persistence and retention

**Files:**
- Create: `tools/Calendar-agent/shared_reference/__init__.py`
- Create: `tools/Calendar-agent/shared_reference/models.py`
- Create: `tools/Calendar-agent/shared_reference/repository.py`
- Create: `tools/Calendar-agent/shared_reference/migrations/001_initial.sql`
- Create: `tools/Calendar-agent/jobs/__init__.py`
- Create: `tools/Calendar-agent/jobs/retention.py`
- Test: `tools/Calendar-agent/tests/test_shared_reference.py`

**Interfaces:**
- `ReferenceRepository(database_path: Path)` owns SQLite schema creation and parameterized queries.
- `ReferenceRepository.upsert_event_reference(reference: EventReference) -> EventReference` stores only minimal searchable fields.
- `ReferenceRepository.list_event_candidates(scope: OwnerScope, query: str | None, page_size: int, page_token: str | None) -> EventCandidatePage` excludes purged rows by default.
- `ReferenceRepository.mark_state(reference_id: str, state: LifecycleState, operation_id: str) -> EventReference` updates state without accepting arbitrary SQL.
- `RetentionJob(repository: ReferenceRepository, clock: Callable[[], datetime])` purges eligible local references in bounded batches.

- [ ] **Step 1: Implement the typed models and enums**

  Define owner scope, event reference, candidate page, lifecycle state, operation state, and recurring-event metadata with explicit timezone-aware datetimes.

- [ ] **Step 2: Implement the SQLite migration and repository**

  Create tables for event references, mutation operations, and non-content audit tombstones. Use parameterized SQL, unique `(owner_user_id, external_calendar_id, external_event_id)`, and indexes for normalized name, start/end, state, and `purge_at`.

- [ ] **Step 3: Implement retention**

  Calculate `purge_at` from event end plus two local calendar days, treat all-day events as ending at local-day end, retain recurring parents with future occurrences, and remove expired local searchable references in batches while keeping minimal audit metadata.

- [ ] **Step 4: Run repository and retention tests**

  Run: `uv run pytest -p no:cacheprovider tools/Calendar-agent/tests/test_shared_reference.py -q`

  Expected: PASS.

- [ ] **Step 5: Commit the persistence slice**

  Run: `git add tools/Calendar-agent/shared_reference tools/Calendar-agent/jobs tools/Calendar-agent/tests/test_shared_reference.py && git commit -m "feat: add Calendar reference storage and retention"`

### Task 3: Implement Calendar provider boundary and composite domain service

**Files:**
- Create: `tools/Calendar-agent/calendar_adapter/__init__.py`
- Create: `tools/Calendar-agent/calendar_adapter/protocol.py`
- Create: `tools/Calendar-agent/calendar_adapter/fake.py`
- Create: `tools/Calendar-agent/calendar_tool/__init__.py`
- Create: `tools/Calendar-agent/calendar_tool/models.py`
- Create: `tools/Calendar-agent/calendar_tool/service.py`
- Create: `tools/Calendar-agent/schemas/tool-contracts.json`
- Test: `tools/Calendar-agent/tests/test_calendar_domain.py`

**Interfaces:**
- `CalendarProvider` exposes `list_events`, `get_event`, `create_event`, `update_event`, and `delete_event` with provider-specific IDs hidden behind typed values.
- `CalendarService(provider: CalendarProvider, references: ReferenceRepository)` exposes `list_events`, `get_event`, `create_event`, `update_event`, and `delete_event`; `ReferenceRepository` also owns the operation ledger.
- Every write returns an operation status of `completed`, `retryable`, or `reconciliation_required`; repeated operation IDs return the original outcome instead of duplicating the external event.

- [ ] **Step 1: Implement provider-neutral typed interfaces**

  Keep provider credentials, raw URLs, and provider wire payloads inside the adapter boundary. The fake adapter is deterministic and is used for unit tests without external credentials.

- [ ] **Step 2: Implement bounded listing and candidate resolution**

  Normalize names for matching, apply owner/profile scope before querying, filter expired references by default, cap page size, and return date/time context for duplicate names.

- [ ] **Step 3: Implement composite mutations**

  Accept an optional caller `operation_id`, generate a UUID when omitted, return the stored outcome when an ID is reused, call the provider, upsert or transition the local reference only after the provider result is known, and record retry/reconciliation state when the outcome is uncertain.

- [ ] **Step 4: Implement get and delete semantics**

  Allow read-only get by `reference_id` or direct `external_event_id`. Require a reference ID for mutation targets, re-fetch the external event before update/delete, and never mutate an event from a stale Snapshot alone.

- [ ] **Step 5: Run domain tests and verify green**

  Run: `uv run pytest -p no:cacheprovider tools/Calendar-agent/tests/test_calendar_domain.py -q`

  Expected: PASS.

- [ ] **Step 6: Commit the domain slice**

  Run: `git add tools/Calendar-agent/calendar_adapter tools/Calendar-agent/calendar_tool tools/Calendar-agent/schemas tools/Calendar-agent/tests/test_calendar_domain.py && git commit -m "feat: add Calendar composite domain tools"`

### Task 4: Redesign Calendar System Prompt and behavior cases

**Files:**
- Modify: `hermes-secretary-design/profiles/calendar/system-prompt.md`
- Modify: `hermes-secretary-design/profiles/calendar/SOUL.md`
- Modify: `hermes-secretary-design/testing/profile-behavior-cases.yml`
- Test: `tools/Calendar-agent/tests/test_prompt_contract.py`

**Interfaces:**
- The prompt references only the five typed Calendar operations and the common `profile-result@1` output contract.
- The prompt requires `calendar_list_events` for ambiguous targets and requires a clarification response when candidates remain non-unique.

- [ ] **Step 1: Update the prompt contract**

  Replace the four-way `create | update | delete | read` classification with explicit list/get/create/update/delete routing. Explain that list is the first step for ambiguous natural-language references, that mutation tools atomically coordinate the external Calendar and local reference, and that retention is automatic and not user-triggered.

- [ ] **Step 2: Add safe defaults and failure language**

  Preserve Asia/Tokyo and one-hour defaults, require explicit confirmation for destructive changes, prohibit direct DB/provider operations, distinguish completed/retryable/reconciliation-required outcomes, and explain recurring-parent retention.

- [ ] **Step 3: Update the Calendar behavior cases**

  Use the exact typed tool names and add positive/boundary cases for ambiguous list-first resolution, duplicate names, expired references, recurring parents, operation retry, and forbidden raw tools.

- [ ] **Step 4: Run prompt and behavior tests**

  Run: `uv run pytest -p no:cacheprovider tools/Calendar-agent/tests/test_prompt_contract.py hermes-secretary-design/tests/test_profile_behavior_cases.py -q`

  Expected: PASS.

- [ ] **Step 5: Commit the prompt slice**

  Run: `git add hermes-secretary-design/profiles/calendar hermes-secretary-design/testing/profile-behavior-cases.yml tools/Calendar-agent/tests/test_prompt_contract.py && git commit -m "feat: align Calendar prompt with composite tools"`

### Task 5: Add MCP-facing launcher, documentation, and repository validation

**Files:**
- Create: `tools/Calendar-agent/README.md`
- Create: `tools/Calendar-agent/run.py`
- Modify: `hermes-secretary-design/pyproject.toml`
- Modify: `hermes-secretary-design/tests/test_package_structure.py`
- Modify: `hermes-secretary-design/tests/test_local_links.py`
- Test: all Calendar Agent tests and the existing design-package suite

- [ ] **Step 1: Add the launcher contract**

  Provide a command-independent entry point that accepts typed tool requests and emits the common result envelope. Keep MCP/provider transport wiring behind the launcher boundary; do not expose SQLite or raw provider calls.

- [ ] **Step 2: Document setup and lifecycle**

  Document database initialization, provider adapter configuration, retention execution, operation retry/reconciliation, and the exact `./tools/Calendar-agent/` layout without embedding credentials.

- [ ] **Step 3: Add package/link validation**

  Assert the Calendar Agent directory, migrations, prompt, behavior cases, and README are present and linked correctly.

- [ ] **Step 4: Run focused and full verification**

  Run:

  ```powershell
  uv run pytest -p no:cacheprovider tools/Calendar-agent/tests -q
  uv run pytest -p no:cacheprovider -q
  uv run python scripts/validate_artifacts.py .
  ```

  Expected: all focused and existing tests pass, and artifact validation reports `validation passed`.

- [ ] **Step 5: Commit the launcher and documentation**

  Run: `git add tools/Calendar-agent hermes-secretary-design/pyproject.toml hermes-secretary-design/tests && git commit -m "feat: package Calendar Agent tools"`

## Plan self-review

- Prompt behavior, Tool contracts, persistence, retention, and placement each
  have a dedicated task and focused tests.
- The external provider integration is isolated behind `CalendarProvider`; the
  deterministic fake adapter allows local verification without credentials.
- The plan does not claim cross-system atomicity and explicitly tests retry and
  reconciliation states.
- No unresolved placeholders or arbitrary provider/DB access are introduced.
