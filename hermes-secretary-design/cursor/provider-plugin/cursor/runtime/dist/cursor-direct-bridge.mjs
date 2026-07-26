// src/auth.mjs
import { createHash, randomBytes, randomUUID } from "node:crypto";
import {
  mkdir,
  open,
  readFile,
  rename,
  unlink
} from "node:fs/promises";
import { dirname, join } from "node:path";
var CURSOR_LOGIN_URL = "https://cursor.com/loginDeepControl";
var CURSOR_POLL_URL = "https://api2.cursor.sh/auth/poll";
var CURSOR_REFRESH_URL = "https://api2.cursor.sh/auth/exchange_user_api_key";
var DEFAULT_EXPIRY_MS = 60 * 60 * 1e3;
var JWT_SAFETY_WINDOW_MS = 5 * 60 * 1e3;
var CursorCredentialError = class extends Error {
  constructor(code, { status, retryable = false } = {}) {
    super(code);
    this.name = "CursorCredentialError";
    this.code = code;
    this.retryable = retryable;
    if (status !== void 0) {
      this.status = status;
    }
  }
};
function tokenExpiry(token, nowMs) {
  try {
    const parts = token.split(".");
    if (parts.length !== 3 || !parts[1]) {
      return nowMs + DEFAULT_EXPIRY_MS;
    }
    const payload = JSON.parse(
      Buffer.from(parts[1], "base64url").toString("utf8")
    );
    if (Number.isFinite(payload?.exp)) {
      return payload.exp * 1e3 - JWT_SAFETY_WINDOW_MS;
    }
  } catch {
  }
  return nowMs + DEFAULT_EXPIRY_MS;
}
function attachPersistencePath(credential, path) {
  if (path) {
    Object.defineProperty(credential, "persistPath", {
      value: path,
      enumerable: false,
      writable: false
    });
  }
  return credential;
}
function attachTokenPaths(credential, accessTokenFile, refreshTokenFile) {
  Object.defineProperties(credential, {
    accessTokenFile: {
      value: accessTokenFile,
      enumerable: false,
      writable: false
    },
    refreshTokenFile: {
      value: refreshTokenFile,
      enumerable: false,
      writable: false
    }
  });
  return credential;
}
async function readRequiredSecret(path, code) {
  let value;
  try {
    value = (await readFile(path, "utf8")).trim();
  } catch {
    throw new CursorCredentialError(code);
  }
  if (!value) {
    throw new CursorCredentialError(code);
  }
  return value;
}
async function loadCredential(config) {
  const nowMs = config.nowMs ?? Date.now();
  if (config.credentialFile) {
    let data;
    try {
      data = JSON.parse(await readFile(config.credentialFile, "utf8"));
    } catch {
      throw new CursorCredentialError("CURSOR_CREDENTIAL_FILE_INVALID");
    }
    if (typeof data?.access !== "string" || !data.access.trim()) {
      throw new CursorCredentialError("CURSOR_CREDENTIAL_FILE_INVALID");
    }
    const access2 = data.access.trim();
    const credential2 = {
      access: access2,
      expires: Number.isFinite(data.expires) ? data.expires : tokenExpiry(access2, nowMs)
    };
    if (typeof data.refresh === "string" && data.refresh.trim()) {
      credential2.refresh = data.refresh.trim();
    }
    return attachPersistencePath(credential2, config.credentialFile);
  }
  const accessPath = config.accessTokenFile ?? config.legacyApiKeyFile;
  if (!accessPath) {
    throw new CursorCredentialError("CURSOR_CREDENTIAL_PATH_REQUIRED");
  }
  const access = await readRequiredSecret(
    accessPath,
    "CURSOR_ACCESS_TOKEN_FILE_INVALID"
  );
  const credential = {
    access,
    expires: tokenExpiry(access, nowMs)
  };
  if (config.refreshTokenFile) {
    credential.refresh = await readRequiredSecret(
      config.refreshTokenFile,
      "CURSOR_REFRESH_TOKEN_FILE_INVALID"
    );
    return attachTokenPaths(
      credential,
      accessPath,
      config.refreshTokenFile
    );
  }
  return credential;
}
function isTokenExpiringSoon(token, nowMs = Date.now(), thresholdSeconds = 300) {
  try {
    const parts = token.split(".");
    if (parts.length !== 3 || !parts[1]) {
      return true;
    }
    const payload = JSON.parse(
      Buffer.from(parts[1], "base64url").toString("utf8")
    );
    return !Number.isFinite(payload?.exp) || payload.exp - Math.floor(nowMs / 1e3) < thresholdSeconds;
  } catch {
    return true;
  }
}
async function persistSecret(path, body) {
  const directory = dirname(path);
  await mkdir(directory, { recursive: true });
  const temporary = join(
    directory,
    `.${randomUUID()}.tmp-${process.pid}`
  );
  let handle;
  try {
    handle = await open(temporary, "wx", 384);
    await handle.writeFile(body, "utf8");
    await handle.sync();
    await handle.close();
    handle = void 0;
    await rename(temporary, path);
  } catch {
    await handle?.close().catch(() => {
    });
    await unlink(temporary).catch(() => {
    });
    throw new CursorCredentialError("CURSOR_CREDENTIAL_WRITE_FAILED");
  }
}
async function persistCredential(path, credential) {
  if (!path) {
    throw new CursorCredentialError("CURSOR_CREDENTIAL_PATH_REQUIRED");
  }
  const body = `${JSON.stringify({
    access: credential.access,
    refresh: credential.refresh,
    expires: credential.expires
  }, null, 2)}
`;
  await persistSecret(path, body);
}
async function refreshCursorCredential(credential, fetchImpl = fetch, nowMs = Date.now()) {
  if (typeof credential.refresh !== "string" || !credential.refresh) {
    throw new CursorCredentialError("CURSOR_REFRESH_TOKEN_REQUIRED");
  }
  let response;
  try {
    response = await fetchImpl(CURSOR_REFRESH_URL, {
      method: "POST",
      headers: {
        authorization: `Bearer ${credential.refresh}`,
        "content-type": "application/json"
      },
      body: "{}"
    });
  } catch {
    throw new CursorCredentialError("CURSOR_TOKEN_REFRESH_FAILED", {
      retryable: true
    });
  }
  if (!response.ok) {
    throw new CursorCredentialError("CURSOR_TOKEN_REFRESH_FAILED", {
      status: response.status,
      retryable: response.status >= 500
    });
  }
  let data;
  try {
    data = await response.json();
  } catch {
    throw new CursorCredentialError("CURSOR_TOKEN_REFRESH_INVALID_RESPONSE", {
      status: response.status
    });
  }
  if (typeof data?.accessToken !== "string" || !data.accessToken) {
    throw new CursorCredentialError("CURSOR_TOKEN_REFRESH_INVALID_RESPONSE", {
      status: response.status
    });
  }
  const refreshed = {
    access: data.accessToken,
    refresh: typeof data.refreshToken === "string" && data.refreshToken ? data.refreshToken : credential.refresh,
    expires: tokenExpiry(data.accessToken, nowMs)
  };
  attachPersistencePath(refreshed, credential.persistPath);
  if (credential.persistPath) {
    await persistCredential(credential.persistPath, refreshed);
  } else if (credential.accessTokenFile && credential.refreshTokenFile) {
    await persistSecret(credential.accessTokenFile, `${refreshed.access}
`);
    await persistSecret(credential.refreshTokenFile, `${refreshed.refresh}
`);
    attachTokenPaths(
      refreshed,
      credential.accessTokenFile,
      credential.refreshTokenFile
    );
  }
  return refreshed;
}
function generateCursorAuthParams({
  randomBytes: randomBytesImpl = randomBytes,
  randomUUID: randomUUIDImpl = randomUUID
} = {}) {
  const verifier = Buffer.from(randomBytesImpl(32)).toString("base64url");
  const challenge = createHash("sha256").update(verifier).digest("base64url");
  const uuid = randomUUIDImpl();
  const params = new URLSearchParams({
    challenge,
    uuid,
    mode: "login",
    redirectTarget: "cli"
  });
  return {
    verifier,
    challenge,
    uuid,
    loginUrl: `${CURSOR_LOGIN_URL}?${params.toString()}`
  };
}
async function pollCursorAuth(uuid, verifier, {
  fetchImpl = fetch,
  sleep = (milliseconds) => new Promise(
    (resolve) => setTimeout(resolve, milliseconds)
  ),
  maxAttempts = 150
} = {}) {
  let delay = 1e3;
  let consecutiveErrors = 0;
  const query = new URLSearchParams({ uuid, verifier });
  const url = `${CURSOR_POLL_URL}?${query.toString()}`;
  for (let attempt = 0; attempt < maxAttempts; attempt += 1) {
    await sleep(delay);
    try {
      const response = await fetchImpl(url);
      if (response.status === 404) {
        consecutiveErrors = 0;
        delay = Math.min(delay * 1.2, 1e4);
        continue;
      }
      if (!response.ok) {
        throw new CursorCredentialError("CURSOR_AUTH_POLL_FAILED", {
          status: response.status,
          retryable: response.status >= 500
        });
      }
      const data = await response.json();
      if (typeof data?.accessToken !== "string" || typeof data?.refreshToken !== "string") {
        throw new CursorCredentialError("CURSOR_AUTH_POLL_INVALID_RESPONSE");
      }
      return {
        accessToken: data.accessToken,
        refreshToken: data.refreshToken
      };
    } catch (error) {
      consecutiveErrors += 1;
      if (consecutiveErrors >= 3) {
        if (error instanceof CursorCredentialError) {
          throw error;
        }
        throw new CursorCredentialError("CURSOR_AUTH_POLL_FAILED", {
          retryable: true
        });
      }
    }
  }
  throw new CursorCredentialError("CURSOR_AUTH_POLL_TIMEOUT", {
    retryable: true
  });
}
async function loginCursorToFile({
  credentialPath,
  write,
  nowMs = Date.now(),
  generateAuthParams = generateCursorAuthParams,
  pollAuth = pollCursorAuth
}) {
  const params = generateAuthParams();
  write(`${params.loginUrl}
`);
  const tokens = await pollAuth(params.uuid, params.verifier);
  const credential = {
    access: tokens.accessToken,
    refresh: tokens.refreshToken,
    expires: tokenExpiry(tokens.accessToken, nowMs)
  };
  await persistCredential(credentialPath, credential);
  return attachPersistencePath(credential, credentialPath);
}

// src/diagnostics.mjs
var ALLOWED_FIELDS = /* @__PURE__ */ new Set([
  "correlation_id",
  "session_id",
  "model_alias",
  "model_display_id",
  "request_model_id",
  "catalog_generation",
  "tool_name",
  "exec_id",
  "frame_type",
  "byte_count",
  "state",
  "retryable",
  "error_code"
]);
var DiagnosticSink = class {
  constructor({ write, now = () => performance.now() }) {
    if (typeof write !== "function") {
      throw new TypeError("DiagnosticSink write must be a function");
    }
    this.write = write;
    this.now = now;
  }
  emit(event, fields = {}) {
    if (!/^[a-z][a-z0-9_]{0,63}$/.test(event)) {
      throw new Error("invalid diagnostic event");
    }
    for (const [field, value] of Object.entries(fields)) {
      if (!ALLOWED_FIELDS.has(field)) {
        throw new Error(`forbidden diagnostic field: ${field}`);
      }
      if (value !== null && !["string", "number", "boolean"].includes(typeof value)) {
        throw new Error(`invalid diagnostic value: ${field}`);
      }
    }
    const record = {
      event,
      monotonic_ms: this.now(),
      ...fields
    };
    this.write(`${JSON.stringify(record)}
`);
  }
};

// src/connect-framing.mjs
var HEADER_BYTES = 5;
var COMPRESSED_FLAG = 1;
var END_STREAM_FLAG = 2;
function encodeConnectEnvelope(payload, flags = 0) {
  const body = Buffer.from(payload);
  if (!Number.isInteger(flags) || flags < 0 || flags > 255) {
    throw new RangeError("Connect envelope flags must be one byte");
  }
  if (body.length > 4294967295) {
    throw new RangeError("Connect envelope payload exceeds uint32");
  }
  const encoded = Buffer.allocUnsafe(HEADER_BYTES + body.length);
  encoded[0] = flags;
  encoded.writeUInt32BE(body.length, 1);
  body.copy(encoded, HEADER_BYTES);
  return encoded;
}
var ConnectEnvelopeDecoder = class {
  constructor({ maxFrameBytes }) {
    if (!Number.isSafeInteger(maxFrameBytes) || maxFrameBytes < 0) {
      throw new RangeError("maxFrameBytes must be a non-negative safe integer");
    }
    this.maxFrameBytes = maxFrameBytes;
    this.header = Buffer.allocUnsafe(HEADER_BYTES);
    this.headerBytes = 0;
    this.flags = 0;
    this.payloadLength = null;
    this.payloadBytes = 0;
    this.payloadChunks = [];
  }
  push(chunk) {
    const input = Buffer.isBuffer(chunk) ? chunk : Buffer.from(chunk);
    const frames = [];
    let offset = 0;
    while (offset < input.length) {
      if (this.payloadLength === null) {
        const remaining = HEADER_BYTES - this.headerBytes;
        const byteCount = Math.min(remaining, input.length - offset);
        input.copy(
          this.header,
          this.headerBytes,
          offset,
          offset + byteCount
        );
        this.headerBytes += byteCount;
        offset += byteCount;
        if (this.headerBytes < HEADER_BYTES) {
          continue;
        }
        this.flags = this.header[0];
        this.payloadLength = this.header.readUInt32BE(1);
        if ((this.flags & COMPRESSED_FLAG) !== 0) {
          this.#reset();
          throw new Error("Connect envelope compression is unsupported");
        }
        if (this.payloadLength > this.maxFrameBytes) {
          const declaredLength = this.payloadLength;
          this.#reset();
          throw new Error(
            `Connect frame too large: ${declaredLength} > ${this.maxFrameBytes}`
          );
        }
        if (this.payloadLength === 0) {
          frames.push(this.#finishFrame());
        }
      }
      if (this.payloadLength !== null) {
        const remaining = this.payloadLength - this.payloadBytes;
        const byteCount = Math.min(remaining, input.length - offset);
        if (byteCount > 0) {
          this.payloadChunks.push(input.subarray(offset, offset + byteCount));
          this.payloadBytes += byteCount;
          offset += byteCount;
        }
        if (this.payloadBytes === this.payloadLength) {
          frames.push(this.#finishFrame());
        }
      }
    }
    return frames;
  }
  #finishFrame() {
    const frame = {
      flags: this.flags,
      payload: Buffer.concat(this.payloadChunks, this.payloadLength),
      endStream: (this.flags & END_STREAM_FLAG) !== 0
    };
    this.#reset();
    return frame;
  }
  #reset() {
    this.headerBytes = 0;
    this.flags = 0;
    this.payloadLength = null;
    this.payloadBytes = 0;
    this.payloadChunks = [];
  }
};

// src/server.mjs
var BRIDGE_PROTOCOL_VERSION = 1;
async function main() {
  throw new Error("cursor direct bridge is not initialized");
}
export {
  BRIDGE_PROTOCOL_VERSION,
  ConnectEnvelopeDecoder,
  DiagnosticSink,
  encodeConnectEnvelope,
  generateCursorAuthParams,
  isTokenExpiringSoon,
  loadCredential,
  loginCursorToFile,
  main,
  persistCredential,
  pollCursorAuth,
  refreshCursorCredential
};
