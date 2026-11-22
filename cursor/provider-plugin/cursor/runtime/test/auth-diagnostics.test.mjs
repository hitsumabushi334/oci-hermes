import assert from "node:assert/strict";
import { mkdtemp, readFile, readdir, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";

import {
  DiagnosticSink,
  generateCursorAuthParams,
  isTokenExpiringSoon,
  loadCredential,
  loginCursorToFile,
  persistCredential,
  pollCursorAuth,
  refreshCursorCredential,
} from "../dist/cursor-direct-bridge.mjs";


async function fixtureDirectory() {
  return mkdtemp(join(tmpdir(), "hermes-cursor-auth-"));
}


test("loads a plain access token only from the configured file", async () => {
  const directory = await fixtureDirectory();
  const accessTokenFile = join(directory, "access-token");
  await writeFile(accessTokenFile, "header.payload.signature\n", "utf8");

  const credential = await loadCredential({
    accessTokenFile,
    nowMs: 1_700_000_000_000,
  });

  assert.equal(credential.access, "header.payload.signature");
  assert.equal(credential.refresh, undefined);
  assert.equal(credential.expires, 1_700_003_600_000);
});


test("loads an opaque Cursor API key as a refresh bootstrap without mutating it", async () => {
  const directory = await fixtureDirectory();
  const apiKeyFile = join(directory, "cursor-api-key");
  await writeFile(apiKeyFile, "opaque-api-key\n", "utf8");

  const credential = await loadCredential({
    apiKeyFile,
    nowMs: 1_700_000_000_000,
  });

  assert.equal(credential.access, "opaque-api-key");
  assert.equal(credential.refresh, "opaque-api-key");
  assert.equal(credential.expires, 0);

  const refreshed = await refreshCursorCredential(
    credential,
    async () => Response.json({
      accessToken: "short-lived-access",
      refreshToken: "rotated-refresh",
    }),
    1_700_000_000_000,
  );

  assert.equal(refreshed.access, "short-lived-access");
  assert.equal(refreshed.refresh, "rotated-refresh");
  assert.equal(await readFile(apiKeyFile, "utf8"), "opaque-api-key\n");
});

test("reuses the opaque Cursor API key for every access token exchange", async () => {
  const directory = await fixtureDirectory();
  const apiKeyFile = join(directory, "cursor-api-key");
  await writeFile(apiKeyFile, "opaque-api-key\n", "utf8");
  const authorizations = [];
  let exchange = 0;
  const fetchImpl = async (_url, options) => {
    authorizations.push(options.headers.authorization);
    exchange += 1;
    return Response.json({
      accessToken: `short-lived-access-${exchange}`,
      refreshToken: `rotated-refresh-${exchange}`,
    });
  };

  let credential = await loadCredential({ apiKeyFile });
  credential = await refreshCursorCredential(credential, fetchImpl);
  credential = await refreshCursorCredential(credential, fetchImpl);

  assert.deepEqual(authorizations, [
    "Bearer opaque-api-key",
    "Bearer opaque-api-key",
  ]);
  assert.equal(credential.access, "short-lived-access-2");
  assert.equal(await readFile(apiKeyFile, "utf8"), "opaque-api-key\n");
});

test("detects a JWT inside and outside the refresh threshold", () => {
  const payload = Buffer.from(JSON.stringify({ exp: 1_700_000_600 }))
    .toString("base64url");
  const token = `header.${payload}.signature`;

  assert.equal(isTokenExpiringSoon(token, 1_700_000_000_000, 300), false);
  assert.equal(isTokenExpiringSoon(token, 1_700_000_301_000, 300), true);
  assert.equal(isTokenExpiringSoon("not-a-jwt", 1_700_000_000_000, 300), true);
});


test("refresh errors never include upstream response text or credentials", async () => {
  const secret = "refresh-secret";

  await assert.rejects(
    refreshCursorCredential(
      { access: "expired-access", refresh: secret, expires: 0 },
      async () => new Response(`leaked ${secret}`, { status: 401 }),
    ),
    (error) => (
      error.code === "CURSOR_TOKEN_REFRESH_FAILED"
      && error.status === 401
      && !String(error).includes(secret)
      && !String(error).includes("expired-access")
      && !String(error).includes("leaked")
    ),
  );
});


test("persists refreshed access and refresh token files", async () => {
  const directory = await fixtureDirectory();
  const accessTokenFile = join(directory, "access-token");
  const refreshTokenFile = join(directory, "refresh-token");
  await writeFile(accessTokenFile, "old-access\n", "utf8");
  await writeFile(refreshTokenFile, "old-refresh\n", "utf8");
  const credential = await loadCredential({
    accessTokenFile,
    refreshTokenFile,
    nowMs: 1_700_000_000_000,
  });

  await refreshCursorCredential(
    credential,
    async () => Response.json({
      accessToken: "new-access",
      refreshToken: "new-refresh",
    }),
    1_700_000_000_000,
  );

  assert.equal(await readFile(accessTokenFile, "utf8"), "new-access\n");
  assert.equal(await readFile(refreshTokenFile, "utf8"), "new-refresh\n");
  assert.deepEqual(
    (await readdir(directory)).filter((name) => name.includes(".tmp-")),
    [],
  );
});


test("persists refreshed JSON credentials atomically", async () => {
  const directory = await fixtureDirectory();
  const credentialPath = join(directory, "credential.json");
  await persistCredential(credentialPath, {
    access: "old-access",
    refresh: "old-refresh",
    expires: 1,
  });
  const credential = await loadCredential({
    credentialFile: credentialPath,
    nowMs: 1_700_000_000_000,
  });

  const refreshed = await refreshCursorCredential(
    credential,
    async () => Response.json({
      accessToken: "new-access",
      refreshToken: "new-refresh",
    }),
  );

  assert.equal(refreshed.access, "new-access");
  assert.equal(refreshed.refresh, "new-refresh");
  assert.deepEqual(
    JSON.parse(await readFile(credentialPath, "utf8")),
    {
      access: "new-access",
      refresh: "new-refresh",
      expires: refreshed.expires,
    },
  );
  assert.deepEqual(
    (await readdir(directory)).filter((name) => name.includes(".tmp-")),
    [],
  );
});


test("diagnostics reject content-bearing and credential fields", () => {
  const lines = [];
  const sink = new DiagnosticSink({
    now: () => 42.5,
    write: (line) => lines.push(JSON.parse(line)),
  });

  for (const field of ["prompt", "arguments", "result", "token"]) {
    assert.throws(
      () => sink.emit("run_started", { [field]: "secret" }),
      /forbidden diagnostic field/,
    );
  }
  sink.emit("run_started", {
    correlation_id: "r1",
    model_alias: "cursor-model-composer-2-5@1",
  });

  assert.deepEqual(lines, [{
    event: "run_started",
    monotonic_ms: 42.5,
    correlation_id: "r1",
    model_alias: "cursor-model-composer-2-5@1",
  }]);
});


test("generates deterministic PKCE login parameters without opening a browser", () => {
  const params = generateCursorAuthParams({
    randomBytes: () => Buffer.alloc(32, 0xab),
    randomUUID: () => "12345678-1234-4234-8234-123456789abc",
  });

  assert.equal(
    params.verifier,
    "q6urq6urq6urq6urq6urq6urq6urq6urq6urq6urq6s",
  );
  assert.equal(
    params.challenge,
    "DpR3z0YFvjwi8HL7szpZiHe1HsCgl9lkvwZpTeD8SX4",
  );
  assert.equal(
    params.loginUrl,
    "https://cursor.com/loginDeepControl"
      + "?challenge=DpR3z0YFvjwi8HL7szpZiHe1HsCgl9lkvwZpTeD8SX4"
      + "&uuid=12345678-1234-4234-8234-123456789abc"
      + "&mode=login&redirectTarget=cli",
  );
});


test("writes only the login URL while persisting OAuth credentials", async () => {
  const directory = await fixtureDirectory();
  const credentialPath = join(directory, "credential.json");
  const output = [];

  await loginCursorToFile({
    credentialPath,
    write: (line) => output.push(line),
    nowMs: 1_700_000_000_000,
    generateAuthParams: () => ({
      verifier: "verifier",
      challenge: "challenge",
      uuid: "uuid",
      loginUrl: "https://cursor.com/loginDeepControl?safe=1",
    }),
    pollAuth: async () => ({
      accessToken: "access-secret",
      refreshToken: "refresh-secret",
    }),
  });

  assert.deepEqual(output, ["https://cursor.com/loginDeepControl?safe=1\n"]);
  assert.deepEqual(
    JSON.parse(await readFile(credentialPath, "utf8")),
    {
      access: "access-secret",
      refresh: "refresh-secret",
      expires: 1_700_003_600_000,
    },
  );
  assert.equal(output.join("").includes("secret"), false);
});


test("poll errors preserve the stable HTTP status without reading content", async () => {
  await assert.rejects(
    pollCursorAuth("uuid", "verifier", {
      fetchImpl: async () => new Response("sensitive body", { status: 503 }),
      sleep: async () => {},
      maxAttempts: 3,
    }),
    (error) => (
      error.code === "CURSOR_AUTH_POLL_FAILED"
      && error.status === 503
      && !String(error).includes("sensitive body")
    ),
  );
});


test("polls Cursor auth through a 404 and returns credentials", async () => {
  const responses = [
    new Response(null, { status: 404 }),
    Response.json({
      accessToken: "access",
      refreshToken: "refresh",
    }),
  ];
  const delays = [];

  const credential = await pollCursorAuth("uuid-value", "verifier-value", {
    fetchImpl: async (url) => {
      assert.equal(
        url,
        "https://api2.cursor.sh/auth/poll"
          + "?uuid=uuid-value&verifier=verifier-value",
      );
      return responses.shift();
    },
    sleep: async (milliseconds) => delays.push(milliseconds),
    maxAttempts: 2,
  });

  assert.deepEqual(credential, {
    accessToken: "access",
    refreshToken: "refresh",
  });
  assert.deepEqual(delays, [1_000, 1_200]);
});
