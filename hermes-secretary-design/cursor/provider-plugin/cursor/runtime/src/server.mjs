export const BRIDGE_PROTOCOL_VERSION = 1;

export { CursorConnectClient } from "./connect-client.mjs";
export { CursorModelCatalog } from "./model-catalog.mjs";
export { OpenAIStreamWriter } from "./openai-sse.mjs";
export {
  fingerprintHistory,
  PendingRunLedger,
} from "./pending-ledger.mjs";
export {
  buildMcpToolDefinitions,
  encodeHermesResult,
  mapExecToHermesTool,
} from "./tool-bridge.mjs";
export {
  generateCursorAuthParams,
  isTokenExpiringSoon,
  loadCredential,
  loginCursorToFile,
  persistCredential,
  pollCursorAuth,
  refreshCursorCredential,
} from "./auth.mjs";
export { DiagnosticSink } from "./diagnostics.mjs";
export {
  ConnectEnvelopeDecoder,
  encodeConnectEnvelope,
} from "./connect-framing.mjs";

export async function main() {
  throw new Error("cursor direct bridge is not initialized");
}
