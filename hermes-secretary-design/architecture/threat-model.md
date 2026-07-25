# 脅威モデル

## 保護対象

- Discord Bot Token、API Server Key、Provider Key、OAuth Refresh Token
- Profile別Session、Memory、Credential Scope
- Calendar、Mail、Vault、Artifactの外部Resource
- Control Plane Config、Generated Routes、Snapshot、Audit
- Evidence BundleとData Classification

## Trust Boundary

```mermaid
flowchart TB
    EXT["Untrusted<br/>Discord input / Mail / Web / Files"] --> GW["Gateway validation"]
    GW --> LLM["Profile Agent"]
    LLM --> REG["Tool Registry / Route Guard"]
    REG --> SIDE["Typed Sidecar / MCP"]
    SIDE --> SVC["External Service"]
    CP["Trusted Control Plane"] --> REG
```

モデル入力、Web、Mail本文、添付ファイルはすべて非信頼データである。Prompt内の
禁止文は補助制御にすぎず、実際の権限はTool Registry、Typed Wrapper、
Route Guard、Network、Secret Scopeで強制する。

## 主要脅威と防御

| 脅威 | 防御 |
|---|---|
| Prompt InjectionでTool追加 | Profile別exact allowlist。未知Tool Callを拒否 |
| Caller偽装 | CallerをTool Contextから取得し、引数を持たせない |
| SSRF | Base URL固定、Profile ID正規表現、URL/Slash/`..`拒否 |
| Dangling RouteのGeneral fallback | Apply前検証、Hash Drift検知、fail-closed通知 |
| Secret漏えい | ConfigはSecret Referenceのみ、Log redaction、Profile別Scope |
| Credential横断 | Generalに専門Credentialを載せず、Sidecarへ隔離 |
| Multiplex Process内の権限拡大 | Untrusted Plugin禁止、Raw Shell/File禁止 |
| Mail/Web内の命令実行 | 外部本文をEvidence/Dataとして引用し、命令階層へ昇格しない |
| Cursor CLIによる業務操作 | Ask/Chat-only、Force/MCP無効、HermesだけがTool実行 |
| 偽Tool Marker | Turn Nonce、厳格Envelope、Allowlist、JSON Schema検証 |
| Replay/二重実行 | Idempotency-Key、Fingerprint、不一致409、Hermes側承認 |
| MoA経由の情報流出 | Bundle固定、Alias分類検査、RESTRICTED拒否、内部Profile |
| Artifact Path Traversal | Artifact IDから解決し、モデル指定Pathを使用しない |
| Git破壊 | Librarian Wrapperでforce/reset/history rewriteを拒否 |

## データ分類

| Class | Cursor | 外部MoA | Shared Reference表示 |
|---|---|---|---|
| PUBLIC | 許可 | 許可 | 通常の最小Snapshot |
| INTERNAL | 許可 | 認定Aliasのみ | User/Context一致時 |
| CONFIDENTIAL | 認定Cursor Aliasのみ | 明示認定Aliasのみ | Need-to-knowで縮約 |
| RESTRICTED | 拒否 | 拒否 | IDと状態のみ |

自由入力に含まれる未ラベルの秘密を完全に自動判定できるとは主張しない。Typed
Resource、Attachment、Shared Reference、Evidence Bundleは必ず分類し、直接入力は
既定 `CONFIDENTIAL` として扱う。

## 監査

Control Plane操作とProfile間Invocation Metadataだけを独自Auditへ記録する。
Prompt、会話全文、Mail本文、Secret、Cookie、モデル内部思考は保存しない。
Audit Recordは追記専用とし、`request_id`、actor、target、config hash、decision、
approval、rollback IDを関連付ける。
