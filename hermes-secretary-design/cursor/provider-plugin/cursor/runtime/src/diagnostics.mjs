const ALLOWED_FIELDS = new Set([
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
  "error_code",
]);


export class DiagnosticSink {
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
      if (
        value !== null
        && !["string", "number", "boolean"].includes(typeof value)
      ) {
        throw new Error(`invalid diagnostic value: ${field}`);
      }
    }
    const record = {
      event,
      monotonic_ms: this.now(),
      ...fields,
    };
    this.write(`${JSON.stringify(record)}\n`);
  }
}
