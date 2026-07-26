import assert from "node:assert/strict";
import test from "node:test";

import {
  ConnectEnvelopeDecoder,
  encodeConnectEnvelope,
} from "../dist/cursor-direct-bridge.mjs";


test("decodes a frame split across arbitrary chunks", () => {
  const encoded = encodeConnectEnvelope(Buffer.from("abc"));
  const decoder = new ConnectEnvelopeDecoder({ maxFrameBytes: 16 });

  assert.deepEqual(decoder.push(encoded.subarray(0, 2)), []);
  assert.deepEqual(decoder.push(encoded.subarray(2, 6)), []);
  const [frame] = decoder.push(encoded.subarray(6));

  assert.equal(frame.flags, 0);
  assert.equal(frame.endStream, false);
  assert.equal(frame.payload.toString(), "abc");
});


test("decodes multiple frames and preserves the end-stream bit", () => {
  const encoded = Buffer.concat([
    encodeConnectEnvelope(Buffer.from("one")),
    encodeConnectEnvelope(Buffer.from("two"), 0x02),
  ]);

  const frames = new ConnectEnvelopeDecoder({ maxFrameBytes: 16 }).push(encoded);

  assert.deepEqual(
    frames.map(({ payload, endStream }) => [payload.toString(), endStream]),
    [["one", false], ["two", true]],
  );
});


test("rejects an oversized declared length before receiving its payload", () => {
  const header = Buffer.alloc(5);
  header.writeUInt32BE(3, 1);

  assert.throws(
    () => new ConnectEnvelopeDecoder({ maxFrameBytes: 2 }).push(header),
    /frame too large/,
  );
});


test("rejects compressed frames", () => {
  const compressed = encodeConnectEnvelope(Buffer.from("x"), 0x01);

  assert.throws(
    () => new ConnectEnvelopeDecoder({ maxFrameBytes: 8 }).push(compressed),
    /compression is unsupported/,
  );
});
