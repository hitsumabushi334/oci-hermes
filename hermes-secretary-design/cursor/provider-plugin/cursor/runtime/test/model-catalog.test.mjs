import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import http2 from "node:http2";
import test from "node:test";

import { create, fromBinary, toBinary } from "@bufbuild/protobuf";

import {
  GetUsableModelsRequestSchema,
  GetUsableModelsResponseSchema,
} from "../gen/agent_pb.js";
import {
  CursorConnectClient,
  CursorModelCatalog,
} from "../dist/cursor-direct-bridge.mjs";


async function listen(server) {
  await new Promise((resolve, reject) => {
    server.once("error", reject);
    server.listen(0, "127.0.0.1", resolve);
  });
  const address = server.address();
  return `http://127.0.0.1:${address.port}`;
}


async function close(server) {
  await new Promise((resolve, reject) => {
    server.close((error) => error ? reject(error) : resolve());
  });
}


function modelResponse(models) {
  return create(GetUsableModelsResponseSchema, { models });
}


test("discovers models over h2c and keeps the wire model ID internal", async () => {
  let requestHeaders;
  let requestMessage;
  const server = http2.createServer();
  server.on("stream", (stream, headers) => {
    const chunks = [];
    requestHeaders = headers;
    stream.on("data", (chunk) => chunks.push(chunk));
    stream.on("end", () => {
      requestMessage = fromBinary(
        GetUsableModelsRequestSchema,
        Buffer.concat(chunks),
      );
      const response = modelResponse([{
        modelId: "wire-composer-2-5-202607",
        displayModelId: "composer-2.5",
        displayName: "Composer 2.5",
        aliases: ["composer-2.5"],
      }]);
      stream.respond({
        ":status": 200,
        "content-type": "application/proto",
      });
      stream.end(toBinary(GetUsableModelsResponseSchema, response));
    });
  });
  const authority = await listen(server);

  try {
    const client = new CursorConnectClient({
      authority,
      accessToken: "test-token",
      clientVersion: "run-2026.07.26",
      discoveryClientVersion: "catalog-2026.07.26",
      timeoutMs: 2_000,
      maxResponseBytes: 64 * 1024,
    });
    const catalog = new CursorModelCatalog({ client, now: () => 1_000 });
    await catalog.refresh();

    const record = await catalog.resolve("cursor-model-composer-2-5@1");
    const [openAIModel] = catalog.listOpenAIModels();

    assert.deepEqual(requestMessage.customModelIds, []);
    assert.equal(
      requestHeaders[":path"],
      "/agent.v1.AgentService/GetUsableModels",
    );
    assert.equal(requestHeaders.authorization, "Bearer test-token");
    assert.equal(requestHeaders["x-ghost-mode"], "true");
    assert.equal(
      requestHeaders["x-cursor-client-version"],
      "catalog-2026.07.26",
    );
    assert.equal(requestHeaders["x-cursor-client-type"], "cli");
    assert.equal(requestHeaders.te, "trailers");
    assert.equal(Object.hasOwn(requestHeaders, "connect-protocol-version"), false);
    assert.equal(record.requestModelId, "wire-composer-2-5-202607");
    assert.equal(record.displayModelId, "composer-2.5");
    assert.equal(openAIModel.id, "cursor-model-composer-2-5@1");
    assert.equal(
      openAIModel.binding_sha256,
      createHash("sha256")
        .update("cursor-model-composer-2-5@1\0wire-composer-2-5-202607")
        .digest("hex"),
    );
    assert.equal(JSON.stringify(openAIModel).includes("wire-composer"), false);
  } finally {
    await close(server);
  }
});


test("assigns deterministic collision suffixes after sorting wire IDs", async () => {
  const client = {
    unary: async () => modelResponse([
      {
        modelId: "wire-z",
        displayModelId: "z",
        displayName: "Composer 2.5",
      },
      {
        modelId: "wire-a",
        displayModelId: "a",
        displayName: "Composer 2.5",
      },
    ]),
  };
  const catalog = new CursorModelCatalog({ client, now: () => 1_000 });

  await catalog.refresh();

  assert.equal(
    (await catalog.resolve("cursor-model-composer-2-5@1")).requestModelId,
    "wire-a",
  );
  assert.equal(
    (await catalog.resolve("cursor-model-composer-2-5-2@1")).requestModelId,
    "wire-z",
  );
});


test("rejects unknown aliases and raw wire model IDs without fallback", async () => {
  const client = {
    unary: async () => modelResponse([{
      modelId: "wire-composer",
      displayName: "Composer",
    }]),
  };
  const catalog = new CursorModelCatalog({ client, now: () => 1_000 });
  await catalog.refresh();

  for (const model of ["missing", "wire-composer"]) {
    await assert.rejects(
      catalog.resolve(model),
      (error) => error.code === "CURSOR_MODEL_NOT_FOUND",
    );
  }
});


test("retains a last good catalog only inside its TTL", async () => {
  let now = 1_000;
  let shouldFail = false;
  const client = {
    unary: async () => {
      if (shouldFail) {
        throw new Error("upstream unavailable");
      }
      return modelResponse([{
        modelId: "wire-composer",
        displayName: "Composer",
      }]);
    },
  };
  const catalog = new CursorModelCatalog({
    client,
    ttlMs: 100,
    now: () => now,
  });
  await catalog.refresh();
  shouldFail = true;

  now = 1_050;
  await catalog.refresh();
  assert.equal(catalog.generation, 1);
  assert.equal(
    (await catalog.resolve("cursor-model-composer@1")).requestModelId,
    "wire-composer",
  );

  now = 1_101;
  await assert.rejects(
    catalog.refresh(),
    (error) => error.code === "CURSOR_MODEL_CATALOG_STALE",
  );
  await assert.rejects(
    catalog.resolve("cursor-model-composer@1"),
    (error) => error.code === "CURSOR_MODEL_CATALOG_STALE",
  );
});



test("refreshes an expired catalog before resolving an alias", async () => {
  let now = 1_000;
  let calls = 0;
  const client = {
    unary: async () => {
      calls += 1;
      return modelResponse([{
        modelId: "wire-composer",
        displayName: "Composer",
      }]);
    },
  };
  const catalog = new CursorModelCatalog({
    client,
    ttlMs: 100,
    now: () => now,
  });
  await catalog.refresh();
  now = 1_101;

  const record = await catalog.resolve("cursor-model-composer@1");

  assert.equal(record.requestModelId, "wire-composer");
  assert.equal(calls, 2);
  assert.equal(catalog.generation, 2);
});
