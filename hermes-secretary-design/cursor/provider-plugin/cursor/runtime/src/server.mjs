export const BRIDGE_PROTOCOL_VERSION = 1;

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
