# 全体アーキテクチャ

## 実行トポロジ

```mermaid
flowchart LR
    D["Discord / Local Client"] --> G["Hermes Multiplex Gateway<br/>127.0.0.1:8642"]
    CP["Profile Manager / Control Plane"] -->|validated routes| G
    G --> P["Profile-scoped Agent"]
    P --> IV["invoke_profile Plugin"]
    IV -->|/p/{profile_id}/v1/runs| G
    P --> SR["Shared Reference Service"]
    P --> CPV["Cursor Provider Plugin<br/>127.0.0.1:8764"]
    CPV --> AS["Cursor AgentService<br/>HTTP/2 Connect + protobuf"]
```

Cursor Provider Plugin は認定 bundle の Direct Bridge を loopback に自動起動する。Bridge は
Cursor AgentService へ直接接続し、Gateway は Cursor 専用 sidecar service に依存しない。

Default ProfileのGatewayだけがDiscord Bot TokenとInbound接続を所有する。
Secondary ProfileごとのGateway Processや固定Portは作らない。Profile選択は
Hermes標準 `gateway.multiplex_profiles` と `gateway.profile_routes` が行い、
Thread、Channel、Guildの順序もHermes標準のSpecificityへ従う。

## 正本と境界

| 情報 | 正本 | 独自サービスへ保存するもの |
|---|---|---|
| Conversation/Session | Hermes Session DB | Run IDと状態だけ |
| Long-term Memory | Profile別Hermes Memory | 共有しない |
| Profile/Route Policy | `profiles.yml` | Version、Hash、Apply結果 |
| Approval Policy | `permissions.yml` | 判断結果とRequest ID |
| Model Alias | `models.yml` | Alias、Provider、選択結果 |
| Calendar Event | Google Calendar | ID、表示用最小Snapshot |
| Gmail Draft/Thread | Gmail | ID、件名等の最小Snapshot |
| Obsidian Note | Vault/Git | Note ID、Commit |
| Artifact | Artifact Store | URI、Hash、MIME、Size |

## Profile Invocation

`invoke_profile`は論理Profile ID、Task、Mode、Session Mode、Reference IDだけを
受け取る。Caller Profile、Base URL、API Key、Prefix、Source Channel、
最大深度、同時実行数、Audit MetadataはTool ContextとRegistryから決定する。

URLは固定Base URLと検証済み `api_profile` からのみ生成する。Config Snapshotは
Run開始時に固定し、Reload途中で旧・新Snapshotを混在させない。

## Control Plane

Profile ManagerはLLMを持たない。Candidate Configに対して次を順番に実行する。

```text
validate schema
  -> validate cross references
  -> validate security policy
  -> render Hermes config/routes
  -> preview diff and approvals
  -> write temporary files
  -> preflight
  -> atomic rename
  -> reload gateway
  -> E2E verify
  -> commit snapshot or rollback
```

Route先が不存在、無効、Quarantined、Health失敗の場合はRouteを生成しない。
Runtime Driftは `PROFILE_ROUTE_UNAVAILABLE` として通知し、Generalへの通常Fallback
で隠さない。

## 明示的な非採用

- LLMを使うAgent Router
- Profile別API Server Port
- Callerが指定するURL、API Key、信頼済みRouting Metadata
- Hermes SSEを置換する独自Progress Store
- 独自MoA fan-out、Aggregator、Model Broker
- Profile分離をOS Sandboxとみなす設計

## バージョン境界

Hermes 更新と Cursor Direct Provider 更新は個別に昇格せず、OMP commit、proto blob、bundle hash を
含む Version Set として Staging 契約試験を通過させる。

- Multiplex Route precedence
- Profile Prefix API
- Progress、Approval、Cancel SSE
- Cronからの`invoke_profile`
- Provider Plugin discovery
- Cursor Direct Bridge streaming と Hermes tool-call round-trip
- Discussion MoAのTool Inventory
