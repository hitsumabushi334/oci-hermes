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
  encodeConnectEnvelope,
  main
};
