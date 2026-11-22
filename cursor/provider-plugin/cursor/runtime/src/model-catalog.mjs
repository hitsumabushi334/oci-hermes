import { createHash } from "node:crypto";

import {
  GetUsableModelsRequestSchema,
  GetUsableModelsResponseSchema,
} from "../gen/agent_pb.js";

const GET_USABLE_MODELS_PATH =
  "/agent.v1.AgentService/GetUsableModels";


export function modelBindingSha256(alias, requestModelId) {
  return createHash("sha256")
    .update(alias)
    .update("\0")
    .update(requestModelId)
    .digest("hex");
}


class CursorModelError extends Error {
  constructor(code) {
    super(code);
    this.name = "CursorModelError";
    this.code = code;
  }
}


function slugify(value) {
  return value
    .normalize("NFKD")
    .replace(/[\u0300-\u036f]/g, "")
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "");
}


function buildCatalog(models) {
  if (!Array.isArray(models)) {
    throw new CursorModelError("CURSOR_MODEL_CATALOG_INVALID");
  }
  const sorted = [...models].sort((left, right) => (
    left.modelId < right.modelId ? -1 : left.modelId > right.modelId ? 1 : 0
  ));
  const aliases = new Map();
  const collisionCounts = new Map();
  const wireIds = new Set();

  for (const details of sorted) {
    if (typeof details.modelId !== "string" || !details.modelId) {
      throw new CursorModelError("CURSOR_MODEL_CATALOG_INVALID");
    }
    if (wireIds.has(details.modelId)) {
      throw new CursorModelError("CURSOR_MODEL_CATALOG_INVALID");
    }
    wireIds.add(details.modelId);
    const display = (
      details.displayName
      || details.displayNameShort
      || details.displayModelId
      || details.aliases?.[0]
      || details.modelId
    );
    const slug = slugify(display);
    if (!slug) {
      throw new CursorModelError("CURSOR_MODEL_CATALOG_INVALID");
    }
    const collision = (collisionCounts.get(slug) ?? 0) + 1;
    collisionCounts.set(slug, collision);
    const numberedSlug = collision === 1 ? slug : `${slug}-${collision}`;
    const alias = `cursor-model-${numberedSlug}@1`;
    aliases.set(alias, Object.freeze({
      alias,
      requestModelId: details.modelId,
      displayModelId: details.displayModelId || "",
      displayName: details.displayName || details.displayNameShort || display,
      maxMode: details.maxMode === true,
    }));
  }

  if (aliases.size === 0) {
    throw new CursorModelError("CURSOR_MODEL_CATALOG_EMPTY");
  }
  return aliases;
}


export class CursorModelCatalog {
  constructor({
    client,
    ttlMs = 60_000,
    now = Date.now,
  }) {
    this.client = client;
    this.ttlMs = ttlMs;
    this.now = now;
    this.generation = 0;
    this.refreshedAt = null;
    this.records = new Map();
  }

  async refresh() {
    try {
      const response = await this.client.unary(
        GET_USABLE_MODELS_PATH,
        GetUsableModelsRequestSchema,
        { customModelIds: [] },
        GetUsableModelsResponseSchema,
      );
      const nextRecords = buildCatalog(response.models);
      this.records = nextRecords;
      this.refreshedAt = this.now();
      this.generation += 1;
      return this.listOpenAIModels();
    } catch (error) {
      if (
        this.refreshedAt !== null
        && this.now() - this.refreshedAt <= this.ttlMs
      ) {
        return this.listOpenAIModels();
      }
      if (this.refreshedAt !== null) {
        throw new CursorModelError("CURSOR_MODEL_CATALOG_STALE");
      }
      throw error;
    }
  }

  async resolve(alias) {
    if (
      this.refreshedAt === null
      || this.now() - this.refreshedAt > this.ttlMs
    ) {
      await this.refresh();
    }
    const record = this.records.get(alias);
    if (!record) {
      throw new CursorModelError("CURSOR_MODEL_NOT_FOUND");
    }
    return record;
  }

  listOpenAIModels() {
    return [...this.records.values()].map((record) => ({
      id: record.alias,
      object: "model",
      created: 0,
      owned_by: "cursor-direct",
      display_name: record.displayName,
      binding_sha256: modelBindingSha256(record.alias, record.requestModelId),
    }));
  }
}
