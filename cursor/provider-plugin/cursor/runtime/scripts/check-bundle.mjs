import { readFile } from "node:fs/promises";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

import { build } from "esbuild";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const outfile = resolve(root, "dist", "cursor-direct-bridge.mjs");
const result = await build({
  entryPoints: [resolve(root, "src", "server.mjs")],
  outfile,
  bundle: true,
  platform: "node",
  format: "esm",
  target: "node20",
  sourcemap: false,
  legalComments: "eof",
  charset: "utf8",
  write: false,
});
const checkedIn = await readFile(outfile);
const rebuilt = Buffer.from(result.outputFiles[0].contents);
if (!checkedIn.equals(rebuilt)) {
  throw new Error("checked-in Cursor direct bundle is stale; run npm run build");
}
