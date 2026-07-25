# 独自拡張設計

独自拡張はHermes標準機能の前後に置く薄いPluginまたはLoopback Sidecarとする。
Agent Loopを持たず、Profile追加のたびにHandlerコードを変更しない。

## 拡張一覧

| ID | Module | 形式 | 責務 |
|---|---|---|---|
| EXT-01 | `invoke_profile` | Hermes Plugin | 論理Profile IDをMultiplex Prefix APIへ安全に解決 |
| EXT-02 | Profile Config Registry | Sidecar/SQLite | Config Version、状態、Snapshot、Hashの正本 |
| EXT-03 | Config Validator/Renderer | Sidecar | Schema・相互参照検証とHermes Route生成 |
| EXT-04 | Fail-closed Route Guard | Gateway Hook/Plugin | Dangling/Disabled/Unhealthy Routeを通常Fallbackさせない |
| EXT-05 | `create_profile_channel` | Typed Tool | Discord Channel作成とBinding Candidate生成 |
| EXT-06 | `manage_profile` | Typed Tool | Profile lifecycleのPreview/Apply要求 |
| EXT-07 | `manage_profile_cron` | Typed Tool | Hermes標準Cronへ固定Target/Deliveryを登録 |
| EXT-08 | `manage_profile_skills` | Typed Tool | Hermes標準Skill操作のProfile Scope Wrapper |
| EXT-09 | `request_tool_install` | Typed Tool | Plugin/MCP/Toolset導入の審査要求 |
| EXT-10 | Discord Delivery Relay | Sidecar | Server-owned宛先への結果配信 |
| EXT-11 | Attachment Relay | Sidecar | 非画像Fileの検査、保存、Read-only Reference化 |
| EXT-12 | Shared Reference Service | Sidecar/SQLite | 型付き業務Referenceの登録・解決 |
| EXT-13 | Discussion Activation Policy | Library | MoA昇格条件、分類、予算を判定 |
| EXT-14 | Evidence Bundle Contract | Schema/Library | Sanitized EvidenceをCanonical化しHash固定 |
| EXT-15 | MoA-only Profile Policy | Validator/Renderer | `discussion_moa`のTool/Credential/Routeを閉じる |
| EXT-16 | Control Plane Audit | Append-only Store | 管理操作とInvocation Metadataを記録 |

## EXT-01 `invoke_profile`

### Tool input

```yaml
profile_id: calendar
task: "明日の予定を確認する"
mode: sync            # sync | async
session_mode: child   # childのみ
reference_ids: []
```

Caller、Base URL、API Key、Source Channel/Thread、Depth、Concurrency、Config
SnapshotはTool Contextから取得する。

### Algorithm

1. `profile_id`を `^[a-z][a-z0-9_]{0,47}$` で検証する。
2. Run開始時のRegistry Snapshotを固定する。
3. Profile存在、Enabled/ACTIVE、Health、Caller、Target、Depth、Concurrencyを検査する。
4. `http://127.0.0.1:8642/p/{api_profile}/v1/runs`を内部で構築する。
5. Child Sessionを作り、Hermes標準SSEを中継する。
6. Approval、Clarification、CancelをTarget Runへ伝播する。
7. 最終結果を`profile-result@1`へ正規化する。

### Errors

`PROFILE_NOT_FOUND | PROFILE_DISABLED | FORBIDDEN | ROUTE_DENIED |
DEPTH_EXCEEDED | CONCURRENCY_LIMIT | TIMEOUT | RUN_FAILED | CANCELLED |
INVALID_RESPONSE | PROFILE_ROUTE_UNAVAILABLE`

一般的なHTTP接続失敗を別Profileへの暗黙Fallbackへ変換しない。

## EXT-02〜04 Config・Route

### Profile state machine

```mermaid
stateDiagram-v2
    [*] --> CREATING
    CREATING --> CONFIGURING
    CONFIGURING --> VALIDATING
    VALIDATING --> ACTIVE: all checks pass
    VALIDATING --> QUARANTINED: check failed
    ACTIVE --> DISABLED: disable
    DISABLED --> VALIDATING: re-enable candidate
    ACTIVE --> ARCHIVED: archive
    DISABLED --> DELETING: confirmed delete
    ARCHIVED --> DELETING: confirmed delete
    DELETING --> [*]
```

RendererはACTIVEかつHealth Preflight成功のProfileだけをRouteへ含める。Generated
RouteにRegistry Versionと`sha256`を付け、RuntimeでHash不一致を検出したら
`PROFILE_ROUTE_UNAVAILABLE`を返す。

ApplyはConfig Set全体をCanonical JSON化してHashし、一時Fileへ書き、`fsync`後の
Atomic Renameで切り替える。Apply中のRunは開始時Snapshotを使い続ける。

## EXT-05〜09 管理Typed Tools

GeneralへFileやShellを公開せず、次のCommand形だけを提供する。

```text
preview_profile_config(candidate)
apply_profile_config(plan_id, expected_hash, approval_id?)
rollback_profile_change(version, approval_id)
create_profile_channel(profile_id, binding_candidate)
manage_profile(action, profile_id, patch?)
manage_profile_cron(action, job_definition)
manage_profile_skills(action, profile_id, certified_skill_ref)
request_tool_install(kind, source, scopes, egress, secrets)
```

Profile作成はCredentialなしTemplateを使用し、既存`.env`をCloneしない。
Channel、Profile、Credential削除、General自身のCapability追加はApproval必須。
外部Git、`npx`、`pip`、Remote MCP、新Secret、新Egressは審査要求だけを作る。

Restricted Admin Executorは列挙済みCommand Templateと検証済み引数だけを実行する。
Shell Operator、Pipe、Redirect、Substitution、任意Pathを受け取らない。

## EXT-07 Cron

Hermes標準Cron Engineへ次を登録する。

```yaml
name: morning-mail-brief
schedule: "every day at 8am"
target_profile: mail
task: "重要メールを確認して要約する"
delivery_channel_id: "<server-owned-channel>"
classification_ceiling: CONFIDENTIAL
```

Job実行時は`invoke_profile`を使用する。TargetとDeliveryはJob作成時に固定し、
モデル出力で変更しない。Disabled Profileは失敗通知とし、別Profileへ送らない。

## EXT-10 Delivery Relay

入力は`job_id`、本文、Classification、Artifact IDだけとする。宛先を入力に含めず、
Job Registryから解決する。Channel Policy、User Visibility、Discord Rate Limitを
検査し、実際の送信はGateway標準機能へ委譲する。

## EXT-11 Attachment Relay

1. GatewayからAttachment MetadataとStreamを受け取る。
2. Size、MIME、Magic Bytes、Hashを検査する。
3. Malware Scannerへ渡し、失敗時はQuarantineする。
4. User/Profile/Classification付きArtifact IDで保存する。
5. ProfileへRead-only Artifact Referenceを返す。

モデル指定FilenameをPathへ使用しない。ZIPは展開数、展開後Size、深度を制限する。
初期ReleaseのText、URL、Discord Context、Inline ImageはHermes標準経路を優先する。

## EXT-12 Shared Reference

任意SQLを公開せず、Resource TypeごとのTyped Mutationを用意する。解決順は
Current Turn、Thread、Channel、User-wideの順で、既定30分、候補24時間、最大5件。
一意でなければUserへ候補を提示する。`UNKNOWN`をACTIVEとして自動選択しない。

更新・送信・削除前は担当Profileが外部正本を再取得する。Mail本文、Calendar説明、
Attachment本文を既定保存しない。

## EXT-13〜15 Discussion

MoA Activationは次のいずれかを必要とする。

- 高Impactかつ複数の合理的解釈
- 強いCounterargument/Blind Spot探索
- Evidence間の重大な不一致
- 低可逆性の意思決定
- Userによる明示的な複数モデル要求

Evidence不足は`REPLAN_REQUIRED`。BundleはRFC 8785相当のCanonical JSONへ正規化し、
UTF-8 bytesのSHA-256を`evidence_bundle_hash`とする。不要なIdentity、Channel
Metadata、Credential、外部Resource IDを含めない。

`discussion_moa`は`allowed_callers=[discussion]`、`allowed_targets=[]`、
`tool_policy=moa_only`、`moa_recursion=disabled`、Discord BindingなしをValidatorが
強制する。

## EXT-16 Audit

Audit Eventは[Audit Schema](../schemas/audit-event.schema.json)に従う。
管理操作、Invocation Metadata、Reference状態変更、MoA Activation/Policy拒否を
記録する。Prompt、通常会話全文、Mail本文、Secret、内部思考を記録しない。
