# `cursor-api-proxy`最小パッチ仕様

## Pin

初期Baselineは`cursor-api-proxy` v1.2.0 / commit
`74aa005bd89390c156a8681a96f6c9655521cbde`、`package-lock.json` Git blob
`a1481670c3a241ddde6d4bad093cae8fbc426bfa`、Cursor Agent CLI build
`2026.02.27-e7d2ef6`とする。正本は[`versions.lock.yml`](../versions.lock.yml)。

このcommitへ`hermes-secretary-proxy-minimal-v1` Patch Seriesを適用し、生成Artifactへ
Patch後Commit、SBOM、Checksumを保存する。上流追従Branchへ直接Deployしない。

## Sanitize policy

現行の本文置換を次の設定へ分離する。

```ts
type SanitizePolicy = "legacy" | "telemetry-only" | "off";
```

- `legacy`: 上流互換。既存の本文置換を維持。
- `telemetry-only`: Cursor CLIへ付与するTelemetry/Client Metadataだけを正規化し、
  Message content、Tool description、Tool resultはbyte-preserving。
- `off`: Sanitizeを行わない。

Hermesでは`CURSOR_BRIDGE_SANITIZE_POLICY=telemetry-only`を必須とする。未知値は
起動時Errorとし、`legacy`へFallbackしない。

次の入力が出力で完全一致する契約テストを追加する。

```text
Claude Code、Anthropic、anthropic.com、claude.aiについて比較する。
```

## Logging

`CURSOR_BRIDGE_LOG_CONTENT=false`を追加し、既定falseとする。falseではMessage、
Tool Arguments、Tool Result、Attachment内容をLogへ出さない。記録可能な項目は
Request ID、Model、Status、Duration、byte count、estimated usageだけ。

## Required runtime settings

```dotenv
CURSOR_BRIDGE_HOST=127.0.0.1
CURSOR_BRIDGE_PORT=8765
CURSOR_BRIDGE_CHAT_ONLY_WORKSPACE=true
CURSOR_BRIDGE_MODE=ask
CURSOR_BRIDGE_USE_ACP=true
CURSOR_BRIDGE_FORCE=false
CURSOR_BRIDGE_APPROVE_MCPS=false
CURSOR_BRIDGE_VERBOSE=false
CURSOR_BRIDGE_LOG_CONTENT=false
CURSOR_BRIDGE_SANITIZE_POLICY=telemetry-only
```

ACPが安定して利用できるVersionでは長いPromptをACP経路で渡す。stdin/ACP失敗時に
Prompt全文をCommand Line Argumentへ黙って切り替えない。

## Non-goals

- Proxy自身でToolを実行しない。
- ProxyへHermes Approvalを実装しない。
- Proxy ForkへProfile RegistryやData Classificationを移さない。
- Usage推定値を課金情報として扱わない。

Tool boundary: the supervisor forces ACP (filesystem/terminal capabilities false) and injects a deny policy into the CLI fallback workspace, because the Cursor CLI has no --no-tools option. Runtime shape changes fail closed.
