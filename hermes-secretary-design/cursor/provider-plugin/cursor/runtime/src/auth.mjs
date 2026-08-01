import { createHash, randomBytes, randomUUID } from "node:crypto";
import {
  mkdir,
  open,
  readFile,
  rename,
  unlink,
} from "node:fs/promises";
import { dirname, join } from "node:path";

const CURSOR_LOGIN_URL = "https://cursor.com/loginDeepControl";
const CURSOR_POLL_URL = "https://api2.cursor.sh/auth/poll";
const CURSOR_REFRESH_URL =
  "https://api2.cursor.sh/auth/exchange_user_api_key";
const DEFAULT_EXPIRY_MS = 60 * 60 * 1000;
const JWT_SAFETY_WINDOW_MS = 5 * 60 * 1000;


class CursorCredentialError extends Error {
  constructor(code, { status, retryable = false } = {}) {
    super(code);
    this.name = "CursorCredentialError";
    this.code = code;
    this.retryable = retryable;
    if (status !== undefined) {
      this.status = status;
    }
  }
}


function tokenExpiry(token, nowMs) {
  try {
    const parts = token.split(".");
    if (parts.length !== 3 || !parts[1]) {
      return nowMs + DEFAULT_EXPIRY_MS;
    }
    const payload = JSON.parse(
      Buffer.from(parts[1], "base64url").toString("utf8"),
    );
    if (Number.isFinite(payload?.exp)) {
      return payload.exp * 1000 - JWT_SAFETY_WINDOW_MS;
    }
  } catch {
    // A malformed API key is still usable for one bounded refresh interval.
  }
  return nowMs + DEFAULT_EXPIRY_MS;
}


function attachPersistencePath(credential, path) {
  if (path) {
    Object.defineProperty(credential, "persistPath", {
      value: path,
      enumerable: false,
      writable: false,
    });
  }
  return credential;
}


function attachTokenPaths(credential, accessTokenFile, refreshTokenFile) {
  Object.defineProperties(credential, {
    accessTokenFile: {
      value: accessTokenFile,
      enumerable: false,
      writable: false,
    },
    refreshTokenFile: {
      value: refreshTokenFile,
      enumerable: false,
      writable: false,
    },
  });
  return credential;
}


function attachApiKeyPath(credential, apiKeyFile) {
  Object.defineProperty(credential, "apiKeyFile", {
    value: apiKeyFile,
    enumerable: false,
    writable: false,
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


export async function loadCredential(config) {
  const nowMs = config.nowMs ?? Date.now();
  if (config.apiKeyFile) {
    const apiKey = await readRequiredSecret(
      config.apiKeyFile,
      "CURSOR_API_KEY_FILE_INVALID",
    );
    return attachApiKeyPath({
      access: apiKey,
      refresh: apiKey,
      expires: 0,
    }, config.apiKeyFile);
  }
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
    const access = data.access.trim();
    const credential = {
      access,
      expires: Number.isFinite(data.expires)
        ? data.expires
        : tokenExpiry(access, nowMs),
    };
    if (typeof data.refresh === "string" && data.refresh.trim()) {
      credential.refresh = data.refresh.trim();
    }
    return attachPersistencePath(credential, config.credentialFile);
  }

  const accessPath = config.accessTokenFile ?? config.legacyApiKeyFile;
  if (!accessPath) {
    throw new CursorCredentialError("CURSOR_CREDENTIAL_PATH_REQUIRED");
  }
  const access = await readRequiredSecret(
    accessPath,
    "CURSOR_ACCESS_TOKEN_FILE_INVALID",
  );
  const credential = {
    access,
    expires: tokenExpiry(access, nowMs),
  };
  if (config.refreshTokenFile) {
    credential.refresh = await readRequiredSecret(
      config.refreshTokenFile,
      "CURSOR_REFRESH_TOKEN_FILE_INVALID",
    );
    return attachTokenPaths(
      credential,
      accessPath,
      config.refreshTokenFile,
    );
  }
  return credential;
}


export async function loadLocalKey(path) {
  if (!path) {
    throw new CursorCredentialError("CURSOR_LOCAL_KEY_PATH_REQUIRED");
  }
  return readRequiredSecret(path, "CURSOR_LOCAL_KEY_FILE_INVALID");
}


export async function computeFileSha256(path) {
  if (!path) {
    throw new CursorCredentialError("CURSOR_BUNDLE_PATH_REQUIRED");
  }
  let bytes;
  try {
    bytes = await readFile(path);
  } catch {
    throw new CursorCredentialError("CURSOR_BUNDLE_READ_FAILED");
  }
  return `sha256:${createHash("sha256").update(bytes).digest("hex")}`;
}


export async function openDiagnosticFile(path) {
  if (!path) {
    throw new CursorCredentialError("CURSOR_DIAGNOSTICS_PATH_REQUIRED");
  }
  try {
    await mkdir(dirname(path), { recursive: true });
    const handle = await open(path, "a", 0o600);
    let queue = Promise.resolve();
    return {
      write(value) {
        queue = queue.then(() => handle.write(String(value)));
      },
      async close() {
        await queue;
        await handle.close();
      },
    };
  } catch {
    throw new CursorCredentialError("CURSOR_DIAGNOSTICS_OPEN_FAILED");
  }
}


export function isTokenExpiringSoon(
  token,
  nowMs = Date.now(),
  thresholdSeconds = 300,
) {
  try {
    const parts = token.split(".");
    if (parts.length !== 3 || !parts[1]) {
      return true;
    }
    const payload = JSON.parse(
      Buffer.from(parts[1], "base64url").toString("utf8"),
    );
    return (
      !Number.isFinite(payload?.exp)
      || payload.exp - Math.floor(nowMs / 1000) < thresholdSeconds
    );
  } catch {
    return true;
  }
}


async function persistSecret(path, body) {
  const directory = dirname(path);
  await mkdir(directory, { recursive: true });
  const temporary = join(
    directory,
    `.${randomUUID()}.tmp-${process.pid}`,
  );
  let handle;
  try {
    handle = await open(temporary, "wx", 0o600);
    await handle.writeFile(body, "utf8");
    await handle.sync();
    await handle.close();
    handle = undefined;
    await rename(temporary, path);
  } catch {
    await handle?.close().catch(() => {});
    await unlink(temporary).catch(() => {});
    throw new CursorCredentialError("CURSOR_CREDENTIAL_WRITE_FAILED");
  }
}


export async function persistCredential(path, credential) {
  if (!path) {
    throw new CursorCredentialError("CURSOR_CREDENTIAL_PATH_REQUIRED");
  }
  const body = `${JSON.stringify({
    access: credential.access,
    refresh: credential.refresh,
    expires: credential.expires,
  }, null, 2)}\n`;
  await persistSecret(path, body);
}


export async function refreshCursorCredential(
  credential,
  fetchImpl = fetch,
  nowMs = Date.now(),
) {
  const exchangeToken = credential.apiKeyFile
    ? await readRequiredSecret(
      credential.apiKeyFile,
      "CURSOR_API_KEY_FILE_INVALID",
    )
    : credential.refresh;
  if (typeof exchangeToken !== "string" || !exchangeToken) {
    throw new CursorCredentialError("CURSOR_REFRESH_TOKEN_REQUIRED");
  }
  let response;
  try {
    response = await fetchImpl(CURSOR_REFRESH_URL, {
      method: "POST",
      headers: {
        authorization: `Bearer ${exchangeToken}`,
        "content-type": "application/json",
      },
      body: "{}",
    });
  } catch {
    throw new CursorCredentialError("CURSOR_TOKEN_REFRESH_FAILED", {
      retryable: true,
    });
  }
  if (!response.ok) {
    throw new CursorCredentialError("CURSOR_TOKEN_REFRESH_FAILED", {
      status: response.status,
      retryable: response.status >= 500,
    });
  }

  let data;
  try {
    data = await response.json();
  } catch {
    throw new CursorCredentialError("CURSOR_TOKEN_REFRESH_INVALID_RESPONSE", {
      status: response.status,
    });
  }
  if (typeof data?.accessToken !== "string" || !data.accessToken) {
    throw new CursorCredentialError("CURSOR_TOKEN_REFRESH_INVALID_RESPONSE", {
      status: response.status,
    });
  }
  const refreshed = {
    access: data.accessToken,
    refresh: (
      typeof data.refreshToken === "string" && data.refreshToken
        ? data.refreshToken
        : credential.refresh
    ),
    expires: tokenExpiry(data.accessToken, nowMs),
  };
  attachPersistencePath(refreshed, credential.persistPath);
  if (credential.apiKeyFile) {
    attachApiKeyPath(refreshed, credential.apiKeyFile);
  }
  if (credential.persistPath) {
    await persistCredential(credential.persistPath, refreshed);
  } else if (credential.accessTokenFile && credential.refreshTokenFile) {
    await persistSecret(credential.accessTokenFile, `${refreshed.access}\n`);
    await persistSecret(credential.refreshTokenFile, `${refreshed.refresh}\n`);
    attachTokenPaths(
      refreshed,
      credential.accessTokenFile,
      credential.refreshTokenFile,
    );
  }
  return refreshed;
}


export function generateCursorAuthParams({
  randomBytes: randomBytesImpl = randomBytes,
  randomUUID: randomUUIDImpl = randomUUID,
} = {}) {
  const verifier = Buffer.from(randomBytesImpl(32)).toString("base64url");
  const challenge = createHash("sha256")
    .update(verifier)
    .digest("base64url");
  const uuid = randomUUIDImpl();
  const params = new URLSearchParams({
    challenge,
    uuid,
    mode: "login",
    redirectTarget: "cli",
  });
  return {
    verifier,
    challenge,
    uuid,
    loginUrl: `${CURSOR_LOGIN_URL}?${params.toString()}`,
  };
}


export async function pollCursorAuth(uuid, verifier, {
  fetchImpl = fetch,
  sleep = (milliseconds) => new Promise(
    (resolve) => setTimeout(resolve, milliseconds),
  ),
  maxAttempts = 150,
} = {}) {
  let delay = 1_000;
  let consecutiveErrors = 0;
  const query = new URLSearchParams({ uuid, verifier });
  const url = `${CURSOR_POLL_URL}?${query.toString()}`;

  for (let attempt = 0; attempt < maxAttempts; attempt += 1) {
    await sleep(delay);
    try {
      const response = await fetchImpl(url);
      if (response.status === 404) {
        consecutiveErrors = 0;
        delay = Math.min(delay * 1.2, 10_000);
        continue;
      }
      if (!response.ok) {
        throw new CursorCredentialError("CURSOR_AUTH_POLL_FAILED", {
          status: response.status,
          retryable: response.status >= 500,
        });
      }
      const data = await response.json();
      if (
        typeof data?.accessToken !== "string"
        || typeof data?.refreshToken !== "string"
      ) {
        throw new CursorCredentialError("CURSOR_AUTH_POLL_INVALID_RESPONSE");
      }
      return {
        accessToken: data.accessToken,
        refreshToken: data.refreshToken,
      };
    } catch (error) {
      consecutiveErrors += 1;
      if (consecutiveErrors >= 3) {
        if (error instanceof CursorCredentialError) {
          throw error;
        }
        throw new CursorCredentialError("CURSOR_AUTH_POLL_FAILED", {
          retryable: true,
        });
      }
    }
  }
  throw new CursorCredentialError("CURSOR_AUTH_POLL_TIMEOUT", {
    retryable: true,
  });
}


export async function loginCursorToFile({
  credentialPath,
  write,
  nowMs = Date.now(),
  generateAuthParams = generateCursorAuthParams,
  pollAuth = pollCursorAuth,
}) {
  const params = generateAuthParams();
  write(`${params.loginUrl}\n`);
  const tokens = await pollAuth(params.uuid, params.verifier);
  const credential = {
    access: tokens.accessToken,
    refresh: tokens.refreshToken,
    expires: tokenExpiry(tokens.accessToken, nowMs),
  };
  await persistCredential(credentialPath, credential);
  return attachPersistencePath(credential, credentialPath);
}
