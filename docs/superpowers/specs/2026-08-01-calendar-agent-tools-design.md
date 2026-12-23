# Calendar Agent Tools Design

## Status

Implemented in-repo (local verification only). The five Calendar-agent tools,
Google and fake provider adapters, SQLite shared-reference repository,
event-end-plus-two-local-calendar-days retention job, and Hermes plugin bridge
(`plugins/secretary_calendar/`) live under `tools/Calendar-agent/` and are
covered by local unit tests. OCI deployment wiring and end-to-end operation on
real A1 hardware remain separate follow-ups and are not production-verified.

## Goal

Provide Calendar Agent tools that make calendar mutations and their shared
reference updates one deterministic business operation. The Agent must also be
able to list event candidates for ambiguous requests, while local reference
data must not grow without bound.

The external calendar remains the source of truth. The local database stores a
minimal, searchable reference and operation state; it is not a second full
calendar database.

## Scope and placement

All implementation for this feature is kept below the repository-root path
`./tools/Calendar-agent/`. This includes the Calendar domain tool, the
Calendar-specific shared-reference persistence, migrations, retention job,
adapter code, schemas, and tests. Future agents may use sibling directories
such as `./tools/Mail-agent/`.

```text
./tools/Calendar-agent/
  README.md
  calendar_tool/          # Agent-facing typed operations and policy checks
  calendar_adapter/       # External Calendar provider boundary
  shared_reference/       # Local reference repository and migrations
  jobs/                   # Retention and reconciliation jobs
  schemas/                # Tool and persistence contracts
  tests/                  # Unit, contract, and integration tests
```

The implementation may expose an MCP facade for Hermes compatibility, but
business orchestration remains inside the Calendar Agent service rather than
being delegated to the model.

## Agent-facing operations

The service exposes five typed operations:

- `calendar_list_events`: list bounded, paginated candidates by name, period,
  state, or calendar. Each result includes `reference_id`, event name,
  start/end, timezone, calendar label, and state. It does not return complete
  event bodies by default.
- `calendar_get_event`: retrieve a need-to-know view by stored `reference_id`
  or by a caller-supplied `external_event_id` for read-only direct lookup.
- `calendar_create_event`: create the external event and register its local
  reference as one operation.
- `calendar_update_event`: update the external event and its local reference as
  one operation.
- `calendar_delete_event`: delete or cancel the external event according to
  policy, then update the local reference state.

List results are limited and paginated so that an “all events” request does not
produce an unbounded model context. Name matching is normalized, but date/time
context is always returned so duplicate names can be disambiguated.

## Mutation workflow

Every mutation accepts an optional client-supplied operation ID. The Calendar
Toolset generates a UUID when the caller omits it. A supplied ID is an
idempotency key, not an authorization token, and follows this state flow:

```text
INTENT_RECORDED
  -> EXTERNAL_APPLIED
  -> REFERENCE_COMMITTED
```

Failures are retained as `RETRYABLE` or `RECONCILIATION_REQUIRED` operations.
Retries reuse the operation ID and external event identity to avoid duplicate
events. Reusing an ID returns the stored outcome, so callers must reuse an ID
only for the same logical mutation. The design does not assume a distributed
transaction between the Calendar provider and SQLite.

The reference row contains only the fields needed for lookup and safe
follow-up operations, including owner scope, profile/session provenance,
external calendar/event IDs, normalized name, start/end, timezone, provider
etag/version, lifecycle state, and `purge_at`.

## Retention

For every non-recurring event:

```text
purge_at = event end datetime + 2 calendar days in the event timezone
```

An all-day event uses the end of its local calendar day as its effective end.
When the event is updated, `purge_at` is recalculated. A scheduled retention
job processes expired rows in batches without involving the Agent.

For recurring events, the parent/master reference remains while it has future
occurrences. Past occurrence references become eligible independently after
their own end datetime plus two days.

Expired local references are removed from the searchable event table. A
separate append-only operation/audit record retains only non-content metadata
needed to explain the deletion; event bodies and credentials are not retained
there.

## Boundary with MCP

The current design names Calendar as an MCP tool and Shared Reference as a
Sidecar. The new Calendar domain service becomes the composition boundary:

```text
Calendar Agent -> Calendar Domain Tool
                   ├─ Calendar adapter (MCP client or provider API)
                   └─ shared-reference repository
```

MCP remains a viable transport or provider adapter. The Agent must not call a
raw Calendar mutation and a database mutation as two independent model turns,
because that permits partial completion and non-deterministic ordering.

## Security and ownership

- Owner scope comes from trusted Tool Context at the Hermes Plugin boundary;
  any model-supplied owner field is discarded. The Calendar source profile is
  fixed to `calendar` by the Toolset.
- `calendar_get_event` may perform a read-only lookup by `reference_id` or by a
  caller-supplied `external_event_id`. Update and delete require a
  `reference_id`, which is `calendar-ref-` plus the provider event ID. Without
  a stored reference, the event ID is looked up in the configured calendar, so
  events that the bot did not create can also be changed. An untracked event
  from any other calendar has no `reference_id`, because copies of one
  invitation share an event ID across calendars. Stored references work for
  every caller. The owner scopes only recent-operation history. Arbitrary
  provider URLs and arbitrary SQL are not accepted.
- Create, update, and delete may receive an optional caller-supplied
  `operation_id`; omission generates a UUID at the Toolset boundary.
- Calendar credentials stay in the adapter/service boundary and never enter the
  reference database or diagnostics.
- List and get results are filtered by user, profile, classification, and
  visibility policy before returning candidates.

## Verification

The implementation is complete only when tests cover:

1. deterministic name/date candidate listing and pagination;
2. duplicate-name disambiguation;
3. idempotent create/update/delete retries;
4. partial external-call failure and reconciliation;
5. retention calculation across timezones and all-day events;
6. recurring parent versus past-occurrence retention;
7. caller/profile isolation and secret redaction; and
8. the full shared-reference contract.

## Non-goals

- Reimplementing Hermes Agent Loop, Session, or generic Tool routing.
- Treating the local database as the authoritative calendar store.
- Automatically deleting events from the external calendar during retention.
- Exposing arbitrary SQL or raw provider API calls to the Agent.
