# Readable Cursor Model Aliases Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Replace newly listed hex-only dynamic Cursor aliases with readable model-name aliases while preserving raw-ID rejection and legacy hex alias compatibility.

**Architecture:** Keep `cursor-model-` and `@1` as the Hermes policy namespace/version. Build a deterministic slug from each validated Cursor catalog ID, maintain a per-Adapter alias-to-raw mapping from the authenticated catalog, and resolve readable aliases through that mapping with one catalog refresh before returning `MODEL_NOT_FOUND`. Retain the existing hex encoder/decoder as a legacy request path, but stop emitting hex aliases from `/v1/models`.

**Tech Stack:** Python 3.11+, `re`, `threading`, `pytest`, existing Adapter catalog and policy code.

## Global Constraints

- Raw Cursor model IDs remain invalid Hermes request model values.
- Dynamic aliases remain `CONFIDENTIAL`-floor only.
- Static `cursor-auto@1` and `cursor-confidential@1` remain unchanged.
- Existing tool protocol, nonce, schema, allowlist, one-tool, size, and streaming behavior must not change.
- New aliases use only printable lowercase ASCII letters, digits, and hyphens, with `cursor-model-` and `@1` framing.
- Do not expose Cursor API credentials or change the Proxy tool boundary.

---

### Task 1: Add failing tests for readable alias generation and collisions

**Files:**
- Modify: `tests/test_cursor_adapter.py` near the existing dynamic alias tests around lines 708-780.

**Interfaces:**
- Consumes: `cursor.adapter.encode_cursor_model_alias`, a new `cursor.adapter.readable_cursor_model_alias` helper if extracted, and `CursorAdapter.list_models`.
- Produces: failing assertions that define the readable alias format and deterministic collision suffixes.

- [ ] **Step 1: Write the failing unit test for readable slugs.**

Add a test beside `test_dynamic_cursor_model_aliases_round_trip_without_exposing_raw_id`:

```python
def test_dynamic_cursor_model_alias_is_readable_without_hex_suffix(adapter_module: ModuleType) -> None:
    alias = adapter_module.encode_cursor_model_alias("anthropic/claude-4.1-opus")
    assert alias == "cursor-model-anthropic-claude-4-1-opus@1"
```

- [ ] **Step 2: Write the failing collision test.**

Add a catalog-listing test using two IDs that normalize to the same slug:

```python
def test_dynamic_cursor_model_aliases_disambiguate_slug_collisions(
    adapter_module: ModuleType,
) -> None:
    upstream = FakeUpstream(
        {
            "object": "list",
            "data": [
                {"id": "vendor/foo.bar", "object": "model"},
                {"id": "vendor/foo-bar", "object": "model"},
            ],
        }
    )
    adapter = _adapter(adapter_module, upstream)
    response = adapter.list_models(_headers(idem="models-collision"))
    ids = [item["id"] for item in response.body["data"]]
    assert "cursor-model-vendor-foo-bar@1" in ids
    assert "cursor-model-vendor-foo-bar-2@1" in ids
```

- [ ] **Step 3: Run only these tests to verify RED.**

Run from `hermes-secretary-design`:

```powershell
python -m pytest tests/test_cursor_adapter.py -k "readable_slug or slug_collisions" -q
```

Expected: FAIL because the current encoder still emits the full hex payload and the catalog has no collision-aware readable mapping.

---

### Task 2: Implement readable alias construction and catalog mapping

**Files:**
- Modify: `cursor/adapter.py` around constants/functions at lines 83-116, catalog state around lines 580-651, validation around lines 653-675, and model listing around lines 785-803.

**Interfaces:**
- Consumes: validated upstream catalog IDs from `_fetch_model_catalog`.
- Produces: `encode_cursor_model_alias(raw_model) -> str`, `decode_cursor_model_alias(alias) -> str`, and `CursorAdapter._model_alias_catalog` used by request validation.

- [ ] **Step 1: Add readable alias constants and a slug helper.**

Keep the old hex pattern as `LEGACY_DYNAMIC_MODEL_ALIAS_PATTERN`. Add a readable pattern that accepts `cursor-model-<slug>@1`, with a slug limited to lowercase ASCII letters, digits, and hyphens. Implement a helper that:

1. validates the raw model ID using `_validate_cursor_model_id`;
2. lowercases ASCII letters;
3. replaces each run of non-alphanumeric characters with `-`;
4. strips leading/trailing hyphens;
5. truncates to 96 characters without ending on a hyphen;
6. uses `model` if the result is empty.

- [ ] **Step 2: Make `encode_cursor_model_alias` emit the readable alias.**

Return `cursor-model-{slug}@1`. Do not include the old hex payload in newly generated aliases.

- [ ] **Step 3: Preserve legacy hex decoding and add mapping-based readable decoding.**

Keep the current hex round-trip decoder for aliases matching the legacy pattern. For readable aliases, resolve through the Adapter’s catalog alias map rather than attempting to reverse the slug.

- [ ] **Step 4: Store deterministic alias mappings when fetching the catalog.**

Change `_fetch_model_catalog` to retain the validated raw IDs and build aliases in sorted raw-ID order. On a slug collision, assign the first alias without a suffix and later aliases `-2`, `-3`, etc. Store the resulting `alias -> raw ID` map under the existing `_model_catalog_lock`. Keep the raw-ID set for catalog membership checks.

- [ ] **Step 5: Resolve readable aliases in `_validate_model`.**

For a readable alias, load the alias map; if the alias is absent, refresh the catalog once and retry. Reject absent aliases with the existing `MODEL_NOT_FOUND` response. For legacy hex aliases, preserve the existing decode-and-catalog-membership path. Keep classification and header validation unchanged.

- [ ] **Step 6: Emit only readable dynamic aliases from `list_models`.**

Use the alias map generated by `_fetch_model_catalog`, omit the `auto` raw model from dynamic output, and retain the two certified static aliases at the beginning of the response.

- [ ] **Step 7: Run the focused Adapter tests.**

```powershell
python -m pytest tests/test_cursor_adapter.py -k "models or dynamic_cursor_model_alias" -q
```

Expected: PASS, including readable aliases, collision suffixes, catalog refresh, and legacy alias tests.

---

### Task 3: Add request-resolution regression coverage

**Files:**
- Modify: `tests/test_cursor_adapter.py` beside the existing dynamic request test around lines 720-780.

**Interfaces:**
- Consumes: readable aliases returned by `list_models` and `CursorAdapter.process_chat`.
- Produces: proof that a readable Alias sends the exact mapped raw model upstream and raw IDs remain rejected.

- [ ] **Step 1: Add a readable request round-trip test.**

Fetch the list, select the readable alias for `anthropic/claude-4.1-opus`, submit a completion using that alias, and assert the fake upstream receives the raw ID. Assert the raw ID itself still returns HTTP 404 with `MODEL_NOT_FOUND`.

- [ ] **Step 2: Add a collision request test.**

Submit both collision aliases and assert each maps to its distinct raw catalog ID.

- [ ] **Step 3: Run the regression tests.**

```powershell
python -m pytest tests/test_cursor_adapter.py -k "dynamic_cursor_model or raw_cursor_model or collision" -q
```

Expected: PASS.

---

### Task 4: Update documentation and validate the artifact

**Files:**
- Modify: `cursor/README.md` in the Dynamic Cursor models section.
- Modify: `cursor/provider-plugin/cursor/README.md` in the dynamic model section.

**Interfaces:**
- Consumes: the final alias format and backward-compatibility behavior from Tasks 2-3.
- Produces: operator documentation showing readable aliases and raw-ID rejection.

- [ ] **Step 1: Replace hex-only examples with readable examples.**

Document `cursor-model-<readable-name>@1`, deterministic collision suffixes, and that old hex aliases remain accepted but are no longer listed.

- [ ] **Step 2: Run artifact validation and diff checks.**

```powershell
python scripts/validate_artifacts.py .
git diff --check
```

Expected: `validation passed` and no diff errors.

- [ ] **Step 3: Run the fresh relevant suite.**

```powershell
python -m pytest tests/test_cursor_adapter.py tests/test_cursor_policy_transport.py tests/test_cursor_runtime_guard.py tests/test_deployment_contracts.py -q
```

Expected: all collected tests pass; if Windows temp ACL errors recur, report the exact affected fixtures separately from assertion results.
