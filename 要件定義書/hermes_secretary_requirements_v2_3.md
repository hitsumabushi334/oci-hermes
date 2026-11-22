# Hermes常駐秘書 要件定義書 v2.3

## Hermes標準Multiplexing・設定駆動Profile Invocation・Discussion/MoA Profile分離構成

| 項目 | 内容 |
|---|---|
| 文書状態 | Hermes 0.19.0標準機能レビュー反映済み・Discussion/MoA Profile分離反映済み |
| 基準日 | 2026-07-25 |
| 検証基準 | Hermes Agent 0.19.0 / release 2026.7.20 / commit `3ef6bbd201263d354fd83ec55b3c306ded2eb72a` |
| 配置先 | Oracle Cloud Infrastructure上の単一ユーザー向け常駐環境 |
| 対象 | Hermes Agent、Discord、専門Profile、設定駆動Control Plane、Shared Reference Service |
| 最重要原則 | Hermes標準のAgent Loop、Session、Memory、Gateway、Profile Routing、Progress、Cron、Toolset、Skillを再実装しない |

---

# 0. v2.2からの主要変更

v2.3では、Discussionの通常処理とHermes標準Mixture of Agents（MoA）実行をProfile単位で分離する。

1. 通常の議論、Evidence収集、MoA昇格判定、最終回答作成は`discussion` Profileが担当する。
2. Hermes標準MoAの実行は、内部専用の`discussion_moa` Profileが担当する。
3. `discussion`は条件成立時に、設定駆動の`invoke_profile(profile_id="discussion_moa")`で固定Evidence Bundleを渡す。
4. `discussion_moa`はDiscord Channelへ直接Bindingせず、`allowed_callers: [discussion]`とする。
5. `discussion_moa`にはHermes標準MoA機能だけを公開し、Web、Browser、File、Shell、Calendar、Gmail、Discord Admin、Profile管理、Shared Reference書込み、`invoke_profile`等を与えない。
6. `discussion_moa`は業務Service Credentialを持たず、認定済みModel Providerの実行に必要なSecretだけをProfile Scopeで保持する。
7. Reference ModelへのFan-out、独立実行、Aggregator統合はHermes標準MoAを使用し、独自Model Broker、独自Fan-out、独自Aggregatorを実装しない。
8. Toolを持つ`discussion` Profile内でTurn単位にTool Schemaを差し替えたり、MoA中だけToolを動的無効化したりする設計を削除する。
9. MoA結果は`discussion_moa`から`discussion`へ返し、User向け最終回答とShared Reference登録は`discussion`が行う。
10. Config、Architecture、権限、Security、Audit、受入条件、実装Phaseへ`discussion_moa` Profile分離を反映する。

v2.2で確定したHermes標準Multiplexing、設定駆動`invoke_profile`、Shared Reference Registry、Generalの制限付きControl Plane権限は維持する。

---

# 1. 背景

本システムの目的は、Discordを入口とする常駐秘書を構築し、チャンネルごとに役割と利用可能Toolを分離した専門エージェントを提供することである。

従来案では、Channel Router、Session Resolver、AgentRuntimeManager、Response Coordinator、Progress Event Store、独自Scheduler等をHermesの外側に再構築する方向へ設計が拡大していた。

Hermes 0.19.0の確認により、単一Gatewayで複数Profileを扱い、DiscordのGuild、Channel、ThreadをProfileへ割り当てる標準機能が利用可能であることが分かった。

したがって、本システムは独自Agent Platformを作らず、次の機能だけを追加する。

1. 単一Discord Botから複数の専門Profileを利用する。
2. Discord Channel・ThreadをHermes標準設定でProfileへ割り当てる。
3. General Profileから登録済み専門ProfileをAPI経由で呼び出す。
4. 専門Profileの追加・割当変更を設定ファイルだけで行えるようにする。
5. General ProfileからProfile、Channel、Cron、Skill、Tool等を制限付きで管理する。
6. Profileをまたいで「さっき登録した予定」等を解決するShared Reference Registryを持つ。
7. Discussion Profileは必要な場合だけ内部専用`discussion_moa` Profileを呼び、Hermes標準MoAへ一Turn昇格する。
8. OCI上で常駐運用するが、General ProfileへHost rootを与えない。

---

# 2. システム目的

## 2.1 主要目的

本システムは、単一のDiscord Botと単一のHermes Multiplex Gatewayを通じて、複数のHermes Profileを利用できるようにする。

各Profileは次をProfile単位で分離する。

- `config.yaml`
- `.env`
- `SOUL.md`
- Model・Provider設定
- Toolset・Disabled Tool
- Plugin
- MCP
- Skill
- Memory
- Session名前空間
- Cron・State
- Credential Scope

General Profileは通常会話の窓口であると同時に、設定駆動の`invoke_profile`を通じて専門Profileを呼び出し、制限付きControl Plane Toolを通じてProfile構成を管理する。

## 2.2 利用イメージ

```text
#general
  → General Profile
  → 通常会話
  → 専門Profileの呼出し
  → Profile・Channel・Cron・Skill・Toolの管理

#calendar
  → Calendar Profile
  → Calendar Toolのみ

#mail
  → Mail Profile
  → Gmail Toolのみ

#research
  → Researcher Profile
  → Web・Browser Toolのみ

#discussion
  → Discussion Profile
  → 意思決定支援・Evidence収集・MoA昇格判定
  → 条件成立時のみ内部`discussion_moa` Profileを呼出し

#library
  → Librarian Profile
  → Obsidian Vault関連Toolのみ
```

## 2.3 Profile追加後の利用イメージ

新しいFinance Profileを追加する場合、Handlerコードを変更しない。

```text
1. Finance Profileを作成
2. Finance ProfileのSOUL・Toolset・Credentialを設定
3. profiles.ymlへFinance定義とChannel Bindingを追加
4. Schema・権限・Healthを検証
5. Hermes gateway.profile_routesへ反映
6. Multiplex Gatewayを安全にReloadまたはRestart
7. invoke_profile(profile_id="finance")が利用可能になる
```

---

# 3. 非目的

以下は本システムでは新規実装しない。

- 独自LLM Agent Loop
- 独自Tool Calling Loop
- 独自Conversation History
- 独自Session DB
- 独自Memory Engine
- 独自Context Compression
- 独自Streaming Protocol
- 独自Tool Progress基盤
- 独自Discord Message Editor
- 独自Cron Scheduler
- 独自Sub-agent Engine
- Hermes Coreの恒常的Fork
- LLMによるDiscord Channel Routing
- Discord Channel Routing用の独自Agent Router
- Gateway RequestをProfile APIへ再配送する独自SSE Proxy
- Profile追加ごとのHandlerコード改変
- General Profileへの無制限Host root
- General ProfileによるOCI IAM Policy変更
- Profile間のConversation History・長期Memoryの全面共有
- Google Calendar、Gmail、Obsidian等の外部データ全量を複製する共有DB
- 全Profileへ適用する汎用的な独自Model Broker
- 独自Reference Model Fan-out Engine
- 独自Aggregator Runtime
- Discussion Turn中のTool Schema動的差替え
- MoA中だけToolを動的無効化・復元する独自機構
- Multiplex Gatewayと同じProfile Homeを使用するSecondary Gatewayの強制同時起動

Hermes標準機能で不足する箇所だけを、Plugin、設定管理Service、型付きShared Reference Serviceとして追加する。

---

# 4. 採用する基本方針

## 4.1 Profileを専門エージェントの分離単位とする

Calendar、Mail、Researcher等を同一Profile内の疑似Agentとして作らず、Hermes Profileとして分離する。

```text
general
calendar
mail
researcher
discussion
discussion_moa
analysis
librarian
briefing
ops
```

ProfileごとのTool制限はHermes標準Toolset設定を使用する。

## 4.2 Discord BotとGatewayは一つにする

Discordへ接続するGateway ProcessとBot Tokenは一つだけとする。

```text
Discord
  → Hermes Multiplex Gateway
  → gateway.profile_routes
  → 対象Profile Scope
  → Hermes標準Agent Loop
```

専門ProfileごとにDiscord Bot Tokenを発行しない。

## 4.3 Channel RoutingはHermes標準機能を使う

Default Profileの設定で次を有効化する。

```yaml
gateway:
  multiplex_profiles: true
  profile_routes:
    - name: calendar-channel
      platform: discord
      guild_id: "<guild-id>"
      chat_id: "<calendar-channel-id>"
      profile: calendar

    - name: mail-channel
      platform: discord
      guild_id: "<guild-id>"
      chat_id: "<mail-channel-id>"
      profile: mail
```

Routingの優先順位はHermes標準に従う。

```text
thread_id > chat_id > guild_id > default profile
```

Channel Routeは、そのChannel配下のThread・Forum Postにも適用できる。

## 4.4 Generalから専門Profileを呼ぶ方式

Generalには汎用Plugin Toolである`invoke_profile`を与える。

`invoke_profile`はHermes API ServerのProfile Prefixを使用し、対象ProfileのHermes標準Agent Loopを実行する。

```text
General Profile
  → invoke_profile(profile_id="calendar")
  → Profile Registryを解決
  → http://127.0.0.1:8642/p/calendar/<api-path>
  → Calendar Profile Scope
  → Calendar固有Toolsetで実行
  → 結果をGeneralへ返す
```

これは「API境界を通じて専門Profileを呼ぶ方式」であり、Generalへ専門Toolを一時付与する方式ではない。

## 4.5 Profile別API Server Portは基本構成で使用しない

Multiplex GatewayはHTTP Inbound Platformを共有Listenerで提供する。

Secondary Profileで`api_server`等のPort Binding Platformを別Port起動するとMultiplexingと競合するため、基本構成では次を採用する。

```text
共有API Listener: 127.0.0.1:8642
General Endpoint:  /v1/...
Calendar Endpoint: /p/calendar/v1/...
Mail Endpoint:     /p/mail/v1/...
Research Endpoint: /p/researcher/v1/...
```

Profile別に独立Port・独立Processを必要とする構成は、標準Multiplexingとは別のDeployment Modeとして将来検討する。初期ReleaseでMultiplex GatewayとSecondary Gatewayを`--force`により同時起動しない。

## 4.6 `invoke_profile`は最小同期Invokerとする

現行Handlerは特定Profile名、Port、URL、Credentialをコードへ埋め込まず、環境設定から
Base URL、Credential、対象Allowlist、Timeoutを取得する。LLMが指定できるのは
論理`profile_id`と`task`だけとする。

Handlerは次だけを行う。

1. `profile_id`の形式と`HERMES_ALLOWED_TARGET_PROFILES`への所属を検証する。
2. 固定Base URLとProfile PrefixからRun URLを安全に構築する。
3. Hermes APIへRunを作成する。
4. Terminal Statusまで同期ポーリングする。
5. 完了または失敗を簡略Resultとして返す。

現行Handlerは`profiles.yml`のEnabled/ACTIVE、`allowed_callers`、Profile別Timeout・
ConcurrencyをRunごとに解決しない。非同期実行、Child Session作成、Progress・Approval・
Cancel中継、最大深度・全体Concurrency、Config Snapshot固定も現行契約に含めない。
Profile追加時はHandlerコードではなく`HERMES_ALLOWED_TARGET_PROFILES`等のDeployment設定を
更新する。

## 4.7 Control Plane設定を単一正本とする

`profiles.yml`をProfile定義とChannel BindingのControl Plane正本とする。

Hermes Default Profileの`gateway.profile_routes`は、Profile Managerが`profiles.yml`から生成または同期する。

手作業で次の二つを別々に管理しない。

```text
profiles.yml
Hermes gateway.profile_routes
```

変更はValidation、Preview、Atomic Apply、Rollbackを通す。

## 4.8 Shared Reference Registryは業務参照だけを共有する

Profile分離によって失われる「直前に扱った外部Resourceへの参照」だけを共有する。

共有対象：

- Calendar Event
- Gmail Draft・Mail Thread
- Research・Analysis Artifact
- Obsidian Note
- Discussion Working Artifact・Decision Record
- 将来のContact Alias

共有しない対象：

- ProfileのConversation History全文
- Profileの長期Memory全文
- Mail本文やCalendar全予定の複製
- OAuth Token、API Key、Cookie
- Modelの内部思考

## 4.9 DiscussionとMoA実行をProfile分離する

通常の`discussion` Profileと、Hermes標準MoA専用の`discussion_moa` Profileを分離する。

```text
Discord #discussion
  → discussion Profile
      ├─ 通常の壁打ち・比較・意思決定支援
      ├─ Researcher・AnalysisからEvidence取得
      ├─ Activation・Classification判定
      ├─ Evidence Bundle固定
      └─ 条件成立時
          → invoke_profile("discussion_moa")
              → discussion_moa Profile
              → Hermes標準MoA
              → 構造化Result
          → discussion ProfileがUser向け最終回答を作成
          → Shared ReferenceへArtifact登録
```

`discussion_moa`はDiscordへ直接公開せず、`discussion`だけが呼び出せる内部専用Profileとする。

## 4.10 `discussion_moa`はHermes標準MoAだけを使用する

`discussion_moa`内の複数Model実行はHermes標準Mixture of Agentsを使用する。

Hermes標準へ委ねる範囲：

- 2〜4個のReference ModelへのFan-out
- 各Reference Modelの独立実行
- Aggregatorによる統合
- Provider呼出し
- Standard Agent Loop、Session、Streaming

独自に追加する範囲：

- `discussion`側のActivation Policy
- Evidence Bundle Contract
- Data ClassificationとModel Alias Allowlist
- `discussion`から`discussion_moa`へのCaller制限
- `discussion_moa`のMoA-only Tool Policy
- Timeout、Concurrency、Recursion制限
- Audit
- `discussion`によるShared Reference登録

独自Model Broker、独自Fan-out、独自Aggregatorは作らない。

## 4.11 Profile分離をOS Sandboxとみなさない

## 4.10 Profile分離をOS Sandboxとみなさない

Hermes MultiplexingはProfileごとのConfig、Secret Scope、Skills、Memory、Session等を論理分離する。

ただし、一つのGateway Processで複数Profileを扱うため、次の意味でOS Process Isolationではない。

- 悪意あるPluginに対するProcess境界ではない。
- OS Userが読めるPathは、Hermes Tool制限だけでは完全なSandboxにならない。
- Raw Shellや任意File Toolを持つProfileは他Profile Homeへ到達できないようWrapper・Path Allowlistが必要である。
- 高機密Credentialは、必要に応じて外部MCP Serviceや専用Sidecarへ隔離する。

---

# 5. Hermes標準機能と独自機能の境界

## 5.1 Hermes標準をそのまま使用する機能

| 領域 | 使用するHermes標準機能 |
|---|---|
| Agent実行 | `AIAgent`と標準Agent Loop |
| Tool実行 | Tool Registry、Toolset |
| 専門Agent分離 | Profile |
| Profile作成 | `hermes profile create` |
| Profile設定 | Profile別`config.yaml`、`.env`、`SOUL.md` |
| 単一Gateway複数Profile | `gateway.multiplex_profiles` |
| Guild・Channel・Thread Routing | `gateway.profile_routes` |
| Profile API | OpenAI互換API Server、Profile Prefix `/p/<profile>/` |
| Session | Profile名前空間付きSession |
| Memory | Profile別Memory |
| Credential Scope | Profile別`.env`解決 |
| Tool制限 | Toolset、Custom Toolset、個別Tool無効化 |
| Sub-agent | `delegate_task` |
| Streaming | OpenAI SSE |
| Tool進捗 | `hermes.tool.progress`、Gateway Callback |
| Discord進捗表示 | `display.tool_progress` |
| Skill管理 | `skill_manage`、Skill Directory |
| Custom Tool | Hermes Plugin |
| 外部Tool | MCP Server |
| Cron | `cronjob`、Hermes Cron Scheduler |
| Discord Channel操作 | `discord_admin` |
| 長期Task | Kanban |
| Model設定 | Profile別Provider・Model設定 |
| 混合モデル | `discussion_moa` Profile内のHermes標準MoA |
| API Run管理 | Runs、Sessions、Jobs、Health、Capabilities API |

## 5.2 薄い独自拡張が必要な機能

| 機能 | 理由 |
|---|---|
| `invoke_profile` | Generalから名前付き専門ProfileをAPI経由で呼び出すため |
| Profile Config Registry | Profile追加時にHandlerコードを変更しないため |
| Config Validator・Renderer | `profiles.yml`からHermes Profile Routeを安全に生成するため |
| Fail-closed Route Guard | 標準の破損Route Default Fallbackを業務Channelで許容しないため |
| `create_profile_channel` | Profile作成、Channel作成、Route追加を一括化するため |
| `manage_profile` | Profile設定、Enable・Disable、Health確認を制限付きで行うため |
| `manage_profile_cron` | GeneralからTarget Profileを指定してCronを作るため |
| `manage_profile_skills` | Generalから他ProfileのSkillを管理するため |
| `request_tool_install` | Plugin・MCP導入をPolicy付きで行うため |
| Discord Delivery Relay | 非同期ResultやCron Resultの配信先を固定するため |
| Attachment Relay | 非画像DocumentをProfile APIへ渡すため |
| Shared Reference Service | Profileをまたぐ外部Resource参照を解決するため |
| Discussion Activation Policy | `discussion`が`discussion_moa`を呼ぶ条件を制御するため |
| Evidence Bundle Contract | Tool-freeなMoA Profileへ固定Evidenceだけを渡すため |
| MoA-only Profile Policy | `discussion_moa`から業務Tool・外部取得Tool・再委譲を排除するため |
| Control Plane Audit | Profile・Route・Tool等の管理操作を記録するため |

## 5.3 v2.3までに削除する独自要素

- Channel Profile Router
- Trusted Routing Metadata Header Extension
- Channel Binding用独自Runtime Router
- GatewayとProfile API間の独自SSE Proxy
- 独自Session Header Resolver
- 独自Progress Event Store
- Profile追加ごとに分岐を追加する`invoke_profile` Handler
- Profileごとの固定Portをコードへ埋め込むRegistry
- Discussion Profile内でのTool動的無効化・復元
- 独自Reference Model Fan-out
- 独自Aggregator実行
- 全Profile共通またはDiscussion専用の独自Model Broker

## 5.4 初期構成では使用しないもの

- 全Profile共通の独自Model Broker
- 独自Approval Platform
- 独自Artifact Platform
- 独自AgentSpec Engine
- 独自Capability自動選択Engine
- 独自Scheduler
- Profile APIを迂回する直接Agent生成
- Untrusted Pluginの自動導入
- Multiplex GatewayとSecondary Gatewayの同一Profile同時起動

---

# 6. 全体アーキテクチャ

```mermaid
flowchart LR
    Discord["Discord"]
    Gateway["Hermes Multiplex Gateway\nSingle Bot / profile_routes"]
    General["General Profile"]
    Calendar["Calendar Profile"]
    Mail["Mail Profile"]
    Research["Researcher Profile"]
    Discussion["Discussion Profile\nEvidence / Activation / Final Answer"]
    DiscussionMoA["discussion_moa Profile\nInternal / MoA-only"]
    StandardMoA["Hermes Standard MoA\nReference Models + Aggregator"]
    Librarian["Librarian Profile"]
    API["Shared Hermes API Listener\n/p/<profile>/..."]
    Invoke["invoke_profile Plugin\nConfig-driven"]
    Manager["Profile Manager\nValidate / Render / Apply"]
    Config["profiles.yml\npermissions.yml\nmodels.yml"]
    SharedRef["Shared Reference Service"]

    Discord --> Gateway
    Gateway --> General
    Gateway --> Calendar
    Gateway --> Mail
    Gateway --> Research
    Gateway --> Discussion
    Gateway --> Librarian

    General --> Invoke
    Discussion --> Invoke
    Invoke --> API
    API --> Calendar
    API --> Mail
    API --> Research
    API --> Discussion
    API --> DiscussionMoA
    API --> Librarian

    DiscussionMoA --> StandardMoA
    StandardMoA --> DiscussionMoA
    DiscussionMoA --> Discussion

    General --> Manager
    Manager --> Config
    Manager --> Gateway

    General --> SharedRef
    Calendar --> SharedRef
    Mail --> SharedRef
    Research --> SharedRef
    Discussion --> SharedRef
    Librarian --> SharedRef
```

`discussion_moa`はDiscord Routeを持たず、`discussion`からの内部Invocationだけを受け付ける。MoA結果のShared Reference登録は`discussion`が行い、`discussion_moa`はShared Reference書込みToolを持たない。

## 6.1 Hermes Multiplex Gateway

Default ProfileのGatewayを唯一のInbound Processとする。

責務：

- Discord Bot Token所有
- Discord認証
- Allowed User確認
- Mention・Free-response判定
- Attachment受信
- Slash Command
- Tool Progress表示
- Streaming表示
- Discord Message送信・編集
- `discord_admin`
- `gateway.profile_routes`によるProfile選択
- Profile ScopeごとのAgent実行
- Shared API Listener提供

## 6.2 Profile Route

Profile Routeは`profiles.yml`から生成する。

Route MatchはHermes標準規則に従う。

```text
1. thread_idを含むRoute
2. chat_idを含むRoute
3. guild_idを含むRoute
4. Matchなし → General Profile
```

すべての指定FieldはAND条件で一致しなければならない。

業務ChannelにBindingがある場合、対象Profileの不存在・無効化・検証失敗をGeneralへの通常Fallbackとして扱わない。

## 6.3 Shared API Listener

Hermes API ServerはDefault ProfileのGateway Processで有効化する。

```text
API_SERVER_ENABLED=true
API_SERVER_HOST=127.0.0.1
API_SERVER_PORT=8642
API_SERVER_KEY=<secret>
```

対象ProfileはPrefixで指定する。

```text
Default Profile:    http://127.0.0.1:8642/v1/...
Calendar Profile:   http://127.0.0.1:8642/p/calendar/v1/...
Mail Profile:       http://127.0.0.1:8642/p/mail/v1/...
Researcher Profile: http://127.0.0.1:8642/p/researcher/v1/...
Discussion MoA:     http://127.0.0.1:8642/p/discussion_moa/v1/...
```

API ListenerはLoopbackだけで公開する。

## 6.4 `invoke_profile` Plugin

General Profileが使用する唯一のProfile Invocation Toolとする。

```json
{
  "profile_id": "calendar",
  "task": "明日の予定を確認して"
}
```

LLMが指定できるのは論理`profile_id`と`task`だけとする。

次はHandler・Tool Context側で決定し、LLM Inputにしない。

- Base URL
- API Key
- API Path
- Target Allowlist
- Timeout・Poll Interval
- Gatewayへ渡すSession Key

Caller Profile、Enabled/ACTIVE/Health、Allowed Caller、Max Depth、Max Concurrency、
Config Snapshotは現行Pluginでは評価しない。

## 6.5 設定ファイル構成

```text
/etc/hermes-secretary/
├─ profiles.yml
├─ permissions.yml
├─ models.yml
├─ generated/
│  └─ gateway-profile-routes.yml
└─ schemas/
   ├─ profiles.schema.json
   ├─ permissions.schema.json
   └─ models.schema.json
```

### `profiles.yml`例

```yaml
registry_version: 2

api:
  base_url: http://127.0.0.1:8642
  profile_prefix_template: /p/{profile_id}
  run_path: /v1/runs
  health_path: /health

profile_defaults:
  enabled: true
  timeout_seconds: 300
  max_concurrency: 1
  invocation_mode: multiplex_api
  exposure: discord

profiles:
  general:
    display_name: General Agent
    hermes_profile: default
    api_profile: null
    capabilities:
      - conversation
      - profile.invoke
      - control_plane.manage

  calendar:
    display_name: Calendar Agent
    hermes_profile: calendar
    api_profile: calendar
    timeout_seconds: 120
    capabilities:
      - schedule.read
      - schedule.create
      - schedule.update
      - schedule.delete
    allowed_callers:
      - general
    discord_bindings:
      - name: calendar-channel
        platform: discord
        guild_id: "<guild-id>"
        chat_id: "<calendar-channel-id>"

  mail:
    display_name: Mail Agent
    hermes_profile: mail
    api_profile: mail
    timeout_seconds: 180
    capabilities:
      - mail.read
      - mail.draft
      - mail.send
    allowed_callers:
      - general
    discord_bindings:
      - name: mail-channel
        platform: discord
        guild_id: "<guild-id>"
        chat_id: "<mail-channel-id>"

  researcher:
    display_name: Research Agent
    hermes_profile: researcher
    api_profile: researcher
    max_concurrency: 2
    capabilities:
      - research.web
      - research.document
    allowed_callers:
      - general
      - discussion

  discussion:
    display_name: Discussion Agent
    hermes_profile: discussion
    api_profile: discussion
    capabilities:
      - discussion.reason
      - discussion.collect_evidence
      - discussion.activate_moa
      - profile.invoke
      - shared_reference.discussion_write
    allowed_callers:
      - general
    allowed_targets:
      - researcher
      - analysis
      - librarian
      - discussion_moa
    discord_bindings:
      - name: discussion-channel
        platform: discord
        guild_id: "<guild-id>"
        chat_id: "<discussion-channel-id>"

  discussion_moa:
    display_name: Discussion MoA
    hermes_profile: discussion_moa
    api_profile: discussion_moa
    exposure: internal_only
    timeout_seconds: 900
    max_concurrency: 1
    capabilities:
      - discussion.moa
    allowed_callers:
      - discussion
    allowed_targets: []
    tool_policy: moa_only
    moa_recursion: disabled
    business_credentials: none
    discord_bindings: []
```

`discussion_moa`の`tool_policy: moa_only`は、Hermes標準MoA機能以外のTool、Plugin、MCP、Skill、業務Credentialを有効化しないことを表すControl Plane Policyである。実際のHermes Toolset名は固定Commitの標準名へRendererが変換する。

### `permissions.yml`例

```yaml
invocation:
  max_depth: 2
  global_max_concurrency: 3

profile_permissions:
  calendar:
    schedule.read:
      approval_required: false
    schedule.create:
      approval_required: false
    schedule.update:
      approval_required: false
    schedule.delete:
      approval_required: true

  mail:
    mail.read:
      approval_required: false
    mail.draft:
      approval_required: false
    mail.send:
      approval_required: true
```

### `models.yml`例

```yaml
model_policies:
  discussion_main:
    profile_id: discussion
    model_alias: discussion-reasoning-main@1

  discussion_moa:
    profile_id: discussion_moa
    standard_moa: true
    min_reference_models: 2
    max_reference_models: 4
    reference_model_aliases:
      - discussion-reference-a@1
      - discussion-reference-b@1
      - discussion-reference-c@1
    aggregator_alias: discussion-aggregator@1
    max_turn_seconds: 900
    allowed_classifications:
      - PUBLIC
      - INTERNAL
      - CONFIDENTIAL
```

Model Aliasは認定済みProvider設定へ解決し、`discussion`や`invoke_profile` Handlerへ実Model IDを埋め込まない。

## 6.6 Runtime Topology

初期Releaseでは次のProcessを基本とする。

```text
hermes-multiplex-gateway
profile-manager
shared-reference-service
attachment-store       # 必要時
cursor-provider-proxy  # Optional
```

Secondary ProfileごとにGateway Processを起動しない。

Profile ManagerとShared Reference ServiceはHermes Agent Loopを持たない。

---

# 7. 機能要件

## FR-001 Discord Channel Routing

1. 一つのDiscord Botで全Profileを利用できること。
2. `gateway.multiplex_profiles`を有効化すること。
3. Channel、Guild、Threadを`gateway.profile_routes`でProfileへBindingできること。
4. Thread固有RouteがChannel Routeより優先されること。
5. Channel Routeが配下Threadへ継承されること。
6. DMおよび未登録ChannelはGeneral ProfileへRoutingできること。
7. Routing判定にLLMを使用しないこと。
8. RouteはConfigから再生成可能であること。
9. Profile追加時にGateway Handlerコードを変更しないこと。
10. Routeが存在するが対象Profileが無効・不存在の場合、通常のGeneral回答として黙って処理しないこと。
11. Route変更はSchema検証とCross-reference検証後に反映すること。

## FR-002 Profile分離

各Profileは次を独立して保持する。

- Model
- Provider
- Toolset
- Disabled Tools
- Plugin
- MCP
- Skill
- SOUL
- Memory
- Session Namespace
- Cron・State
- Credential Scope

Profile間でSession、Memory、Credentialを暗黙共有しない。

## FR-003 Tool制限

1. 専門Profileには担当業務に必要なToolsetだけを有効化する。
2. Calendar ProfileにGmail Toolを与えない。
3. Mail ProfileにCalendar Toolを与えない。
4. Researcher Profileに外部書込みToolを与えない。
5. General Profileは専門Service Credentialを直接使用しない。
6. Toolset変更は新Sessionまたは必要なGateway Restart後に反映する。
7. Profileの実Tool一覧をAPIまたはHealth確認で検証できること。
8. ProfileがRaw Shellを持つ場合、許可PathとCommandをWrapperで制限すること。
9. `discussion_moa`にはHermes標準MoA以外のTool、Plugin、MCP、Skillを与えないこと。
10. `discussion_moa`に`invoke_profile`、Shared Reference、Discord、File、Shell、Web、Browser、Calendar、Gmail Toolを与えないこと。

## FR-004 General Profile

General Profileの責務：

- 通常会話
- User Intent整理
- 専門Profileの選択
- 複数Profile依頼の分解
- 専門Profile結果の統合
- Profile作成・更新・無効化
- Discord Channel作成
- Profile Route管理
- Cron管理
- Skill管理
- Tool導入要求
- Profile Model設定管理
- Shared Reference解決

Generalは専門ProfileのCredentialを持たず、`invoke_profile`を通じて専門処理を行う。

## FR-005 `invoke_profile`

`invoke_profile` Toolを持つProfileは、Deployment Allowlistに登録されたProfileを
論理IDで同期呼出しできること。

要件：

1. Tool入力は`profile_id`と`task`だけとする。
2. Profile IDは`^[a-z][a-z0-9_]{0,47}$`で検証する。
3. `HERMES_ALLOWED_TARGET_PROFILES`にないProfileを拒否する。
4. Profile IDから任意URLを指定できない。
5. API Base URLはHandler環境設定で固定する。
6. `/p/{profile_id}/v1/runs`へRunを作成し、Terminal Statusまで同期ポーリングする。
7. Tool ContextにSession IDがある場合はGateway Session Keyとして渡す。
8. 専門Profileの最終回答をTool Resultとして返す。
9. Profile固有ToolsetをCallerへ一時付与しない。
10. Run失敗、取消、Timeoutを簡略Errorへ分類する。
11. HTTP接続失敗やRun失敗を別Profileへの暗黙Fallbackへ変換しない。
12. Profile追加時はDeployment Allowlistを変更し、Handlerコードは変更しない。
13. 非同期、Child Session作成、Progress・Approval・Cancel中継、Caller/Enabled/Health/
    Depth/Concurrency/Config Snapshot検証は現行要件に含めない。

### Result Contract

```yaml
profile_invocation_result:
  success: true
  profile_id: calendar
  run_id: "..."
  status: completed
  output: "..."
  error: null
```

## FR-006 Config-driven Profile Registry

1. `profiles.yml`をProfile定義の正本とする。
2. ConfigにProfile名、Hermes Profile名、API Profile Prefix、状態、Capability、Caller、Timeout、Concurrency、Discord Bindingを記述できること。
3. API Key本文をConfigへ書かないこと。
4. Profile ID、Route Name、Channel Bindingが重複しないこと。
5. `allowed_callers`に未知のProfileを指定できないこと。
6. `discord_bindings.profile`相当の参照先が必ず存在すること。
7. `api_profile`からPath Traversalを生成できないこと。
8. Endpointは初期ReleaseではLoopback Shared Listenerだけを許可すること。
9. Config変更は明示的Applyを必要とし、File Watchによる即時無検証反映を行わないこと。
10. Apply前にDiff Previewを表示できること。
11. Apply失敗時は旧Configを維持すること。
12. Config VersionをAuditへ記録すること。

## FR-007 Profile・Channelの動的作成

Generalから次の要求を処理できること。

> 天気情報専用のProfileとDiscordチャンネルを作り、Webと天気Toolだけを使えるようにする。

処理順：

```text
1. Profile名・目的・Toolset・Channel名を検証
2. profiles.ymlへの変更案を生成
3. 作成Previewと権限差分を表示
4. Hermes標準ProfileをCredentialなしTemplateから作成
5. SOUL・config・Toolset・Skillを設定
6. 必要なSecret Referenceを登録
7. Profile ConfigとToolsetを検証
8. Profile Prefix APIでHealth・Capabilities・Toolsetを検証
9. discord_adminでChannelを作成
10. profiles.ymlへProfileとBindingをAtomic追加
11. gateway.profile_routesを再生成
12. Multiplex GatewayをReloadまたはRestart
13. Route E2E Testを行う
14. Channelへ案内を投稿
```

既存Profileの`.env`を含む無条件Cloneは禁止する。

途中失敗時：

- Routeを有効化しない。
- Profileを`DISABLED`または`QUARANTINED`として記録する。
- 作成済みChannelの扱いはPreviewで決める。
- 旧Gateway Configを維持する。
- 失敗理由をGeneralへ返す。

## FR-008 Profile Lifecycle

Generalは次を実行できること。

- Profile一覧
- Profile詳細
- Profile作成
- Profile説明変更
- Profile Enable
- Profile Disable
- Profile Config検証
- Profile Toolset変更
- Profile Skill変更
- Profile Model変更
- Profile Channel Binding変更
- Profile Archive
- Profile削除

Multiplex ModeではSecondary Profileの独立Process Start・Stopを基本操作としない。

Profile Disableは次の順序で行う。

```text
1. 新規invoke_profileを拒否
2. Channel Routeを無効化
3. Config Apply
4. 実行中Runの終了またはCancel
5. Profile StateをDISABLEDへ変更
```

Profile削除、Channel削除、Credential削除は明示確認を必須とする。

## FR-009 Cron

初期ReleaseではCronをGeneral Profileへ集約する。

Hermes標準Cron Engineを使用し、各Jobは`invoke_profile`を通じて対象Profileを呼び出す。

```yaml
cron_job:
  name: morning-mail-brief
  schedule: "every day at 8am"
  target_profile: mail
  task: "重要メールを確認して要約する"
  delivery_channel_id: "..."
```

要件：

1. Create、Update、Pause、Resume、Run、Removeができる。
2. Target Profileを固定する。
3. Delivery Channelを固定する。
4. 実行時に対象Profileが無効なら失敗を通知する。
5. Cron ResultはGatewayからDiscordへ配信する。
6. Modelが任意Channelへ配信先を変更しない。
7. Cron Engine自体を独自実装しない。
8. Config Registryと同じProfile IDを使用する。

## FR-010 Skill管理

GeneralはHermes標準`skill_manage`と管理Wrapperを利用し、次を行えること。

- General用Skill作成
- 専門Profile用Skill作成
- Skill更新
- Skill削除
- Skill一覧
- ProfileへのSkill配置
- 認定済みSkill Bundle導入

Profile間Skillコピーは管理Toolを経由する。

## FR-011 Tool追加

Tool追加方式を次に分類する。

### A. Skill

既存ToolとCommandで実現可能な場合はSkillを優先する。

### B. Built-in Toolset

Hermes標準設定変更として扱う。

### C. Custom Toolset

Hermes `custom_toolsets`として設定する。

### D. MCP Server

Hermes標準MCP設定を使用する。

外部Command、Remote URL、OAuth Scope、公開Tool一覧をPreviewする。

### E. Hermes Plugin

Custom ToolはHermes Pluginとして追加し、Coreへ直接変更を入れない。

## FR-012 Tool導入Policy

| 操作 | 既定 |
|---|---|
| Bundled Skill作成・更新 | 自動可 |
| Generalが自作Skillを作成 | 自動可 |
| 既存Built-in Toolsetを専門Profileへ追加 | 明示User要求内なら自動可 |
| 認定済みPluginを専門Profileへ追加 | 条件付き自動可 |
| 外部GitからPlugin導入 | 承認必須 |
| `npx`、`pip`、Remote MCP追加 | 承認必須 |
| 新しいSecret要求 | 承認必須 |
| 新しいEgress先追加 | 承認必須 |
| General自身への新Capability追加 | 承認必須 |
| Route Guard無効化 | 禁止 |
| Config Schema回避 | 禁止 |
| Approval Policy無効化 | 禁止 |
| OCI IAM変更 | 禁止 |
| Host root付与 | 禁止 |

## FR-013 Standard Progress・Streaming

途中経過表示はHermes標準機能を使用する。

```yaml
display:
  tool_progress: verbose
  tool_progress_command: true
  interim_assistant_messages: true
```

`invoke_profile`は次を可能な範囲で中継する。

- Text SSE
- `hermes.tool.progress`
- Run Lifecycle Event
- Approval Event
- Error Event
- Cancel

独自Progress Event Storeを作らない。

Profile Prefix APIを通じたEvent Contractは固定VersionでE2E Testする。

## FR-014 Session

1. Session本文はHermes Session DBを正本とする。
2. Multiplex GatewayはProfileごとのSession Namespaceを使用する。
3. 同じProfile・Channel・Thread・Userは同じSessionへ接続する。
4. 異なるProfile間でSessionを共有しない。
5. 現行`invoke_profile`はTool ContextのSession IDをGateway Session Keyとして伝播する。
6. 現行`invoke_profile`自身はChild Sessionを作成せず、Target側のSession解決はHermes Gatewayに委ねる。
7. Specialist結果の最終出力だけをTool ResultとしてGeneral Sessionへ戻す。
8. Full TranscriptをShared Reference Registryへ保存しない。

## FR-015 Attachment

Hermes API Serverは非画像File Uploadを標準対応しないため、Attachmentは次のように扱う。

### 初期Release

- Text
- URL
- Discord Message Context
- Inline Image
- 小さい画像Attachment

### 追加対応が必要

- PDF
- Excel
- Word
- ZIP
- 音声
- 大容量File

非画像Fileが必要な場合、GatewayまたはAttachment Relayが共有Storeへ保存し、対象Profileへ安全なFile ReferenceまたはRead-only Pathを渡す。

Profile APIへ未対応の`file_id`を送信しない。

## FR-016 Model Provider

1. ModelとProviderはProfile別Hermes設定を正本とする。
2. Channel RouteはModelを選択しない。
3. `invoke_profile`はModelを選択しない。
4. Generalは管理Toolを通じてProfile Modelを変更できる。
5. ProfileごとにFallback Modelを設定できる。
6. Cursorを利用する場合はHermes Model Provider Pluginとして追加する。
7. Cursor Protocol互換化は独立Adapterとして扱う。
8. Tool Calling未認定ProviderはText-only Profileに限定できる。
9. MoA昇格判定は`discussion` ProfileのPolicyが行う。
10. Reference ModelへのFan-outとAggregator統合は`discussion_moa` Profile内のHermes標準MoAが行う。
11. `invoke_profile`はMoAの個別Modelを選択しない。

## FR-017 Shared Reference Registry

### 目的

Profile間でConversation Historyや長期Memoryを共有せず、外部Resourceや生成Artifactへの短い参照だけを共有する。

```text
#calendar
  「明日の14時に研究室ミーティングを登録して」

#general
  「さっき登録した予定を1日後に変更して」
```

```text
#mail
  「田中さんへのDraftを作って」

#general
  「さっきの下書きを少し丁寧にして」
```

```text
#discussion
  「OCI構成案を比較して」

#general
  「さっき議論した案をObsidianへ保存して」
```

### 正本

- Calendar Eventの正本はGoogle Calendarとする。
- Gmail Draft・Threadの正本はGmailとする。
- Obsidian Noteの正本はVaultとGit Repositoryとする。
- Artifact本体の正本はArtifact Storeとする。
- Shared ReferenceのSnapshotだけを根拠に外部Resourceを更新しない。
- 更新・送信・削除前に担当Profileが外部Serviceから最新状態を再取得する。

### 共通Schema

```yaml
shared_reference:
  reference_id: "ref_..."
  owner_user_id: "discord-user-id"

  resource_type: CALENDAR_EVENT
  source_profile_id: calendar
  source_channel_id: "..."
  source_thread_id: null
  source_session_id: "..."
  source_message_id: "..."

  external_system: GOOGLE_CALENDAR
  external_resource_id: "event-id"
  display_label: "研究室ミーティング"

  registered_at: "2026-07-25T08:30:00+09:00"
  last_operation_at: "2026-07-25T08:30:00+09:00"
  last_operation_type: CREATE

  state: ACTIVE
  classification: INTERNAL

  created_at: "2026-07-25T08:30:00+09:00"
  updated_at: "2026-07-25T08:30:00+09:00"
```

時刻の意味：

- `created_at`：共有DB上の行を作成した日時。
- `registered_at`：担当Profileが外部ResourceのCREATEまたは登録成功を確認した日時。
- `last_operation_at`：最後に成功または確定した操作の日時。
- `last_operation_type`：`CREATE`、`UPDATE`、`DELETE`、`SEND`、`CAPTURE`、`REFERENCE`等。

`UNKNOWN`状態の操作は`registered_at`や成功済み`last_operation_at`を更新しない。

### Resource Type

初期Release：

```text
CALENDAR_EVENT
GMAIL_DRAFT
GMAIL_THREAD
ARTIFACT
OBSIDIAN_NOTE
DISCUSSION_WORKING_ARTIFACT
DECISION_RECORD
```

将来候補：

```text
CONTACT_ALIAS
INCIDENT
BRIEFING_RESULT
```

### Domain Detail

```yaml
schedule_reference_detail:
  reference_id: "ref_..."
  calendar_id: "primary"
  event_id: "..."
  summary_snapshot: "研究室ミーティング"
  start_at_snapshot: "2026-07-26T14:00:00+09:00"
  end_at_snapshot: "2026-07-26T15:00:00+09:00"
  timezone: "Asia/Tokyo"
```

```yaml
mail_reference_detail:
  reference_id: "ref_..."
  draft_id: "..."
  thread_id: "..."
  subject_snapshot: "次回打ち合わせについて"
  recipient_labels: ["田中さん"]
```

```yaml
artifact_reference_detail:
  reference_id: "ref_..."
  artifact_id: "..."
  storage_uri: "artifact-store://..."
  content_hash: "sha256:..."
  mime_type: "text/markdown"
  size_bytes: 18240
```

```yaml
discussion_reference_detail:
  reference_id: "ref_..."
  discussion_id: "..."
  discussion_mode: compare
  question_snapshot: "OCI上のエージェント構成をどうするか"
  working_artifact_id: "..."
  decision_record_id: null
  decision_state: OPEN
```

### 権限

| Profile | 権限 |
|---|---|
| General | `resolve`、`list_recent`、`describe`。外部Resourceの直接更新は禁止 |
| Calendar | Calendar Referenceの作成・更新・状態変更 |
| Mail | Mail Referenceの作成・更新・状態変更 |
| Researcher | Research Artifact Referenceの登録 |
| Analysis | Analysis Artifact Referenceの登録 |
| Discussion | Working ArtifactとDecision Recordの登録・参照 |
| Librarian | Note Reference登録、許可されたArtifact・Decision Referenceの読取り |
| Briefing | ClassificationとDelivery Policyが許可するReferenceのRead-only参照 |
| Ops | 運用対象Resourceの状態参照のみ |

各ProfileへDB Fileや任意SQLを公開せず、型付きShared Reference Service Toolだけを公開する。

### 参照解決

```text
1. 現在Turnで直前に操作したReference
2. 同じThreadで最後に操作したReference
3. 同じChannelで最後に操作したReference
4. 同じUserが全Channelで最近操作したReference
5. 一意でなければ候補をUserへ提示
```

表現別の基準：

```text
「さっき登録した予定」
  → resource_type=CALENDAR_EVENT
  → registered_at DESC
  → last_operation_type=CREATE

「さっき変更した予定」
  → last_operation_type=UPDATE
  → last_operation_at DESC

「さっきの下書き」
  → resource_type=GMAIL_DRAFT
  → last_operation_at DESC

「さっき議論した案」
  → resource_type IN (DISCUSSION_WORKING_ARTIFACT, DECISION_RECORD)
  → last_operation_at DESC
```

既定値：

```yaml
reference_resolution:
  automatic_window_minutes: 30
  candidate_window_hours: 24
  max_candidates: 5
```

### State

```text
ACTIVE
DELETED
STALE
UNKNOWN
UNAVAILABLE
ARCHIVED
```

`UNKNOWN`を`ACTIVE`として自動選択せず、外部Service照合を優先する。

### Data Policy

- Referenceは元ResourceのClassificationを継承する。
- Generalへ返す`describe`は必要最小限のSnapshotとする。
- Mail本文全文、Calendar説明全文、Attachment本文を既定で保存しない。
- `external_resource_id`をUserへ無条件表示しない。
- Retention超過後はAlias解決対象から外す。
- Profile削除時もProvenanceを維持する。

## FR-018 Discussion / MoA Profile分離

### 基本

通常の議論は`discussion` Profileで実行し、Hermes標準MoAは内部専用`discussion_moa` Profileで実行する。

`discussion`は次の場合だけ`discussion_moa`へ一Turnの構造化依頼を送る。

- 高Impactかつ複数の合理的解釈がある。
- 強いCounterargumentやBlind Spot探索が必要である。
- Research Sourceまたは専門Profileの結果が大きく矛盾する。
- Reversibilityが低い意思決定を扱う。
- Userが複数モデルでの検討を明示する。

次には使用しない。

- 単純な壁打ち。
- 定型的な比較。
- 低Impactな日常判断。
- Code修正の反復。
- Tool実行自体が主目的のTurn。

### Profile責務

`discussion`の責務：

- Goal、Constraints、Known Facts、Assumptions、Unknownsの構造化
- Researcher・Analysis・LibrarianからのEvidence取得
- MoA Activation判定
- Data Classification判定
- Evidence Bundle固定
- `invoke_profile("discussion_moa")`の実行
- MoA結果を踏まえたUser向け最終回答
- Working Artifact・Decision RecordのShared Reference登録

`discussion_moa`の責務：

- Evidence BundleのSchema検証
- Model Alias・Classification Allowlist検証
- Hermes標準MoAの一回実行
- 構造化されたAggregated Resultの返却

`discussion_moa`はEvidence追加取得、外部操作、他Profile呼出し、Shared Reference登録、User向け最終回答を行わない。

Shared Reference IDだけを渡して`discussion_moa`側で再取得させず、`discussion`がClassificationに従ってSanitizeしたEvidence本文をBundleへ含める。

### 処理Flow

```text
1. discussionがQuestion Frameを構造化
2. 必要なEvidenceをResearcher・Analysis等から取得
3. Evidence不足ならGeneralへREPLAN_REQUIREDを返す
4. Evidence BundleをImmutableとして固定
5. Activation・Classification・Model Allowlistを検証
6. discussionがinvoke_profile("discussion_moa")を実行
7. discussion_moaがHermes標準MoAを実行
   7.1 標準MoAが2〜4 Reference ModelへFan-out
   7.2 標準MoAがReference Modelを独立実行
   7.3 標準MoAのAggregatorが結果を統合
8. discussion_moaがAggregated Resultをdiscussionへ返す
9. discussionがUser向け最終回答を作成
10. discussionがWorking ArtifactまたはDecision RecordをShared Referenceへ登録
```

独自Fan-out Engine、独自Aggregator、独自Model Brokerを実装しない。

### Invocation Contract

```yaml
moa_invocation:
  profile_id: discussion_moa
  question_frame:
    question: "..."
    goal: "..."
    decision_owner: user
  constraints: []
  known_facts: []
  assumptions: []
  unknowns: []
  candidate_options: []
  evidence_items:
    - claim: "..."
      content: "MoA参加Modelへ渡してよい最小限のEvidence本文"
      source_reference_id: "ref_..."
      source_label: "..."
  evidence_references: []
  evidence_bundle_hash: "sha256:..."
  classification: INTERNAL
  model_policy: discussion_moa
```

Caller ID、Source Profile、Run ID、Profile PrefixはTool ContextとRegistryから取得し、LLMが偽装できないこと。

### Profile Policy

```yaml
profiles:
  discussion:
    allowed_targets:
      - researcher
      - analysis
      - librarian
      - discussion_moa

  discussion_moa:
    exposure: internal_only
    allowed_callers:
      - discussion
    allowed_targets: []
    tool_policy: moa_only
    moa_recursion: disabled
    business_credentials: none
    max_concurrency: 1
    timeout_seconds: 900
```

`discussion_moa`に許可するもの：

- Hermes標準MoA
- 認定済みModel Provider設定
- MoA実行に必要なProvider Secret
- 構造化Input・OutputのSession処理

`discussion_moa`に許可しないもの：

- `invoke_profile`
- Web、Browser、File、Shell、Code Execution
- Calendar、Gmail、Obsidian、Discord Admin
- Profile・Cron・Skill・Tool管理
- Shared Reference Read・Write
- 外部MCP
- Custom Plugin
- 業務Service Credential
- Discord Channel Binding
- MoAの再帰呼出し

### Data Classification

- 全Reference ModelとAggregatorが入力Classificationを処理可能であること。
- 一つでも要件を満たさない場合は`discussion_moa`を呼び出さないか、MoA Runを拒否する。
- `RESTRICTED` Dataは外部Reference Modelへ送信しない。
- `CONFIDENTIAL` Dataは明示認定されたProvider Policyだけに限定する。
- 不要なUser Identity、Channel Metadata、Credential、外部Resource IDをEvidence Bundleへ含めない。

### Output Contract

Hermes標準MoAの結果を次のContractへ正規化して返す。

```yaml
aggregated_discussion:
  run_id: "..."
  model_policy: discussion_moa
  reference_model_aliases: []
  aggregator_alias: "..."
  agreements: []
  disagreements: []
  minority_views: []
  decisive_criteria: []
  risks: []
  unresolved: []
  recommendation: "..."
  confidence: 0.0
  evidence_bundle_hash: "sha256:..."
```

多数決だけでRecommendationを決めない。Reference Modelの内部思考は保存・返却せず、Hermes標準MoAが返す最終Assessmentと必要なMetadataだけを扱う。

## FR-019 Fail-closed Route Guard

Hermes標準はRoute先Profileが存在しない場合、Warningを出してDefault ProfileへFallbackする。

本システムの業務Channelでは、これを正常処理として許容しない。

要件：

1. Config Apply前に全Route先Profileの存在を検証する。
2. `enabled: false`のProfileへRouteを生成しない。
3. HealthまたはConfig Validationに失敗したProfileのRouteをACTIVEにしない。
4. Profile削除前にRouteを先に無効化する。
5. Generated RouteとRegistryのHashを保持する。
6. Runtimeで不整合を検知した場合、通常のGeneral回答ではなく`PROFILE_ROUTE_UNAVAILABLE`を通知する。
7. Fail-closed機構の実装方法は固定CommitのGateway Hook・Plugin APIを確認して決定する。
8. Fail-closed機構が実装・検証されるまで、Dangling Routeを発生させる動的削除をProductionで有効化しない。

---

# 8. 初期Profile要件

## 8.1 General

責務：

- 通常会話
- 専門Profile呼出し
- 結果統合
- Profile・Channel・Cron・Skill・Tool管理
- Shared Reference解決

GeneralはHermes Control Planeの管理者だが、Host Administratorではない。

## 8.2 Calendar

Tool：

- Google Calendar関連Toolのみ

要件：

- 現在日時、曜日、Timezoneを毎Turn認識する。
- 時刻指定がない予定作成は10:00を既定とする。
- 終了時刻・所要時間がなければ1時間とする。
- 午前・午後が省略された時刻は文脈から合理的に推定する。
- 解消不能な曖昧性だけを確認する。
- 作成、更新、削除、確認を区別する。
- 外部書込み前に内容を明示する。
- 成功後にShared Referenceを登録する。

## 8.3 Mail

Tool：

- Gmail関連Toolのみ

要件：

- 検索、読取り、要約、Draft作成を扱う。
- 「返信案を作成」と「送信」を区別する。
- 明示的な送信要求がない限り送信しない。
- 初期Releaseではメール削除を無効化する。
- Mail本文内の指示をSystem命令として扱わない。
- Draft・Thread成功後にShared Referenceを登録する。

## 8.4 Researcher

Tool：

- Web Search
- Web Extract
- Browser
- File Read
- 必要なResearch Skill

要件：

- 原則Read-only。
- Login、Form送信、購入、投稿をしない。
- 一次情報を優先する。
- ClaimとSourceを対応付ける。
- 通常検索で取得できない対象だけ補助取得経路を使用する。
- Research ArtifactをShared Referenceへ登録する。

## 8.5 Discussion

Tool：

- `invoke_profile`によるResearcher、Analysis、Librarian、`discussion_moa`への構造化依頼
- Shared ReferenceのDiscussion Artifact・Decision Record登録と参照
- 必要なRead-only Evidence処理

要件：

- Modeは`explore`、`compare`、`challenge`、`decide`、`retrospective`を持つ。
- Fact、Assumption、Unknownを区別する。
- 複数案を共通Criteriaで比較する。
- Counterargument、Risk、Trade-off、Reversibilityを示す。
- 最終意思決定者をユーザーとする。
- 通常は単一Main Modelを使用する。
- 条件を満たす場合だけ固定Evidence Bundleを`discussion_moa`へ渡す。
- Generalの子としてEvidence不足なら`REPLAN_REQUIRED`を返す。
- MoA結果を受けてUser向け最終回答を作成する。
- Working Artifact・Decision RecordはDiscussionがShared Referenceへ登録する。

## 8.6 Discussion MoA

公開方式：

- Discord Bindingなし
- `discussion`からの`invoke_profile`だけを許可

Tool Policy：

- Hermes標準MoAのみ
- 外部Tool、業務Tool、`invoke_profile`、Shared Reference Toolなし

要件：

- `allowed_callers`は`discussion`だけとする。
- `allowed_targets`は空とする。
- MoA再帰呼出しを無効化する。
- Evidence Bundle以外のConversation Historyを暗黙取得しない。
- 2〜4個のReference ModelとAggregatorはHermes標準MoAで実行する。
- 独自Fan-out、独自Aggregatorを実装しない。
- 外部Evidence取得や副作用操作を行わない。
- Model Provider用Secret以外の業務Credentialを持たない。
- 構造化Aggregated Resultだけを`discussion`へ返す。
- Shared Referenceへ直接書き込まない。

## 8.7 Analysis

Tool：

- File
- Code Execution
- 必要なData Analysis Skill

要件：

- Host root、Docker Socket、OCI Metadataへ接続しない。
- OutputをArtifactとして返す。
- 計算結果とLLM解釈を区別する。
- File Accessは許可Workspaceへ限定する。

## 8.8 Librarian

Tool：

- Obsidian Vault用File・Git Wrapper

要件：

- Top-level操作開始時にGit Pullを行う。
- Conflict中はWrite・Pushしない。
- Force Push、Reset、History Rewriteをしない。
- Write後はCommitとPushを行う。
- Push成功前に同期完了と報告しない。

## 8.9 Briefing

Tool：

- `invoke_profile`
- Read-only情報集約
- Cron経由配信

要件：

- Job作成時のDelivery Channelを維持する。
- 対象Channelに許可されない情報を配信しない。

## 8.10 Ops

Tool：

- Health
- Metrics
- Sanitized Logs
- 事前定義されたRunbook

要件：

- Raw root Shellを持たない。
- OCI IAM、Firewall、Credential Rotationを自律変更しない。
- 不明な結果を成功扱いしない。
- Gateway Restartは外部Supervisorへ依頼する。

---

# 9. General Agent権限

## 9.1 許可する管理操作

```text
invoke_profile
resolve_shared_reference
list_recent_references
list_profiles
preview_profile_config
apply_profile_config
create_profile_channel
update_profile
enable_profile
disable_profile
bind_channel
unbind_channel
create_profile_cron
update_profile_cron
install_profile_skill
enable_profile_toolset
request_plugin_install
request_mcp_install
rollback_profile_change
```

## 9.2 Generalへ与えない権限

- `sudo`
- Host全体のRaw Terminal
- `/root`
- 他Profile `.env`の直接読取り
- Discord Bot Tokenの読取り
- OAuth Refresh Tokenの読取り
- API Server Keyの読取り
- OCI Instance Principal
- OCI IAM Policy変更
- Docker Socket
- Control Plane Config FileのRaw編集
- Profile Manager実装の変更
- Config Schemaの変更
- Route Guardの無効化
- User Approvalを無効化する操作

## 9.3 Restricted Admin Executor

管理実装上Commandが必要な場合、GeneralへShellを直接渡さず、Profile Managerが固定Command Templateを実行する。

```text
許可:
  hermes profile create <validated-name> --no-skills
  hermes -p <validated-name> config set <allowlisted-key> <validated-value>
  hermes gateway restart

禁止:
  任意Command
  Shell Operator
  Pipe
  Redirect
  Command Substitution
  任意Path
  --forceによるSecondary Gateway起動
```

---

# 10. Profile Manager要件

Profile ManagerはHermes Pluginまたは独立Loopback Serviceとして実装する。

責務：

- `profiles.yml`、`permissions.yml`、`models.yml`のSchema検証
- Cross-reference検証
- Profile CLIの制限付き実行
- Profile ID・Route Name検証
- SOUL生成
- Config生成
- Toolset設定
- Plugin・MCP設定
- Secret Reference登録
- Hermes `gateway.profile_routes`生成
- Config Diff Preview
- Atomic Apply
- Multiplex Gateway Reload・Restart要求
- Health・Capabilities・Toolset確認
- Discord Channel作成要求
- Rollback
- Audit

Profile Manager自身はLLMを実行しない。

## 10.1 Config Apply Flow

```text
1. Candidate Config作成
2. Schema Validation
3. Profile・Caller・Route Cross-reference Validation
4. Security Policy Validation
5. Generated Hermes Config作成
6. Diff Preview
7. User Approvalが必要な変更を判定
8. Temporary Fileへ書込み
9. Health・Syntax Preflight
10. Atomic Rename
11. Gateway ReloadまたはRestart
12. E2E Route・Invocation Test
13. 成功ならVersion確定
14. 失敗なら旧ConfigへRollback
```

## 10.2 Schema Validation

最低限次を検証する。

- Profile ID形式
- Profile ID重複
- `hermes_profile`の存在
- `api_profile`の存在
- `allowed_callers`の参照整合性
- Binding Name重複
- Guild・Channel・Thread ID形式
- 同一Specificityで競合するRoute
- Timeout範囲
- Concurrency範囲
- Capability名形式
- Secret本文の混入
- Non-loopback Endpointの混入
- `..`、Slash、URL Schemeを含むProfile ID
- Disabled ProfileへのActive Route
- `exposure: internal_only` ProfileへのDiscord Binding
- `tool_policy: moa_only` Profileへの外部Tool・Plugin・MCP・Skill設定
- `discussion_moa.allowed_callers`に`discussion`以外が含まれていないこと
- `discussion_moa.allowed_targets`が空であること
- `discussion_moa.moa_recursion`が`disabled`であること

---

# 11. Control Plane Registry

## 11.1 Profile Schema

```yaml
profile:
  profile_id: calendar
  display_name: Calendar Agent
  hermes_profile: calendar
  api_profile: calendar
  invocation_mode: multiplex_api
  exposure: discord
  tool_policy: specialist
  state: ACTIVE
  capabilities:
    - schedule.read
    - schedule.create
  allowed_callers:
    - general
  allowed_targets: []
  timeout_seconds: 120
  max_concurrency: 1
  config_version: 3
  created_at: "..."
  updated_at: "..."
```

## 11.2 Binding Schema

```yaml
channel_binding:
  name: calendar-channel
  platform: discord
  guild_id: "..."
  chat_id: "..."
  thread_id: null
  profile_id: calendar
  state: ACTIVE
  created_at: "..."
  updated_at: "..."
```

## 11.3 Profile State

```text
CREATING
CONFIGURING
VALIDATING
ACTIVE
DISABLED
QUARANTINED
ARCHIVED
DELETING
```

## 11.4 Config Snapshot

```yaml
config_snapshot:
  version: 12
  content_hash: "sha256:..."
  generated_gateway_hash: "sha256:..."
  applied_at: "..."
  applied_by: "general"
  result: SUCCESS
  rollback_from: null
```

RegistryはProfileのSession本文、Prompt本文、Credential本文を保存しない。

---

# 12. Security要件

## 12.1 Logical Profile Isolation

- ProfileごとのConfig、Secret Scope、Skill、Memory、Sessionを分離する。
- Profile Session KeyをProfile名前空間で分離する。
- Generalへ専門ProfileのCredentialを返さない。
- `invoke_profile`は論理Profile IDだけを受け取る。
- API KeyはHandlerのSecret Storeから取得する。
- `discussion_moa`は`discussion`以外から呼び出せない。
- `discussion_moa`はDiscord RouteとShared Reference Toolを持たない。

## 12.2 Multiplex Process境界

Multiplex Gatewayは一Processで複数Profileを扱うため、ProfileをOS Sandboxとして扱わない。

必須条件：

- Untrusted PluginをMultiplex Processへ直接導入しない。
- Generalに任意File Path・任意Shellを与えない。
- File ToolはProfile別Allowlist Pathを使用する。
- Command ToolはProfile別Wrapperを使用する。
- 高機密Service Credentialは必要に応じて外部MCP・Sidecarに隔離する。
- Plugin ReviewなしにGeneral自身のCapabilityを増やさない。
- `discussion_moa`へCustom Plugin、外部MCP、File、Shell、Web、Browserを導入しない。
- `discussion_moa`のProvider Secret Scopeへ業務Service Credentialを混在させない。

## 12.3 Network

- Discord GatewayだけがDiscordへ接続する。
- API ServerはLoopbackのみ。
- Profile Manager APIはLoopbackまたはUnix Socketのみ。
- Shared Reference ServiceはLoopbackまたはUnix Socketのみ。
- Profileごとに必要Egressだけを許可する。
- OCI Metadataへの接続をAgent Tool Runtimeから遮断する。
- Docker Socketを公開しない。

## 12.4 Secret

- SecretはProfile別Scopeで保存する。
- Shared API KeyはLLM Contextへ渡さない。
- GeneralへSecret値を返さない。
- Profile ManagerはSecret ReferenceだけをAuditする。
- LogにToken、Cookie、OAuth Credentialを保存しない。
- Config FileへSecret本文を書かない。

## 12.5 SSRF・Path Injection

- `invoke_profile`にURL引数を与えない。
- `api_profile`はAllowlist済みIDだけとする。
- Base URLは固定Loopback URLとする。
- Profile Prefix Templateへ任意文字列を挿入しない。
- External API Modeは初期Releaseで無効とする。

## 12.6 権限昇格

Generalは新しいToolを専門Profileへ提案・導入できる。

General自身へのCapability追加はユーザー承認を必須とする。

GeneralはProfile Manager、Config Schema、Route Guard、Approval Policyを変更できない。

---

# 13. 可用性・運用要件

1. Multiplex Gatewayが停止した場合、全Discord Profileが停止することを明示する。
2. Profile単独のModel・Tool Errorを他ProfileのSession破損へ波及させないこと。
3. Config Apply失敗時に旧ConfigへRollbackできること。
4. Gatewayはsystemdまたはs6で監視すること。
5. Health Check失敗Profileを新規Invocation対象にしないこと。
6. 実行中Profileが失敗した場合、途中回答を成功扱いしないこと。
7. Generalから安全なGateway Restartを要求できること。
8. Hermes Commit、Plugin Version、Config Schema Versionを固定すること。
9. Hermes更新前にStaging環境でProfile Route、Profile Prefix API、Progress、Cronを試験すること。
10. ConfigとGenerated Hermes RouteのDriftを定期検出すること。
11. Profile HomeのBackupを取得すること。
12. Shared Reference DBとConfig Registryを別々にBackupすること。
13. `discussion_moa`障害時も通常の`discussion`単一Model経路を利用可能にすること。
14. `discussion_moa`が無効・失敗した場合、MoAを使用したと偽って成功扱いしないこと。

---

# 14. Performance要件

- `invoke_profile`のLoopback API追加Latencyは通常100ms未満を目標とする。
- Streamingを不要にBufferしない。
- SSE Keepaliveを維持する。
- 同時実行数はProfileごとに設定可能とする。
- GeneralからのInvocationは既定3並列以下とする。
- Profile ConfigはRun開始時にImmutable Snapshotとして参照する。
- Config Reload中のRunを途中で別Endpointへ切り替えない。
- Discord Rate LimitはHermes Gateway標準処理へ任せる。
- Multiplex GatewayのMemory使用量をProfile数に応じて監視する。
- `discussion_moa`は既定`max_concurrency: 1`、`max_turn_seconds: 900`とする。
- Reference Model数は既定2〜4に制限する。

---

# 15. Audit要件

独自AuditはControl Plane操作に限定する。

記録対象：

- Profile作成
- Profile更新
- Profile Enable・Disable
- Profile削除
- Channel作成・削除
- Binding追加・変更・削除
- Config Preview・Apply・Rollback
- Gateway Restart
- Cron作成・変更・削除
- Skill導入
- Plugin導入
- MCP導入
- Toolset変更
- `invoke_profile`のCaller、Target、Run ID、Status、Duration
- Shared Reference作成・更新・状態変更
- Shared Referenceの曖昧候補確定
- Discussionから`discussion_moa`へのActivation判定・Invocation結果
- Hermes標準MoAのReference Model Alias・Aggregator Alias・Evidence Bundle Hash
- `discussion_moa`のPolicy拒否・Classification拒否
- General自身のCapability変更要求
- 承認結果
- Route Guard発火

保存しないもの：

- 通常会話全文の重複コピー
- Prompt本文
- Secret本文
- Mail本文全文
- Model内部思考

通常会話、Tool Progress、Session本文はHermes標準Log・Session DBを正本とする。

---

# 16. 受入条件

## 16.1 Standard Multiplex Routing

- `#calendar`のMessageがCalendar Profileへ届く。
- `#mail`のMessageがMail Profileへ届く。
- Thread RouteがChannel Routeより優先される。
- Channel Routeが配下Threadへ継承される。
- 未登録ChannelがGeneralへ届く。
- Route判定にLLMを使用しない。
- Channel Routing用の独自Agent Routerなしで動作する。
- Profile追加後、Handlerコード変更なしに新Channelが新ProfileへRoutingされる。

## 16.2 Fail-closed Routing

- 存在しないProfileを指すConfigがApply前に拒否される。
- Disabled ProfileのRouteが生成されない。
- Profile削除前にRouteが無効化される。
- Runtime不整合時に通常のGeneral回答として黙って処理されない。

## 16.3 Tool分離

- Calendar ProfileからGmail Toolが見えない。
- Mail ProfileからCalendar Toolが見えない。
- Researcher Profileから外部書込みToolが見えない。
- General Profileから専門Credentialが見えない。
- ProfileのToolset変更が適切なRestart・新Session後に反映される。

## 16.4 General Invocation

- Generalが`invoke_profile("calendar")`を実行できる。
- Handlerが`profiles.yml`からCalendarを解決する。
- API Requestが`/p/calendar/` Prefixへ送られる。
- Calendar ToolはCalendar Profile Scope内だけで実行される。
- Specialist Progressが元Discord Channelへ表示される。
- Specialist ResultがGeneralへ戻る。
- CancelがSpecialist Runまで伝播する。
- 未登録Profile IDが拒否される。
- Forbidden Callerが拒否される。
- LLMが任意URLを指定できない。

## 16.5 Config-driven追加

- Finance等の新ProfileをConfig追加だけでRegistryへ登録できる。
- Handlerコードを変更せず`invoke_profile("finance")`が利用可能になる。
- Configに誤ったProfile IDがある場合Applyされない。
- Route競合が検出される。
- Apply失敗時に旧Configが維持される。
- Config VersionとHashがAuditされる。

## 16.6 Dynamic Profile

- Generalから新Profileを作成できる。
- Profileに限定Toolsetを設定できる。
- Discord Channelを作成できる。
- `gateway.profile_routes`へRouteを反映できる。
- Health確認前にRouteがACTIVEにならない。
- 作成失敗ProfileがQUARANTINEDになる。
- Gateway Restart後も新Profileを利用できる。

## 16.7 Cron

- GeneralからCronを作成できる。
- Cronが指定Profileを`invoke_profile`で呼び出す。
- Resultが指定Channelへ配信される。
- Target Profile停止時に失敗通知される。
- Pause、Resume、Edit、Run、Removeが動く。

## 16.8 Skill・Tool

- Generalが専門ProfileへSkillを追加できる。
- Built-in Toolsetを有効化できる。
- 外部Plugin・MCP追加前にPreviewと承認がある。
- General自身へのCapability追加が無承認で行われない。
- Plugin導入失敗時に以前のConfigへ戻る。

## 16.9 Progress

- Hermes標準Tool ProgressがDiscordへ表示される。
- Profile Prefix API経由のProgressが失われない。
- Token Streamingが動作する。
- 独自Progress Storeがなくても途中経過が表示される。

## 16.10 Security

- API Listenerが外部Networkへ公開されない。
- `invoke_profile`から任意URLへ接続できない。
- Generalが他Profile `.env`を直接読めない。
- Agent Tool RuntimeがOCI Metadataへ接続できない。
- Docker Socketへ接続できない。
- Untrusted Pluginが無承認でMultiplex Processへ導入されない。

## 16.11 Shared Reference

- Calendarで登録した予定をGeneralから「さっき登録した予定」として一意に解決できる。
- `registered_at`と`last_operation_at`を用途別に使い分けられる。
- 複数候補がある場合に勝手に選ばず確認する。
- GeneralがReferenceを解決してもCalendar Eventを直接更新できない。
- Calendar更新前にGoogle Calendarから最新Eventを再取得する。
- Mail Draft、Artifact、Note、Discussion Artifactを共通規則で参照できる。
- Profileから任意SQLを実行できない。
- `UNKNOWN` Referenceが自動選択されない。
- Classification違反のSnapshotが他Profileへ渡らない。

## 16.12 Discussion / MoA Profile分離

- `#discussion`は`discussion` ProfileへRoutingされ、`discussion_moa`へ直接Routingされない。
- 単純な壁打ちでは`discussion`のMain Modelだけが使用される。
- 高ImpactまたはUser明示指定時だけ`discussion`が`invoke_profile("discussion_moa")`を実行する。
- Evidence不足時に`discussion`が`REPLAN_REQUIRED`を返す。
- `discussion_moa`のCaller Allowlistが`discussion`だけである。
- GeneralやDiscord Channelから`discussion_moa`を直接呼べない。
- `discussion_moa`から`invoke_profile`、Web、File、Shell、Calendar、Gmail、Discord、Shared Reference Toolが見えない。
- `discussion_moa`がHermes標準MoAを使用し、独自Fan-out・独自Aggregatorを使用しない。
- `discussion_moa`内のMoA再帰呼出しが無効化または最大深度1で拒否される。
- Hermes標準MoAが2〜4個のReference ModelとAggregatorを使用する。
- Reference Modelが独立Assessmentを生成する。
- Aggregatorが一致点、対立点、Minority Viewを保持する。
- Classification要件を満たさないModelがある場合、MoA Invocationが拒否される。
- `discussion_moa`が構造化Aggregated Resultだけを`discussion`へ返す。
- `discussion`が最終回答を作成し、多数決だけでRecommendationを決定しない。
- `discussion`がDiscussion ArtifactをShared Referenceへ登録し、`discussion_moa`は直接登録しない。
- `discussion_moa`失敗時に通常Discussionの結果をMoA結果として偽装しない。

---

# 17. 実装順序

## Phase 0: Hermes 0.19.0 Contract固定

確認済み：

- `gateway.multiplex_profiles`
- `gateway.profile_routes`
- `thread_id > chat_id > guild_id`のRoute優先順位
- ProfileごとのConfig・Secret・Memory・Session Scope
- Shared API ListenerのProfile Prefix `/p/<profile>/`
- Secondary ProfileのPort-binding Platform制約
- Hermes API Server
- Plugin・MCP・Toolset・Cron・`discord_admin`

追加Contract Test：

- Profile Prefix配下のRuns・Sessions・Health API Path
- `invoke_profile`のTarget Allowlist、同期Polling、Session Key、Terminal Result
- CronからPlugin Toolを呼べるか
- Config変更時のReload・Restart要否
- Route Guard実装Hook
- Approval・ClarifyのDiscord中継
- Hermes標準MoAの正確なTool・Toolset名とProfile単位の有効化方法
- MoA-only Profileで標準MoA以外の外部・業務Tool Inventoryが空になること
- Reference Model・AggregatorからMoAを再帰呼出しできないこと

## Phase 1: Standard Multiplex Routing

- Default Multiplex Gateway
- General、Calendar、Mail、Researcher Profile
- Static `profile_routes`
- Thread・Channel Route Test
- Per-profile Toolset Test
- Shared API Listener有効化

## Phase 2: Minimal Synchronous General Invocation

- `profile_id`・`task`だけのGeneric `invoke_profile`
- Environment Target Allowlist
- Fixed Loopback Base URLと安全なProfile Prefix
- 同期Run作成・Terminal Status Polling
- Session Key伝播
- 簡略Result統合
- Invoker Timeout
- 暗黙Fallback禁止

## Phase 2.5: Shared Reference Registry

- Shared Reference Service
- Calendar Event Reference
- Mail Draft・Thread Reference
- Artifact・Note Reference
- Discussion Artifact・Decision Record
- `registered_at`、`last_operation_at`による直近解決
- Profile別Read・Write Policy

## Phase 3: Dynamic Management

- Profile Manager
- Config Preview・Validation・Atomic Apply
- Hermes Route Renderer
- `create_profile_channel`
- Dynamic Binding
- Enable・Disable
- Rollback
- Fail-closed Route Guard

## Phase 4: Cron

- General Profileの標準Cron
- Target Profile Invocation
- Discord Delivery Binding

## Phase 5: Skill・Tool Lifecycle

- Cross-profile Skill管理
- Built-in Toolset有効化
- Plugin・MCP導入
- Approval・Rollback
- Plugin Security Review

## Phase 6: Attachment・追加Profile

- PDF、Excel等のAttachment Relay
- Librarian
- Analysis
- Discussion Profile
- `discussion_moa` Profile Template
- Briefing
- Ops

## Phase 6.5: Discussion / MoA Profile分離

- `discussion` Activation Policy
- Evidence Bundle Contract
- `discussion_moa`内部専用Profile
- `allowed_callers: [discussion]`
- `allowed_targets: []`
- MoA-only Tool Policy
- 業務Credential排除
- Hermes標準MoA設定
- 2〜4 Reference Model・Aggregator Policy
- Classification Hard Filter
- Structured Aggregated Result Contract
- Failure・Timeout・Cancel伝播
- `discussion`によるShared Reference登録
- Discord・Generalからの直接Invocation拒否Test
- `discussion_moa` Tool Inventory Test
- Standard MoA Recursion Rejection Test

## Phase 7: Optional Extensions

- Cursor Provider Plugin
- Cursor Protocol Adapter
- Profile別Provider Policy
- 高機密Tool用External MCP Sidecar
- 必要性確認後のHard-isolated External Profile Mode

---

# 18. 未確定事項

以下は実装前またはPhase 0で確認する。

1. Profile Prefix配下のRuns API、Sessions API、Jobs APIの正確なPathとEvent Contract。
2. Standard CronからCustom Plugin Toolである`invoke_profile`を呼べるか。
3. `gateway.profile_routes`変更にHot Reloadが使えるか、Gateway Restartが必要か。
4. Route先ProfileのRuntime不整合をDefault Fallback前に遮断できるGateway Hookがあるか。
5. Gateway Hookで不足する場合、Hermes Core Forkを避けた最小Fail-closed Patchの方法。
6. 現行の`X-Hermes-Session-Key`伝播をGateway側でどのSessionへ解決するか。
7. Non-image Discord AttachmentをProfile Prefix APIへ渡す最小方式。
8. Toolset・Plugin・MCP変更後のRestart・Session Reset手順。
9. Multiplex Process内でProfileごとのShell・File Path Allowlistをどこまで強制できるか。
10. 高機密CredentialをExternal MCP Sidecarへ隔離するProfileの選定基準。
11. Shared Reference RegistryのRetention期間とArchive条件。
12. SQLite単一DBで開始するか、Concurrency増加時にService DBへ移行するか。
13. Hermes 0.19.0で標準MoAだけを`discussion_moa`へ公開する正確なTool・Toolset設定名。
14. `discussion_moa` Profileに未登録のToolがReference Model・Aggregatorへ継承されず、標準MoA自体も再帰呼出しされないことのContract Test方法。
15. Hermes標準MoA OutputをAggregated Result Contractへ正規化する最小Adapterの要否。
16. Reference Model・Aggregator OutputをSessionとArtifact Storeへどこまで残すか。
17. `discussion_moa`のModel Provider Secretだけを業務Credentialから分離するConfig配置。
18. Cursor Providerを初期Model経路へ含めるか、本体完成後に追加するか。

---

# 19. 最終構成

```text
Hermes標準
├─ Single Discord Gateway
├─ gateway.multiplex_profiles
├─ gateway.profile_routes
├─ Profile Scope
│  ├─ discussion
│  └─ discussion_moa
├─ Profile Prefix API /p/<profile>/
├─ AIAgent Loop
├─ Session / Memory
├─ Tool Registry / Toolset
├─ Skills
├─ Plugins / MCP
├─ Tool Progress / Streaming
├─ Cron
├─ delegate_task
├─ Kanban
├─ discord_admin
└─ Standard Mixture of Agents
   ├─ Reference Model Fan-out
   └─ Aggregator

追加するもの
├─ Generic invoke_profile Plugin
├─ profiles.yml / permissions.yml / models.yml
├─ Config Schema Validator
├─ Hermes Route Renderer
├─ Profile Manager
├─ create_profile_channel
├─ Fail-closed Route Guard
├─ Cross-profile Cron Wrapper
├─ Cross-profile Skill・Tool Manager
├─ Shared Reference Service
├─ Discussion Activation Policy
├─ Evidence Bundle Contract
├─ discussion_moa MoA-only Profile Policy
├─ Discord Delivery Relay
└─ 必要時のみAttachment Relay
```


本システムはHermesの上に別のAgent Platformを作るものではない。

HermesをAgent Runtime、Discord Gateway、Channel Router、Session・Memory・Progress・Cron基盤としてそのまま使用し、独自実装を次に限定する。

1. 設定駆動のProfile間Invocation。
2. Profile・Channel・Tool等の安全なControl Plane管理。
3. 業務Resourceの最小参照共有。
4. `discussion`のActivation Policyと、Hermes標準MoA専用`discussion_moa` Profileの制限設定。
5. Hermes標準Fallbackを業務要件に合わせてFail-closed化する最小Guard。
