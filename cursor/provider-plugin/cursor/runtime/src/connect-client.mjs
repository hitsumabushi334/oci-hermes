import http2 from "node:http2";

import { create, fromBinary, toBinary } from "@bufbuild/protobuf";

import {
  ConnectEnvelopeDecoder,
  encodeConnectEnvelope,
} from "./connect-framing.mjs";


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
    discoveryClientVersion = clientVersion,
    timeoutMs = 30_000,
    maxResponseBytes = 8 * 1024 * 1024,
    ghostMode = true,
  }) {
    this.authority = authority;
    this.getAccessToken = getAccessToken ?? (async () => accessToken);
    this.clientVersion = clientVersion;
    this.discoveryClientVersion = discoveryClientVersion;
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
        te: "trailers",
        authorization: `Bearer ${accessToken}`,
        "x-ghost-mode": String(this.ghostMode),
        "x-cursor-client-version": this.discoveryClientVersion,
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

  async openRun({
    path = "/agent.v1.AgentService/Run",
    requestSchema,
    responseSchema,
    onMessage,
    firstEventTimeoutMs = this.timeoutMs,
    idleTimeoutMs = this.timeoutMs,
  }) {
    const accessToken = await this.getAccessToken();
    if (typeof accessToken !== "string" || !accessToken) {
      throw new CursorConnectError("CURSOR_ACCESS_TOKEN_REQUIRED");
    }

    const session = http2.connect(this.authority);
    const decoder = new ConnectEnvelopeDecoder({
      maxFrameBytes: this.maxResponseBytes,
    });
    let stream;
    let responseHeaders;
    let settled = false;
    let cleanConnectEnd = false;
    let firstMessageSeen = false;
    let idlePaused = false;
    let firstEventTimer;
    let idleTimer;
    let closeGraceTimer;
    let processing = Promise.resolve();
    let resolveDone;
    let rejectDone;
    const done = new Promise((resolve, reject) => {
      resolveDone = resolve;
      rejectDone = reject;
    });

    const clearTimers = () => {
      clearTimeout(firstEventTimer);
      clearTimeout(idleTimer);
      clearTimeout(closeGraceTimer);
    };
    const finish = (error, destroy = false) => {
      if (settled) {
        return;
      }
      settled = true;
      clearTimers();
      if (destroy) {
        stream?.close(http2.constants.NGHTTP2_CANCEL);
        session.destroy();
      } else {
        session.close();
      }
      if (error) {
        rejectDone(error);
      } else {
        resolveDone();
      }
    };
    const fail = (code, options = {}) => {
      finish(
        code instanceof Error
          ? code
          : new CursorConnectError(code, options),
        true,
      );
    };
    const armFirstEvent = () => {
      if (
        firstMessageSeen
        || settled
        || !Number.isFinite(firstEventTimeoutMs)
        || firstEventTimeoutMs <= 0
      ) {
        return;
      }
      clearTimeout(firstEventTimer);
      firstEventTimer = setTimeout(() => {
        fail("CURSOR_CONNECT_FIRST_EVENT_TIMEOUT", { retryable: true });
      }, firstEventTimeoutMs);
      firstEventTimer.unref?.();
    };
    const armIdle = () => {
      clearTimeout(idleTimer);
      if (
        idlePaused
        || settled
        || !firstMessageSeen
        || !Number.isFinite(idleTimeoutMs)
        || idleTimeoutMs <= 0
      ) {
        return;
      }
      idleTimer = setTimeout(() => {
        fail("CURSOR_CONNECT_IDLE_TIMEOUT", { retryable: true });
      }, idleTimeoutMs);
      idleTimer.unref?.();
    };
    const observeMessage = () => {
      firstMessageSeen = true;
      clearTimeout(firstEventTimer);
      armIdle();
    };

    session.once("error", () => {
      fail("CURSOR_CONNECT_FAILED", { retryable: true });
    });

    stream = session.request({
      ":method": "POST",
      ":path": path,
      "content-type": "application/connect+proto",
      "connect-protocol-version": "1",
      te: "trailers",
      authorization: `Bearer ${accessToken}`,
      "x-ghost-mode": String(this.ghostMode),
      "x-cursor-client-version": this.clientVersion,
      "x-cursor-client-type": "cli",
      "x-request-id": globalThis.crypto.randomUUID(),
    });

    stream.once("response", (headers) => {
      responseHeaders = headers;
      const status = Number(headers[":status"]);
      if (!Number.isInteger(status) || status < 200 || status >= 300) {
        fail("CURSOR_CONNECT_HTTP_ERROR", {
          status,
          retryable: status >= 500,
        });
        return;
      }
      const contentType = String(headers["content-type"] ?? "");
      if (!contentType.startsWith("application/connect+proto")) {
        fail("CURSOR_CONNECT_CONTENT_TYPE_INVALID");
      }
    });
    stream.on("data", (chunk) => {
      if (settled) {
        return;
      }
      let frames;
      try {
        frames = decoder.push(chunk);
      } catch {
        fail("CURSOR_CONNECT_INVALID_RESPONSE");
        return;
      }
      for (const frame of frames) {
        if (frame.endStream) {
          cleanConnectEnd = true;
          try {
            const trailer = JSON.parse(frame.payload.toString("utf8"));
            if (trailer?.error) {
              fail("CURSOR_CONNECT_END_ERROR");
              return;
            }
          } catch {
            fail("CURSOR_CONNECT_END_INVALID");
            return;
          }
          continue;
        }
        observeMessage();
        processing = processing.then(async () => {
          const message = fromBinary(responseSchema, frame.payload);
          await onMessage?.(message);
        }).catch(() => {
          fail("CURSOR_CONNECT_MESSAGE_HANDLER_FAILED");
        });
      }
    });
    stream.once("trailers", (trailers) => {
      const status = String(trailers["grpc-status"] ?? "0");
      if (status !== "0") {
        fail("CURSOR_CONNECT_TRAILER_ERROR");
      }
    });
    stream.once("error", () => {
      fail("CURSOR_CONNECT_FAILED", { retryable: true });
    });
    stream.once("end", () => {
      if (settled) {
        return;
      }
      void processing.then(() => {
        if (!cleanConnectEnd) {
          fail("CURSOR_CONNECT_END_MISSING");
          return;
        }
        finish();
      });
    });

    return {
      get responseHeaders() {
        return responseHeaders;
      },
      get closed() {
        return settled || stream.closed || stream.destroyed;
      },
      done,
      write(message) {
        if (settled || stream.closed || stream.destroyed) {
          throw new CursorConnectError("CURSOR_CONNECT_STREAM_CLOSED");
        }
        const encoded = toBinary(
          requestSchema,
          create(requestSchema, message ?? {}),
        );
        stream.write(encodeConnectEnvelope(encoded));
        armFirstEvent();
      },
      pauseIdle() {
        idlePaused = true;
        clearTimeout(idleTimer);
      },
      resumeIdle() {
        idlePaused = false;
        armIdle();
      },
      expectClose(graceMs) {
        clearTimeout(closeGraceTimer);
        if (settled || !Number.isFinite(graceMs) || graceMs <= 0) {
          return;
        }
        closeGraceTimer = setTimeout(() => {
          fail("CURSOR_CONNECT_CLOSE_TIMEOUT", { retryable: true });
        }, graceMs);
        closeGraceTimer.unref?.();
      },
      close() {
        if (!settled) {
          stream.close();
          finish();
        }
      },
      destroy() {
        fail("CURSOR_CONNECT_ABORTED");
      },
    };
  }
}
