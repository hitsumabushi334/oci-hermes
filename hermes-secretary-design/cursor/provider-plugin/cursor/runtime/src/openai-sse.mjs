function safeErrorCode(value) {
  return (
    typeof value === "string"
    && /^[A-Z][A-Z0-9_]{0,63}$/.test(value)
  ) ? value : "CURSOR_DIRECT_ERROR";
}


export class OpenAIStreamWriter {
  constructor(response, {
    completionId,
    model,
    now = Date.now,
    onEvent = null,
  }) {
    this.response = response;
    this.completionId = completionId;
    this.model = model;
    this.now = now;
    this.onEvent = typeof onEvent === "function" ? onEvent : null;
    this.started = false;
    this.closed = false;
    this.sentRole = false;
    this.hasVisibleOutput = false;
  }

  writeText(text) {
    if (!text) {
      return;
    }
    this.hasVisibleOutput = true;
    this.#writeChunk({
      choices: [{
        index: 0,
        delta: this.#withRole({ content: text }),
        finish_reason: null,
      }],
    });
    this.#emit("content_chunk", { byte_count: Buffer.byteLength(text, "utf8") });
  }

  writeReasoning(text) {
    if (!text) {
      return;
    }
    this.hasVisibleOutput = true;
    this.#writeChunk({
      choices: [{
        index: 0,
        delta: this.#withRole({ reasoning_content: text }),
        finish_reason: null,
      }],
    });
    this.#emit("reasoning_chunk", { byte_count: Buffer.byteLength(text, "utf8") });
  }

  writeToolCall({
    id,
    name,
    arguments: argumentText,
    index = 0,
  }) {
    this.hasVisibleOutput = true;
    this.#writeChunk({
      choices: [{
        index: 0,
        delta: this.#withRole({
          tool_calls: [{
            index,
            id,
            type: "function",
            function: {
              name,
              arguments: argumentText,
            },
          }],
        }),
        finish_reason: null,
      }],
    });
  }

  finish(reason = "stop") {
    if (this.closed) {
      return;
    }
    this.#writeChunk({
      choices: [{
        index: 0,
        delta: {},
        finish_reason: reason,
      }],
    });
    this.#writeRaw("data: [DONE]\n\n");
    this.#emit("stream_completed", { state: reason });
    this.closed = true;
    this.response.end();
  }

  failBeforeHeaders(errorCode, status = 502) {
    if (this.closed) {
      return;
    }
    const code = safeErrorCode(errorCode);
    const error = {
      error: {
        message: code,
        type: "cursor_direct_error",
        code,
      },
    };
    if (!this.started) {
      this.response.statusCode = status;
      this.response.setHeader(
        "content-type",
        "application/json; charset=utf-8",
      );
      this.closed = true;
      this.response.end(JSON.stringify(error));
      return;
    }
    this.#writeRaw(`data: ${JSON.stringify(error)}\n\n`);
    this.#writeRaw("data: [DONE]\n\n");
    this.closed = true;
    this.response.end();
  }

  #emit(event, fields) {
    try {
      this.onEvent?.(event, fields);
    } catch {
      // Diagnostics are deliberately non-authoritative for request success.
    }
  }

  #start() {
    if (this.started) {
      return;
    }
    this.response.statusCode = 200;
    this.response.setHeader(
      "content-type",
      "text/event-stream; charset=utf-8",
    );
    this.response.setHeader("cache-control", "no-cache, no-transform");
    this.response.setHeader("connection", "keep-alive");
    this.response.flushHeaders?.();
    this.started = true;
  }

  #withRole(delta) {
    if (this.sentRole) {
      return delta;
    }
    this.sentRole = true;
    return { role: "assistant", ...delta };
  }

  #writeChunk(fields) {
    const chunk = {
      id: this.completionId,
      object: "chat.completion.chunk",
      created: Math.floor(this.now() / 1000),
      model: this.model,
      ...fields,
    };
    this.#writeRaw(`data: ${JSON.stringify(chunk)}\n\n`);
  }

  #writeRaw(value) {
    if (this.closed) {
      return;
    }
    this.#start();
    this.response.write(value);
    this.response.flush?.();
  }
}
