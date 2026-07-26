import http2 from "node:http2";

import { create, fromBinary, toBinary } from "@bufbuild/protobuf";

import { ConnectEnvelopeDecoder } from "./connect-framing.mjs";


class CursorConnectError extends Error {
  constructor(code, { status, retryable = false } = {}) {
    super(code);
    this.name = "CursorConnectError";
    this.code = code;
    this.retryable = retryable;
    if (status !== undefined) {
      this.status = status;
    }
  }
}


export class CursorConnectClient {
  constructor({
    authority = "https://api2.cursor.sh",
    accessToken,
    getAccessToken,
    clientVersion,
    timeoutMs = 30_000,
    maxResponseBytes = 8 * 1024 * 1024,
    ghostMode = true,
  }) {
    this.authority = authority;
    this.getAccessToken = getAccessToken ?? (async () => accessToken);
    this.clientVersion = clientVersion;
    this.timeoutMs = timeoutMs;
    this.maxResponseBytes = maxResponseBytes;
    this.ghostMode = ghostMode;
  }

  async unary(path, requestSchema, request, responseSchema) {
    const accessToken = await this.getAccessToken();
    if (typeof accessToken !== "string" || !accessToken) {
      throw new CursorConnectError("CURSOR_ACCESS_TOKEN_REQUIRED");
    }
    const requestMessage = create(requestSchema, request ?? {});
    const requestBody = Buffer.from(toBinary(requestSchema, requestMessage));
    const session = http2.connect(this.authority);

    return new Promise((resolve, reject) => {
      let settled = false;
      let responseHeaders;
      let responseBytes = 0;
      const responseChunks = [];

      const finish = (error, value, destroy = false) => {
        if (settled) {
          return;
        }
        settled = true;
        if (destroy) {
          session.destroy();
        } else {
          session.close();
        }
        if (error) {
          reject(error);
        } else {
          resolve(value);
        }
      };

      session.once("error", () => {
        finish(
          new CursorConnectError("CURSOR_CONNECT_FAILED", {
            retryable: true,
          }),
          undefined,
          true,
        );
      });

      const stream = session.request({
        ":method": "POST",
        ":path": path,
        "content-type": "application/proto",
        "connect-protocol-version": "1",
        authorization: `Bearer ${accessToken}`,
        "x-ghost-mode": String(this.ghostMode),
        "x-cursor-client-version": this.clientVersion,
        "x-cursor-client-type": "cli",
      });

      stream.setTimeout(this.timeoutMs, () => {
        stream.close(http2.constants.NGHTTP2_CANCEL);
        finish(
          new CursorConnectError("CURSOR_CONNECT_TIMEOUT", {
            retryable: true,
          }),
          undefined,
          true,
        );
      });
      stream.once("error", () => {
        finish(
          new CursorConnectError("CURSOR_CONNECT_FAILED", {
            retryable: true,
          }),
          undefined,
          true,
        );
      });
      stream.once("response", (headers) => {
        responseHeaders = headers;
        const status = Number(headers[":status"]);
        if (!Number.isInteger(status) || status < 200 || status >= 300) {
          stream.close(http2.constants.NGHTTP2_CANCEL);
          finish(
            new CursorConnectError("CURSOR_CONNECT_HTTP_ERROR", {
              status,
              retryable: status >= 500,
            }),
            undefined,
            true,
          );
        }
      });
      stream.on("data", (chunk) => {
        if (settled) {
          return;
        }
        responseBytes += chunk.length;
        if (responseBytes > this.maxResponseBytes) {
          stream.close(http2.constants.NGHTTP2_CANCEL);
          finish(
            new CursorConnectError("CURSOR_CONNECT_RESPONSE_TOO_LARGE"),
            undefined,
            true,
          );
          return;
        }
        responseChunks.push(chunk);
      });
      stream.once("end", () => {
        if (settled) {
          return;
        }
        try {
          const body = Buffer.concat(responseChunks, responseBytes);
          const contentType = String(responseHeaders?.["content-type"] ?? "");
          let protobuf = body;
          if (contentType.startsWith("application/connect+proto")) {
            const frames = new ConnectEnvelopeDecoder({
              maxFrameBytes: this.maxResponseBytes,
            }).push(body);
            const messageFrame = frames.find((frame) => !frame.endStream);
            if (!messageFrame) {
              throw new CursorConnectError(
                "CURSOR_CONNECT_RESPONSE_MISSING_MESSAGE",
              );
            }
            protobuf = messageFrame.payload;
          }
          const message = fromBinary(responseSchema, protobuf);
          finish(undefined, message);
        } catch (error) {
          finish(
            error instanceof CursorConnectError
              ? error
              : new CursorConnectError("CURSOR_CONNECT_INVALID_RESPONSE"),
            undefined,
            true,
          );
        }
      });

      stream.end(requestBody);
    });
  }
}
