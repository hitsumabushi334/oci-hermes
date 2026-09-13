# 脅威モデル v3.0

## 保護対象

- Discord Bot Token、API Server Key、Provider Key、OAuth Refresh Token
- Profile別Session、Memory、Credential Scope
- Calendar、Mail、Vault、Artifactの外部Resource
- Control Plane Config、Generated Routes、Snapshot、Audit
- Evidence BundleとData Classification

保護対象は v2.x から維持する。v3.0 では Hermes 0.21.2 が session、memory、Bot Chat、delegation、Kanban、Cron、Gateway、peer の実行正本となり、oci-hermes は policy と domain の境界を強制する。

## Trust Boundary

```mermaid
flowchart TB
    EXT["Untrusted\nDiscord / Desktop text / Mail / Web / Files"] --> GW["Hermes Multiplex Gateway\nroute + profile isolation"]
    GW --> GEN["General Bot\nleast privilege"]
    GW --> SPEC["Specialist Bots\nHermes Profiles"]
    GEN -->|persistent Discord request| BR["message_specialist\nCLI bridge + policy"]
    BR -->|official CLI into Bot Chat| SPEC
    GEN -->|fresh context| DEL["delegate_task\nHermes native"]
    GEN -->|durable work| WRK["Worker Bot"]
    WRK --> K["Hermes Kanban\nstate owned by Hermes"]
    POLICY["oci-hermes Policy / Governance / Approval"] --> GW
    POLICY --> SPEC
    POLICY --> WRK
    SPEC --> TOOLS["Profile-scoped toolset / MCP / skills"]
    TOOLS --> SVC["External services"]
    GW --> DB["Hermes session/state.db\nHermes-only writes"]
    REF["Cross-Bot Resource Identity\nminimal typed refs"] --> SVC
```

Model input、Web、Mail本文、添付ファイル、Discord content、Desktop content はすべて非信頼データである。Prompt内の禁止文は補助制御にすぎず、実際の権限は Hermes の profile toolset/MCP/skills、oci-hermes の Policy、Typed Wrapper、Route Guard、Network、Secret Scope、Approval で強制する。`state.db` は Hermes が所有し、oci-hermes は直接 write しない。

## Boundary rules

- Hermes native `message_agent` は Bot Chat セッションだけに限定する。Discord 一般 session への注入を patch や暗黙 bypass で許可しない。
- `message_specialist` は official CLI による bridge であり、target validation、caller/target policy、timeout、最小結果、audit metadata 以外の runtime を持たない。
- `delegate_task` は短い fresh-context のみとし、parent tool inheritance は capability ceiling を超えない。`discussion_moa` は delegation を拒否する。
- Worker は Kanban orchestrator だが business credential を持たない。Kanban lease/restart/idempotency は Hermes が所有する。
- `hermes peer` は machine/gateway boundary だけに使用する。同一 OCI Profile 間の認可 bypass にしない。
- Shared Reference は Cross-Bot Resource Identity のみを表し、conversation、memory、mail/calendar 本文、token、internal reasoning を複製しない。

## 主要脅威と防御

| 脅威 | 防御 |
|---|---|
| Prompt InjectionでTool追加 | Profile別 exact allowlist、runtime capability inventory。未知Tool Callを拒否 |
| Caller偽装 | CallerをHermes tool contextとbridge policyから取得し、モデル引数に持たせない |
| SSRF / CLI target injection | target は policy ID から解決、固定 `HERMES_HOME` / `HERMES_BIN`、任意 URL・任意 command を拒否 |
| Dangling RouteのGeneral fallback | Apply前検証、Hash Drift検知、Hermes Gateway の fail-closed 通知 |
| Secret漏えい | ConfigはSecret Referenceのみ、Log redaction、Profile別Scope、LLM contextへ非投入 |
| Credential横断 | General/Workerに専門 credential を載せず、Profile-scoped tool/MCP/sidecarへ隔離 |
| Multiplex Process内の権限拡大 | Untrusted Plugin禁止、Raw Shell/File禁止、OS sandbox ではないことを明示 |
| Mail/Web内の命令実行 | 外部本文を Evidence/Data として引用し、命令階層へ昇格しない |
| Cursor CLIによる業務操作 | Ask/Chat-only、Force/MCP無効、Hermesだけが tool 実行 |
| 偽Tool Marker | Turn Nonce、厳格Envelope、Allowlist、JSON Schema検証 |
| Replay/二重実行 | Idempotency-Key、Fingerprint、不一致409、Hermes側承認 |
| MoA経由の情報流出 | Bundle固定、Alias分類検査、RESTRICTED拒否、内部 Profile |
| Artifact Path Traversal | Artifact IDから解決し、モデル指定Pathを使用しない |
| Git破壊 | Librarian Wrapperでforce/reset/history rewriteを拒否 |
| Bot Chat continuity の混線 | target/caller policy、canonical `Bot Chat` title、Profile identity 検証、別 target fallback 禁止 |
| `delegate_task` による権限昇格 | inherited tool を capability ceiling で検証、credential と egress を親より拡大しない |
| Worker/Kanban の重複実行 | Hermes Kanban lease、idempotency、restart reconciliation、human approval |
| Cron 宛先改ざん | Hermes cron job 作成時に target/delivery/classification を固定し、本文から変更不可 |
| state.db 競合・破損 | oci-hermes は DB を write せず、Hermes native locking/restart semantics を使用 |
| MCP/Skill drift | source、hash、scope、egress、secret を policy と runtime inventory で照合し fail-closed |
| Peer 境界の迂回 | peer target/credential/egress を allowlist 化し、Profile RPC の代替にしない |

## データ分類

| Class | Cursor | 外部MoA | Shared Reference表示 |
|---|---|---|---|
| PUBLIC | 許可 | 許可 | 通常の最小Snapshot |
| INTERNAL | 許可 | 認定Aliasのみ | User/Context一致時 |
| CONFIDENTIAL | 認定Cursor Aliasのみ | 明示認定Aliasのみ | Need-to-knowで縮約 |
| RESTRICTED | 拒否 | 拒否 | IDと状態のみ |

自由入力に含まれる未ラベルの秘密を完全に自動判定できるとは主張しない。Typed Resource、Attachment、Shared Reference、Evidence Bundleは必ず分類し、直接入力は既定 `CONFIDENTIAL` として扱う。destructive action は specialist が外部正本を再取得してから実行する。

## 監査

Control Plane操作、Profile間 message/delegation metadata、Worker/Kanban transition、Cron policy decision、Reference状態変更、runtime capability drift だけを独自 Audit へ記録する。Prompt、会話全文、Mail本文、Secret、Cookie、モデル内部思考は保存しない。Audit Recordは追記専用とし、`request_id`、actor、target、profile、config hash、capability hash、decision、approval、rollback IDを関連付ける。

## 残存リスク

Hermes Multiplexing は論理 Profile isolation であり OS process isolation ではない。悪意ある plugin、raw shell、任意 file access、同一 OS user の過剰権限は別途禁止・隔離する。外部サービス障害、Bot Chat session 消失、Kanban DB 復旧失敗時は安全なエラーと human review を返し、別 Profile へ暗黙 fallback しない。
