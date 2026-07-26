# Readable Cursor Model Aliases

## Goal

Make dynamic Cursor models understandable in the Hermes CLI picker while keeping
Hermes Tool execution, model-policy validation, and raw Cursor model-ID rejection
intact.

## Current behavior

The Cursor Adapter exposes dynamic models as `cursor-model-<hex>@1`. The hex is
the UTF-8 encoding of the upstream Cursor model ID. Hermes v0.19.0's picker
reads only `data[].id` from `/v1/models`, so the model list is technically
selectable but not human-readable.

## Design

Dynamic models will use readable aliases:

```text
cursor-model-claude-4-1-opus@1
cursor-model-claude-4-1-sonnet@1
```

The Adapter will maintain an in-memory mapping from the readable alias to the
validated raw Cursor model ID. The mapping is rebuilt from the authenticated
Cursor `/v1/models` catalog whenever the catalog is fetched, so no raw model ID
is sent as Hermes's request model. Request validation resolves a readable alias
through this mapping and refreshes the catalog once before rejecting a missing
alias.

Alias construction rules:

- Keep the `cursor-model-` namespace and `@1` policy version.
- Lowercase ASCII letters and digits are preserved.
- Every other run is replaced by `-` and leading/trailing `-` are removed.
- Limit the display slug to 96 characters; use `model` if the result is empty.
- If multiple raw IDs produce the same slug, append deterministic `-2`, `-3`,
  etc. in sorted raw-ID order.
- Static `cursor-auto@1` and `cursor-confidential@1` remain unchanged.
- Existing hex aliases remain accepted for backward compatibility, but are not
  generated in new model listings.
- Raw Cursor IDs remain invalid request model values.

The mapping is internal to the Adapter and is never used to execute a Tool.
Dynamic aliases continue to have a `CONFIDENTIAL` classification floor, and all
existing nonce, schema, allowlist, one-tool, and size limits remain unchanged.

## Affected components

- `cursor/adapter.py`: readable alias generation, alias-to-raw catalog mapping,
  request resolution, and backward-compatible hex decoding.
- `tests/test_cursor_adapter.py`: readable listing, collision, refresh, and
  legacy alias coverage.
- `cursor/README.md` and `cursor/provider-plugin/cursor/README.md`: document
  the new visible alias format and the fact that raw IDs remain rejected.

## Error behavior

- A readable alias not present in the refreshed Cursor catalog returns the
  existing `MODEL_NOT_FOUND` error.
- A catalog entry that cannot produce a valid readable slug is still assigned
  the deterministic `model` fallback and remains selectable.
- Ambiguous slugs are disambiguated deterministically rather than silently
  selecting a different upstream model.

## Acceptance criteria

1. Hermes CLI lists readable `cursor-model-*` aliases without hex suffixes.
2. Every listed readable alias selects exactly its corresponding Cursor model.
3. Two colliding slugs receive stable distinct aliases.
4. Existing hex aliases continue to work during migration.
5. Raw Cursor model IDs continue to be rejected.
6. Tool protocol, streaming, classification, and policy tests remain green.
