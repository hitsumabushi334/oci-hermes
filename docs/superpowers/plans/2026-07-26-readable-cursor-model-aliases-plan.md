# Readable Cursor Model Aliases Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [x]`) syntax to record the implemented state.

**Status:** Implemented and reconciled with the checked-in Node runtime on 2026-08-13.

**Goal:** Publish readable Hermes aliases for Cursor's live authenticated model catalog while keeping raw Cursor request IDs internal and rejecting unknown values.

**Architecture:** `CursorModelCatalog` fetches and validates `GetUsableModels`, builds an atomic in-memory alias map from Cursor display fields, and resolves only aliases present in that map. The OpenAI-compatible model listing exposes a content-free binding rather than the raw wire ID.

**Tech Stack:** Node.js 20.11+, ECMAScript modules, `node:http2`, `node:crypto`, Buf protobuf runtime, and `node:test`.

## Global Constraints

- The implementation lives in `cursor/provider-plugin/cursor/runtime/src/model-catalog.mjs` and the generated `runtime/dist/cursor-direct-bridge.mjs`.
- Cursor `modelId` is authoritative on the wire and is never published as a Hermes model ID.
- Alias source order is `displayName`, `displayNameShort`, `displayModelId`, first upstream alias, then raw `modelId`.
- Slugs use NFKD, strip combining marks, lowercase ASCII, replace non-`[a-z0-9]` runs with `-`, and trim edge hyphens.
- Slugs are not truncated; an empty slug invalidates the catalog.
- Collision numbering is deterministic after sorting by raw `modelId`.
- Legacy dynamic hex aliases and raw Cursor IDs are rejected.
- Unknown or stale aliases never fall back to Cursor's default model.

---

### Task 1: Build and validate the live catalog

**Files:**
- Modify: `hermes-secretary-design/cursor/provider-plugin/cursor/runtime/src/model-catalog.mjs`
- Test: `hermes-secretary-design/cursor/provider-plugin/cursor/runtime/test/model-catalog.test.mjs`

**Interfaces:**
- Consumes: `GetUsableModelsResponse.models[]` records containing `modelId` and optional display fields.
- Produces: `CursorModelCatalog.refresh() -> Promise<Array<OpenAIModelRecord>>` and an atomic alias map.

- [x] **Step 1: Add model discovery coverage**

  Assert that the bridge calls `/agent.v1.AgentService/GetUsableModels`, keeps `modelId` internal, and exposes `binding_sha256` for the readable alias.

- [x] **Step 2: Implement catalog validation and atomic replacement**

  Reject a non-array catalog, a missing/empty raw `modelId`, duplicate raw IDs, and display sources that normalize to an empty slug. Replace records only after the entire response validates.

- [x] **Step 3: Run the focused test**

  Run: `node --test test/model-catalog.test.mjs`

  Expected: PASS.

### Task 2: Generate deterministic readable aliases

**Files:**
- Modify: `hermes-secretary-design/cursor/provider-plugin/cursor/runtime/src/model-catalog.mjs`
- Test: `hermes-secretary-design/cursor/provider-plugin/cursor/runtime/test/model-catalog.test.mjs`

**Interfaces:**
- Consumes: a fully validated and raw-ID-sorted model list.
- Produces: aliases in the form `cursor-model-<slug>@1` mapped to immutable catalog records.

- [x] **Step 1: Implement display-source selection and slugification**

  Select `displayName || displayNameShort || displayModelId || aliases?.[0] || modelId`, normalize with NFKD, remove combining marks, lowercase, collapse non-ASCII-alphanumeric runs to hyphens, and trim edge hyphens.

- [x] **Step 2: Implement deterministic collision suffixes**

  Sort by raw `modelId`; emit the base slug for the first record and append `-2`, `-3`, and later ordinals for collisions.

- [x] **Step 3: Verify the exact mapping**

  Assert that colliding display names map to stable distinct aliases and retain their exact corresponding `requestModelId`.

### Task 3: Enforce resolution and freshness

**Files:**
- Modify: `hermes-secretary-design/cursor/provider-plugin/cursor/runtime/src/model-catalog.mjs`
- Test: `hermes-secretary-design/cursor/provider-plugin/cursor/runtime/test/model-catalog.test.mjs`

**Interfaces:**
- Consumes: `CursorModelCatalog.resolve(alias: string)`.
- Produces: the immutable catalog record or a stable fail-closed catalog error.

- [x] **Step 1: Refresh absent or expired catalogs before lookup**

  Use the configured TTL and increment catalog generation only after a successful atomic refresh.

- [x] **Step 2: Reject unsupported identifiers**

  Return `CURSOR_MODEL_NOT_FOUND` for unknown aliases, raw wire IDs, and legacy dynamic hex aliases. Do not decode or infer unsupported aliases.

- [x] **Step 3: Bound last-good fallback by TTL**

  Retain the last good catalog after refresh failure only while it remains inside TTL; return `CURSOR_MODEL_CATALOG_STALE` after expiry.

### Task 4: Build and verify the distributable runtime

**Files:**
- Modify: `hermes-secretary-design/cursor/provider-plugin/cursor/runtime/dist/cursor-direct-bridge.mjs`
- Verify: `hermes-secretary-design/cursor/provider-plugin/cursor/runtime/scripts/check-bundle.mjs`

- [x] **Step 1: Build the checked-in bundle**

  Run: `npm run build`

- [x] **Step 2: Run catalog and bundle checks**

  Run:

  ```powershell
  node --test test/model-catalog.test.mjs
  npm run build:check
  ```

  Expected: the focused test passes and the generated bundle matches source.

## Plan self-review

- The plan names only the current Node bridge files and interfaces.
- Alias rules match `slugify` and `buildCatalog` exactly.
- No legacy Python Adapter, 96-character cap, empty-slug fallback, or dynamic hex compatibility remains in the contract.
- Raw-ID rejection, collision determinism, TTL behavior, and bundle verification all have explicit evidence.
