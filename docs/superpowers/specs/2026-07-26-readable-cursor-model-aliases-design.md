# Readable Cursor Model Aliases

## Status

Implemented in the Cursor Direct Node bridge. This document was reconciled
with the runtime contract on 2026-08-13; the checked-in implementation and its
tests are authoritative for alias behavior.

## Goal

Expose Cursor's authenticated model catalog to Hermes with readable aliases,
while keeping the exact Cursor request model ID internal and rejecting unknown
aliases and raw wire IDs.

## Runtime placement

Alias construction and resolution live in
`cursor/provider-plugin/cursor/runtime/src/model-catalog.mjs`. The bridge calls
`/agent.v1.AgentService/GetUsableModels`, validates the complete response, then
atomically replaces its in-memory alias map. The generated Node bundle carries
the same implementation for installation without an on-host `npm install`.

## Alias construction

The display source is selected in this order:

1. `displayName`;
2. `displayNameShort`;
3. `displayModelId`;
4. the first entry in `aliases`;
5. `modelId`.

The selected value is normalized with NFKD, combining marks are removed, ASCII
letters are lowercased, every run outside `[a-z0-9]` becomes `-`, and leading
or trailing hyphens are removed. The bridge emits
`cursor-model-<slug>@1`.

Models are sorted by raw `modelId` before aliases are assigned. When multiple
records produce the same slug, the first keeps the base alias and later records
receive `-2`, `-3`, and so on. Duplicate or missing raw model IDs invalidate the
whole catalog.

The current contract deliberately has no slug-length cap. A display source
that normalizes to an empty slug invalidates the catalog; it is not renamed to
`model`. Legacy `cursor-model-<hex>@1` dynamic aliases are not decoded or
accepted. Provider-name compatibility aliases such as `cursor-direct` are a
separate plugin concern and are unaffected.

## Resolution and freshness

Each alias record keeps its Cursor `modelId` as the internal
`requestModelId`. `/v1/models` returns the readable alias, display name, and a
content-free SHA-256 binding of alias and request ID; it does not expose the raw
wire ID.

Resolution refreshes an absent or expired catalog before lookup. An unknown
alias or raw wire ID returns `CURSOR_MODEL_NOT_FOUND`; it never falls back to
Cursor's default model. A previously good catalog may be retained only inside
its configured TTL. Once stale, refresh failure returns
`CURSOR_MODEL_CATALOG_STALE`.

## Security properties

- Raw Cursor model IDs remain internal to the authenticated bridge.
- Alias mapping is never used to execute a Tool.
- Alias-to-wire binding is deterministic and content-free.
- Unknown, malformed, empty, duplicate, and stale catalog states fail closed.
- Model resolution does not select a fallback model.

## Acceptance criteria

1. Hermes lists readable `cursor-model-*` aliases generated from display data.
2. Every listed alias resolves to exactly one validated Cursor `modelId`.
3. Colliding slugs receive stable suffixes after sorting by raw model ID.
4. Unknown aliases, raw wire IDs, and legacy dynamic hex aliases are rejected.
5. Empty slugs and duplicate raw IDs invalidate the catalog.
6. A last-good catalog is usable only within its TTL.
7. Tool protocol, streaming, classification, and policy behavior are unchanged.
