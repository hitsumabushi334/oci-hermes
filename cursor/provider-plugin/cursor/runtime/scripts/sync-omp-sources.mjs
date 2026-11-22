import { createHash } from "node:crypto";
import { mkdir, writeFile } from "node:fs/promises";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const COMMIT = "667111575ebba136dadfd6989379e7f67e0d40d9";
const EXPECTED_BLOB = "766ee0c9419776c0c2f4d3d1cca53cc198a69840";
const URL =
  `https://raw.githubusercontent.com/can1357/oh-my-pi/${COMMIT}` +
  "/packages/ai/src/providers/cursor/proto/agent.proto";
const root = resolve(dirname(fileURLToPath(import.meta.url)), "..");

const response = await fetch(URL);
if (!response.ok) {
  throw new Error(`OMP source fetch failed: HTTP ${response.status}`);
}

const bytes = Buffer.from(await response.arrayBuffer());
const header = Buffer.from(`blob ${bytes.length}\0`);
const actual = createHash("sha1").update(header).update(bytes).digest("hex");
if (actual !== EXPECTED_BLOB) {
  throw new Error(`OMP agent.proto blob mismatch: ${actual}`);
}

await mkdir(resolve(root, "proto"), { recursive: true });
await writeFile(resolve(root, "proto", "agent.proto"), bytes);
process.stdout.write(`verified OMP ${COMMIT} agent.proto ${actual}\n`);
