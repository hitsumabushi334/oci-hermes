# 独自拡張設計 v3.0

独自拡張は Hermes 0.22.4 の前後に置く薄い Plugin、Typed Tool、または Loopback Sidecar とする。拡張は Hermes runtime の正本を置き換えず、Policy / Governance / Approval / Domain boundary を強制する。Agent loop、session、memory、Bot Chat、delegation、Kanban、Cron の実装を持たない。

## 拡張一覧

| ID | Module | 形式 | 責務 |
|---|---|---|---|
| EXT-01 | `message_specialist` Specialist Message Bridge | Hermes Plugin / CLI bridge | Discord など非 Bot-Chat 入口から target の canonical Bot Chat へ公式 CLI で届け、caller/target policy と最小結果を適用 |
| EXT-02 | Policy Registry Guard | Policy Enforcement over Hermes CLI | Profile、role、classification、caller/target policy を検証し、二つ目の正本を作らない |
| EXT-03 | Config Validator/Renderer | Policy Enforcement over Hermes CLI | policy を Hermes Profile、toolset、MCP、skill、route config へ安全にレンダリング |
| EXT-04 | Fail-closed Route Guard | Policy Enforcement over Hermes CLI / Gateway hook | missing、disabled、unhealthy、hash drift の route を fallback させない |
| EXT-05 | `create_profile_channel` | Typed Tool | Discord channel binding candidate を作り、approval 後に Hermes route へ反映 |
| EXT-06 | `manage_profile` | Typed Tool | Profile/Bot lifecycle の preview、apply、disable、rollback を policy 付きで要求 |
| EXT-07 | `manage_profile_cron` | Typed Tool | Hermes cron の target、delivery、classification を固定登録する薄い wrapper |
| EXT-08 | `manage_profile_skills` | Typed Tool | Hermes native skill 操作を certified source、scope、approval 付きで要求 |
| EXT-09 | `request_tool_install` | Typed Tool | Plugin、MCP、toolset の source、egress、secret、scope を審査要求として記録 |
| EXT-10 | Discord Delivery Relay | Optional compatibility sidecar | Hermes cron の標準 delivery を優先し、旧 relay は互換用途に限定 |
| EXT-11 | Attachment Relay | Sidecar | 非画像 file の size、MIME、magic bytes、hash、malware を検査し read-only artifact reference 化 |
| EXT-12 | Cross-Bot Resource Identity | Sidecar / SQLite | Bot をまたぐ Calendar/Mail 等の typed resource identity、provenance、state を最小保存 |
| EXT-13 | Discussion Activation Policy | Library | MoA 昇格条件、classification、budget、approval を判定 |
| EXT-14 | Evidence Bundle Contract | Schema / Library | sanitized evidence を canonical 化し hash と classification を固定 |
| EXT-15 | MoA-only Profile Policy | Validator / Renderer | `discussion_moa` の caller、tool、credential、route、recursion を閉じる |
| EXT-16 | Control Plane Audit | Append-only Store | policy、routing、delegation、Cron、Worker、reference、capability drift の metadata を記録 |

## EXT-01 Specialist Message Bridge

### Contract

```yaml
name: message_specialist
target: calendar
message: "明日の予定を確認する"
```

LLM が指定できるのは logical target と message だけである。caller は Hermes tool context / environment から取得し、target は policy の `allowed_targets` と profile existence で検証する。URL、API key、shell fragment、state DB path、任意 session ID は入力に含めない。

### Delivery

bridge は次の official CLI を一度だけ実行し、canonical Bot Chat を再利用する。

```text
hermes -p TARGET chat --in ~ -c "Bot Chat" --create-if-missing -Q --query-file FILE
```

`HERMES_HOME`、`HERMES_BIN`（既定 `hermes`）、timeout は固定 environment から取得する。bridge は agent loop を作らず、state.db を書かず、独自の conversation mirror を保存しない。結果は success/error、target、request ID、timeout、redacted audit metadata に限定する。Desktop の Bot Chat では Hermes native message path を優先し、bridge は Discord/non-Bot-Chat 入口用とする。

## EXT-02〜04 Policy Enforcement over Hermes CLI

EXT-02〜04 は Hermes の Profile、route、toolset、MCP、skill、Cron、Kanban の正本ではない。Hermes CLI と config を policy 付きで検証・適用する薄い control-plane 層である。

Apply の順序は `schema → cross-reference → capability/secret/egress → preview → approval → temporary write → preflight → atomic rename → Hermes reload → E2E` とする。policy hash と Hermes config hash の drift は `PROFILE_ROUTE_UNAVAILABLE` 等の fail-closed error とし、General へ暗黙 fallback しない。

## EXT-05〜09 Governance typed tools

General へ raw file、raw shell、任意 network、credential installation を公開しない。許可する command shape は列挙済み action と検証済み引数だけである。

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

Profile/channel/credential deletion、General capability expansion、新 MCP、new egress、新 secret は approval 必須。外部 Git、remote package、任意 command は審査要求だけを生成し、即時実行しない。

## EXT-07 Cron

Hermes cron engine が scheduler と delivery の正本である。wrapper は job の target、delivery、classification ceiling、approval を固定し、model output から変更できないよう検証する。

```yaml
name: morning-mail-brief
schedule: "every day at 8am"
target_profile: briefing
task: "重要メールを確認して要約する"
delivery_channel_id: "<server-owned-channel>"
classification_ceiling: CONFIDENTIAL
```

Disabled/unhealthy target は明示的失敗通知とし、別 Profile への fallback はしない。連続性が必要な手動対話は Bot Chat へ戻し、Cron に continuity DB を追加しない。

## EXT-10 Delivery

Hermes cron の fixed delivery を required path とする。EXT-10 は既存 Discord delivery relay との compatibility が必要な場合だけ有効化し、job context から server-owned destination を解決する。モデル本文に宛先を持たせず、Channel Policy、User Visibility、Discord rate limit、classification を検査する。Hermes 標準 delivery が利用できる環境では relay を起動しない。

## EXT-11 Attachment

1. Hermes Gateway の attachment metadata/stream を受け取る。
2. size、MIME、magic bytes、hash を検査する。
3. malware scanner failure は quarantine とする。
4. user/profile/classification 付き artifact ID を保存する。
5. Profile には read-only artifact reference だけを返す。

モデル指定 filename を path として使用しない。ZIP は展開数、展開後 size、深度を制限し、本文を Shared Reference にコピーしない。

## EXT-12 Cross-Bot Resource Identity

Shared Reference は cross-bot identity registry であり、Profile の会話や memory の共有基盤ではない。許可する typed mutation は resource type ごとに列挙し、解決順は Current Turn → Thread → Channel → User-wide、既定 TTL 30 分、候補 24 時間、最大 5 件とする。一意でない場合は候補を示し、`UNKNOWN` を自動確定しない。

保存するのは resource ID、type、owner bot、provenance、classification、state、minimal display snapshot とする。Mail 本文、Calendar 説明、OAuth token、Cookie、internal reasoning、Profile session 全文は保存しない。更新・送信・削除前に担当 Bot が外部正本を再取得する。

## EXT-13〜15 Discussion / MoA

MoA activation は高 impact、複数解釈、counterargument 探索、重大 evidence 不一致、低可逆性、または user の明示要求を必要とする。Evidence 不足は `REPLAN_REQUIRED` とする。Bundle は canonical JSON と SHA-256 hash を持ち、不要な identity、credential、channel metadata、外部 resource ID を含めない。

`discussion_moa` は `discussion` だけを caller とし、target、Discord binding、external tool、business credential、shared-reference write、recursive MoA、delegation を持たない。Reference model fan-out と aggregator は Hermes native MoA が行い、oci-hermes は activation、classification、policy、audit のみを担う。

## EXT-16 Audit

Audit event は管理操作、message/delegation metadata、Cron policy、Worker/Kanban transition、Reference state、MoA decision、capability drift を記録する。prompt、通常会話全文、Mail 本文、secret、cookie、internal reasoning は記録しない。record は append-only とし、`request_id`、actor、caller、target、profile、config/capability hash、decision、approval、rollback ID を関連付ける。
