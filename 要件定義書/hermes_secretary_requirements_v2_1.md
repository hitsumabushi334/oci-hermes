# Hermes常駐秘書 要件定義書 v2.1

## Hermes標準優先・Profile分離・単一Discord Gateway構成

| 項目 | 内容 |
|---|---|
| 文書状態 | 共有Reference・Discussion混合モデル要件反映済み・レビュー待ち |
| 基準日 | 2026-07-25 |
| 配置先 | Oracle Cloud Infrastructure上の単一ユーザー向け常駐環境 |
| 対象 | Hermes Agent、Discord、専門Profile、内部Agent Router、管理Plugin |
| 最重要原則 | Hermes標準のAgent Loop、Session、Gateway、Progress、Cron、Toolset、Skill、Profileを再実装しない |

---

# 1. 背景

本システムの目的は、Discordを入口とする常駐秘書を構築し、チャンネルごとに役割と利用可能Toolを分離した専門エージェントを提供することである。

従来案では、Channel Router、Session Resolver、AgentRuntimeManager、Response Coordinator、Progress Event、独自SchedulerなどをHermesの外側に再構築する方向へ設計が拡大していた。

再検討の結果、ユーザーが必要としているのは独自Agent Platformではなく、次の機能に限定される。

1. Discordチャンネルごとに、利用可能Toolが制限された専門エージェントを使用する。
2. General Agentから、登録済みのすべての専門エージェントを呼び出す。
3. General Agentから、必要に応じてCronを作成・変更する。
4. General Agentから、新しい専門ProfileとDiscordチャンネルを作成し、Routerへ登録する。
5. General AgentがSkill、既存Toolset、Plugin、MCP等を必要に応じて追加できる。
6. Hermes標準のStreaming、Tool進捗、Session、Memory、Cron、Profile分離を維持する。
7. Profileをまたいで「さっき登録した予定」「先ほど作ったDraft」「その調査結果」等を参照できるShared Reference Registryを持つ。
8. Discussion Profileは通常の単一モデル経路に加え、重要な意思決定や強い反証が必要な場合だけ混合モデル経路へ一Turn昇格できる。
9. OCIホスト上で常駐運用するが、General Agentへ無制限のroot権限を与えない。

---

# 2. システム目的

## 2.1 主要目的

本システムは、単一のDiscord Botを通じて複数のHermes Profileを利用できるようにする。

各Profileは独立したHermes Agentとして動作し、次をProfile単位で分離する。

- `config.yaml`
- `.env`
- `SOUL.md`
- Model設定
- Toolset
- Plugin
- MCP
- Skill
- Memory
- Session
- Cron
- State DB
- Credential

General Profileは通常会話の窓口であると同時に、他Profileの呼び出しとHermes Control Planeの管理を行う。

## 2.2 利用イメージ

```text
#general
  → General Profile
  → 通常会話
  → 専門Profileの呼び出し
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

#library
  → Librarian Profile
  → Obsidian Vault関連Toolのみ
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
- Hermes CoreのFork
- LLMによるChannel Routing
- General Agentへの無制限Host root
- General AgentによるOCI IAM Policy変更
- Profile間のConversation Historyや長期Memoryの全面共有
- Google Calendar、Gmail、Obsidian等の外部データ全量を複製する共有DB
- 全Profileへ適用する汎用的な独自Model Broker

Hermes標準機能で不足する箇所だけを、Plugin、管理Tool、内部Routerとして追加する。

---

# 4. 採用する基本方針

## 4.1 Profileを専門エージェントの分離単位とする

Calendar、Mail、Researcher等を同一Profile内の疑似Agentとして作らず、Hermes Profileとして分離する。

```text
general Profile
calendar Profile
mail Profile
researcher Profile
discussion Profile
analysis Profile
librarian Profile
briefing Profile
ops Profile
```

ProfileごとのTool制限はHermes標準Toolset設定を使用する。

## 4.2 Discord Botは一つにする

Discordへ直接接続するGatewayは一つだけとする。

専門ProfileごとにDiscord Bot Tokenを発行しない。

```text
Discord
  → 単一Ingress Gateway
  → Agent Router
  → 対象Profile API Server
```

## 4.3 Profile RuntimeはHermes標準API Serverを使用する

専門ProfileはそれぞれHermes標準API ServerをLoopbackで公開する。

```text
general    → 127.0.0.1:8642
calendar   → 127.0.0.1:8643
mail       → 127.0.0.1:8644
researcher → 127.0.0.1:8645
```

Portは例であり、実際にはProfile Registryで管理する。

各Profileの実行、Tool Loop、Session、Memory、ProgressはHermesが所有する。

## 4.4 Routerは薄く保つ

Agent Routerの責務は次だけとする。

- 信頼済みDiscord Metadataの受領
- Channel・ThreadからProfileへの決定的な解決
- Profile API ServerへのRequest転送
- Session Headerの維持
- SSE・Tool Progress Eventの透過中継
- Profile Health確認
- GeneralからのProfile Invocation
- Channel Binding Registryの管理

Routerは以下を行わない。

- LLM推論
- Tool実行
- Tool Schema生成
- Session本文保存
- Memory処理
- Prompt生成
- Model Provider選択
- 回答内容の編集

## 4.5 Shared Reference Registryは業務参照だけを共有する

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

外部Resourceの正本は各外部Serviceに維持し、Shared Reference Registryは識別子、直近操作、表示用Snapshot、Provenanceだけを保持する。

## 4.6 Discussionの混合モデル経路はProfile内Model Policyとする

Discussion Profileは通常のTurnでは単一のMain Modelを使用する。

高Impactな意思決定、複数の合理的解釈、強い反証要求、Evidenceの大きな矛盾、またはUserの明示指定がある場合だけ、複数Reference ModelとAggregatorを使用する混合モデル経路へ一Turn昇格する。

この経路はDiscussion Profile専用のModel Policyであり、Channel Routerや全Profile共通の独自Model Brokerへ実装しない。Hermes標準のModel RoutingまたはMoA相当機能が固定Commitで利用できない場合だけ、Hermes Agent Loopを維持した薄いDiscussion Model Route Pluginとして実装する。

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
| Profile API | OpenAI互換API Server |
| Gateway分離 | Gateway Proxy Mode |
| Session | Profile別Session DB |
| Memory | Profile別Memory |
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
| Profile間長期Task | Kanban |
| Model設定 | Profile別Provider・Model設定 |
| Cursor Provider | Model Provider Pluginとして追加可能 |

## 5.2 薄い独自拡張が必要な機能

| 機能 | 理由 |
|---|---|
| Channel Profile Router | 標準GatewayはChannelごとのProfile切替を提供しない |
| Trusted Routing Metadata | Proxy先がChannel ID等を確実に受け取る必要がある |
| Channel Binding Registry | Channel IDとProfile IDの永続対応が必要 |
| `invoke_profile` | Generalから名前付き専門Profileを同期・非同期呼出しする |
| `create_profile_channel` | Profile作成、Channel作成、Bindingを一括化する |
| `manage_profile` | Profile設定、起動、停止、Health確認を制限付きで行う |
| `manage_profile_cron` | Generalから対象Profileを指定してCronを作る |
| `manage_profile_skills` | Generalから他ProfileのSkillを管理する |
| `request_tool_install` | Plugin・MCP導入をPolicy付きで行う |
| Discord Delivery Relay | ProfileがDiscord Tokenを持たない場合のCron・非同期結果配信 |
| Attachment Relay | 非画像DocumentをProfile APIへ渡す場合に必要 |
| Shared Reference Service | Profileをまたぐ外部Resource参照と「さっきの○○」解決が必要 |
| Discussion Model Route | 条件付きMoA昇格をDiscussion Profile内で制御する必要がある |

## 5.3 初期構成では使用しないもの

- 全Profile共通の汎用的な独自Model Broker
- 独自Approval Platform
- 独自Artifact Platform
- 独自Progress Event Store
- 独自AgentSpec Engine
- 独自Capability Registry
- 独自Scheduler
- Profile APIを迂回する直接Agent生成

必要性が実運用で確認された場合だけ追加する。

例外として、Discussion Profileの条件付き混合モデル経路とShared Reference Registryは本要件に含める。いずれもHermes Agent Loop、Session、Memoryを置き換えない。

---

# 6. 全体アーキテクチャ

```mermaid
flowchart LR
    Discord["Discord"]
    Gateway["Hermes Ingress Gateway\nDiscord I/O / Progress / Streaming"]
    Router["Agent Router\nChannel → Profile"]
    General["General Profile\nHermes API Server"]
    Calendar["Calendar Profile\nHermes API Server"]
    Mail["Mail Profile\nHermes API Server"]
    Research["Researcher Profile\nHermes API Server"]
    Discussion["Discussion Profile\nMain / MoA Route"]
    Librarian["Librarian Profile\nHermes API Server"]
    Manager["Profile Manager Plugin\nProfile / Channel / Cron / Tool"]
    Registry["Router Registry"]
    SharedRef["Shared Reference Service\nReference Metadata only"]
    RefModels["Certified Reference Models"]
    Aggregator["Certified Aggregator Model"]

    Discord --> Gateway
    Gateway --> Router
    Router --> General
    Router --> Calendar
    Router --> Mail
    Router --> Research
    Router --> Discussion
    Router --> Librarian
    General --> Manager
    Manager --> Registry
    Router --> Registry
    General --> SharedRef
    Calendar --> SharedRef
    Mail --> SharedRef
    Research --> SharedRef
    Discussion --> SharedRef
    Librarian --> SharedRef
    Discussion --> RefModels
    RefModels --> Aggregator
    Aggregator --> Discussion
```

## 6.1 Ingress Gateway

Ingress GatewayはHermes標準Discord Gatewayを使用する。

責務：

- Discord Bot Token所有
- Discord認証
- Allowed User確認
- Mention・Free-response判定
- Discord Attachment取得
- Gateway Slash Command
- Tool Progress表示
- Streaming表示
- Discord Message送信・編集
- `discord_admin`実行
- RouterへのProxy

Ingress GatewayはAgent推論を実行しないProxy Modeを基本とする。

## 6.2 Agent Router

RouterはHermes API Serverと互換性のある内部Endpointを公開する。

GatewayのProxy先をRouterへ固定し、RouterがProfile API Serverへ転送する。

```text
GATEWAY_PROXY_URL=http://127.0.0.1:<router-port>
```

RouterはRequest本文の自然言語からProfileを選択してはならない。

Routing Sourceは信頼済みMetadataだけとする。

優先順位：

```text
1. 明示Thread Binding
2. Parent Channel Binding
3. Channel Binding
4. DM → General
5. 未登録Channel → General
```

登録済みBindingが破損している場合はGeneralへ黙ってFallbackせず、Profile unavailableとして通知する。

## 6.3 Profile API Server

各ProfileはHermes標準Gateway ProcessまたはAPI Server Processとして起動し、Discord Platform Adapterは無効にする。

Profile APIはLoopbackでのみ公開し、Bearer Keyで認証する。

RouterはProfileごとのAPI KeyをSecret Storeから取得する。

## 6.4 Trusted Routing Metadata

標準Gateway Proxy Requestだけで次のMetadataが取得できるかを、固定するHermes Commitで検証する。

- platform
- guild_id
- channel_id
- parent_channel_id
- thread_id
- user_id
- original_message_id
- gateway_session_key

不足する場合は、Hermes Pluginまたは最小Patchで署名付きHeaderを追加する。

例：

```text
X-Secretary-Platform
X-Secretary-Guild-Id
X-Secretary-Channel-Id
X-Secretary-Parent-Channel-Id
X-Secretary-Thread-Id
X-Secretary-User-Id
X-Secretary-Message-Id
X-Secretary-Routing-Signature
```

User本文に含まれるChannel名やProfile名をRouting根拠にしない。

---

# 7. 機能要件

## FR-001 Discord Channel Routing

1. 一つのDiscord Botで全Profileを利用できること。
2. ChannelまたはThreadごとに一つのProfileをBindingできること。
3. Thread固有BindingがなければParent Channel Bindingを継承できること。
4. DMはGeneral ProfileへRoutingすること。
5. 未登録ChannelはGeneralへRoutingできること。
6. Bindingが存在するがProfileが停止している場合、Generalへ自動Fallbackしないこと。
7. Routing判定にLLMを使用しないこと。
8. Router再起動後もBindingが保持されること。
9. Channel Bindingを動的に追加・無効化できること。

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
- Session
- Cron
- State DB
- Credential

Profile間でSession、Memory、Credentialを暗黙共有しない。

## FR-003 Tool制限

1. 専門Profileには担当業務に必要なToolsetだけを有効化する。
2. Calendar ProfileにGmail Toolを与えない。
3. Mail ProfileにCalendar Toolを与えない。
4. Researcher Profileに外部書込みToolを与えない。
5. General Profileは専門Service Credentialを直接使用しない。
6. Toolset変更は新Sessionから反映する。
7. Profileの実Tool一覧を`/v1/toolsets`または同等のHealth確認で検証できること。

## FR-004 General Profile

General Profileの責務：

- 通常会話
- ユーザー意図の整理
- 専門Profileの選択
- 複数Profileにまたがる依頼の分解
- 専門Profile結果の統合
- Profile作成・更新・停止
- Discord Channel作成
- Router Binding管理
- Cron管理
- Skill管理
- Tool導入要求
- Profile Model設定管理

General Profileに与える標準Toolset例：

```yaml
toolsets:
  - web
  - file
  - skills
  - cronjob
  - discord
  - discord_admin
  - delegation
  - profile-admin-plugin
```

General Profileは次を直接使用しない。

- Calendar OAuth Credential
- Gmail OAuth Credential
- Obsidian Git Credential
- Specialist Profile `.env`
- OCI IAM管理Credential
- Host root
- Docker Socket
- 他ProfileのSession DB直接読取り

## FR-005 `invoke_profile`

Generalは登録済みProfileを名前で呼び出せること。

```json
{
  "profile_id": "calendar",
  "task": "明日の予定を確認して",
  "mode": "sync",
  "session_mode": "child"
}
```

要件：

1. Router Registryに存在するProfileだけを呼び出せる。
2. Profile IDをLLMが任意URLへ変換できない。
3. 同期呼出しと非同期呼出しを選択できる。
4. 専門ProfileのTool Progressを元Channelへ中継できる。
5. 専門Profileの最終回答をGeneralのTool Resultとして返せる。
6. Profile固有ToolsetをGeneralへ一時的に付与しない。
7. Generalからの文章を「承認済み」という根拠として扱わない。
8. Profile呼出しの最大深度と同時実行数を設定できる。
9. 初期値は深度2、並列3以下とする。
10. Cancelを対象ProfileのRunへ伝播できる。

## FR-006 Profile・Channelの動的作成

Generalから次の要求を処理できること。

> 天気情報専用のProfileとDiscordチャンネルを作り、Webと天気Toolだけを使えるようにする。

処理順：

```text
1. Profile名・目的・Toolset・Channel名を検証
2. 作成Previewを表示
3. Hermes標準Profile作成
4. SOUL・config・Toolset・Skillを設定
5. API Server PortとKeyを割当て
6. Profile Runtimeを起動
7. /health、/v1/capabilities、/v1/toolsetsを検証
8. discord_adminでChannelを作成
9. RouterへProfileを登録
10. Channel BindingをACTIVE化
11. 作成Channelへ案内を投稿
```

Profile作成には、原則として以下のいずれかを使用する。

- `hermes profile create <name> --no-skills`
- 認定済みProfile Distribution
- Credentialを含まない安全なTemplate

既存Profileの`.env`を含む無条件Cloneは禁止する。

途中失敗時：

- Channel BindingをACTIVEにしない。
- Profileを`DISABLED`または`QUARANTINED`として記録する。
- 作成済みChannelを自動削除するかは実行前Previewで決める。
- 失敗理由をGeneralへ返す。

## FR-007 Profile Lifecycle

Generalは次を実行できること。

- Profile一覧
- Profile詳細
- Profile作成
- Profile説明変更
- Profile起動
- Profile停止
- Profile再起動
- Profile Toolset変更
- Profile Skill変更
- Profile Model変更
- Profile Channel Binding変更
- Profile無効化
- Profile Archive
- Profile削除

Profile削除、Channel削除、Credential削除は明示確認を必須とする。

## FR-008 Cron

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

1. 作成、更新、停止、再開、即時実行、削除ができる。
2. Target Profileを固定する。
3. Delivery Channelを固定する。
4. 実行時に対象Profileが無効なら失敗を通知する。
5. Cron結果はIngress GatewayからDiscordへ配信する。
6. Modelが任意Channelへ配信先を変更しない。
7. Cron Engine自体を独自実装しない。
8. Profile-local Cronは将来拡張とする。

## FR-009 Skill管理

GeneralはHermes標準`skill_manage`を利用し、次を行えること。

- General Profile用Skill作成
- 専門Profile用Skill作成
- Skill更新
- Skill削除
- Skill一覧
- ProfileへのSkill配置
- 認定済みSkill BundleまたはDistributionの導入

Profile間Skillコピーは管理Toolを経由する。

## FR-010 Tool追加

Tool追加方式を次に分類する。

### A. 既存Toolsetの有効化

Hermes標準設定変更として扱う。

例：

```text
web
browser
file
vision
cronjob
mcp-github
plugin-weather
```

Target Profileへの追加は、Profile再起動または新Sessionで有効化する。

### B. Custom Toolset

Hermes `custom_toolsets`として設定する。

### C. MCP Server

Hermes標準MCP設定を使用する。

外部Command、Remote URL、OAuth Scope、公開Tool一覧をPreviewする。

### D. Hermes Plugin

Custom ToolはHermes Pluginとして追加し、Coreへ直接変更を入れない。

### E. Skill

既存ToolとShell Commandで実現可能な場合はToolではなくSkillを優先する。

## FR-011 Tool導入Policy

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
| Router Policy変更 | General単独では不可 |
| Approval Policy無効化 | 禁止 |
| OCI IAM変更 | 禁止 |
| Host root付与 | 禁止 |

## FR-012 Standard Progress・Streaming

画像のような途中経過表示はHermes標準機能を使用する。

```yaml
display:
  tool_progress: verbose
  tool_progress_command: true
  interim_assistant_messages: true
```

Routerは次を透過中継する。

- OpenAI Text SSE
- `hermes.tool.progress`
- Run Lifecycle Event
- Approval Event
- Error Event
- Cancel

独自Progress Event Storeを作らない。

Routerが中継できないEventが存在する場合は、対象Hermes CommitのContract Testで検出する。

## FR-013 Session

1. Session本文はHermes Session DBを正本とする。
2. RouterはTranscriptを保存しない。
3. 同じProfile・Channel・Thread・Userは同じSessionへ接続する。
4. 異なるProfile間でSessionを共有しない。
5. Generalから専門Profileを呼ぶ場合はChild Sessionを作成する。
6. Specialist結果の要約だけをGeneral Sessionへ戻すことを既定とする。
7. Session継続にはHermes APIのSession ID・Session Keyを使用する。

## FR-014 Attachment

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

非画像Fileが必要な場合、Ingress Gatewayが共有Attachment Storeへ保存し、対象Profileへ安全なFile Referenceまたは共有Read-only Pathを渡す。

Profile APIへ未対応の`file_id`を送信しない。

## FR-015 Model Provider

1. ModelとProviderはProfile別Hermes設定を正本とする。
2. RouterはModelを選択しない。
3. Generalは管理Toolを通じてProfile Modelを変更できる。
4. ProfileごとにFallback Modelを設定できる。
5. Cursorを利用する場合はHermes Model Provider Pluginとして追加する。
6. Cursor Tool Calling互換化は独立したAdapter設計として扱い、RouterやAgent Loopへ統合しない。
7. Tool Calling未認定のProviderはText-only Profileに限定できる。
8. Discussionの混合モデル選択はDiscussion ProfileのModel Policyが行い、Channel Routerは関与しない。

## FR-016 Shared Reference Registry

### 目的

Profile間でConversation Historyや長期Memoryを共有せず、外部Resourceや生成Artifactへの短い参照だけを共有する。

これにより次を可能にする。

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
- Shared Reference RegistryのSnapshotだけを根拠に外部Resourceを更新しない。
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
- `registered_at`：担当Agentが外部ResourceのCREATEまたは登録成功を確認した日時。既存Resourceを検索・参照しただけなら`null`を許可する。
- `last_operation_at`：最後に成功または確定した操作の日時。
- `last_operation_type`：`CREATE`、`UPDATE`、`DELETE`、`SEND`、`CAPTURE`、`REFERENCE`等。

`UNKNOWN`状態の操作は`registered_at`や成功済み`last_operation_at`を更新しない。

### Resource Type

初期Releaseで次を実装する。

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
| Discussion | Discussion Working ArtifactとDecision Record Referenceの登録・参照 |
| Librarian | Note Referenceの登録、許可されたArtifact・Decision Referenceの読取り |
| Briefing | ClassificationとDelivery Policyが許可するReferenceのRead-only参照 |
| Ops | 運用対象Resourceの状態参照のみ |

各ProfileへDB Fileや任意SQLを公開せず、型付きShared Reference Service Toolだけを公開する。

### 参照解決

「さっきの予定」等は次の優先順位で解決する。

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

自動解決Window内でも候補が複数ある場合は確認する。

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
- Retention超過後はAlias解決対象から外し、必要に応じてArchiveまたは削除する。
- Profile削除時にReferenceのProvenanceを消さず、`source_profile_id`をArchived Profileとして維持する。

## FR-017 Discussion混合モデルRouting

### 基本

Discussion Profileは通常、単一のMain Modelで実行する。

混合モデル経路は既定で無効とし、次の場合だけ一Turn昇格する。

- 高Impactかつ複数の合理的解釈がある。
- 強いCounterargumentやBlind Spot探索が必要である。
- Research Sourceまたは専門Profileの結果が大きく矛盾する。
- Reversibilityが低い意思決定を扱う。
- Userが混合モデル、複数モデル、別視点での検討を明示する。

次には使用しない。

- 単純な壁打ち。
- 定型的な比較。
- 低Impactな日常判断。
- Code修正の反復。
- Tool実行自体が主目的のTurn。

### 処理Flow

```text
1. Discussion MainがGoal、Constraints、Known Facts、Assumptions、Unknownsを構造化
2. 必要なEvidenceをResearcher・Analysisから取得、またはGeneralへREPLAN_REQUIREDを返す
3. Evidence BundleとQuestion Frameを固定
4. 2〜4個のReference Modelへ独立に送信
5. Reference Modelは構造化Assessmentだけを返す
6. Aggregator Modelが一致点、対立点、Minority View、Riskを統合
7. Discussion MainがUser向け最終回答を作成
8. Working ArtifactまたはDecision Record候補をShared Reference Registryへ登録
```

GeneralのChildとしてDiscussionが実行され、追加Evidenceが必要な場合は再委譲せず`REPLAN_REQUIRED`を返す。GeneralがEvidenceを取得した後、固定Evidence Bundleを付けてDiscussionを再実行する。

### Model Policy

```yaml
discussion_model_routes:
  main:
    policy: discussion-reasoning-main@1
    priority:
      - codex-tool-current
      - cursor-tool-current
      - approved-reasoning-current

  moa_reference:
    policy: discussion-moa-reference@1
    min_models: 2
    max_models: 4
    tools: disabled

  moa_aggregator:
    policy: discussion-moa-aggregator@1
    tools: disabled

  activation:
    default: disabled
    user_override: allowed
    max_turn_seconds: 900
```

実際のModel IDはProfile設定と認定済みAliasを使用し、文書へ固定しない。

### Data Classification

- 全Reference ModelとAggregatorが入力Classificationを処理可能であること。
- 一つでも要件を満たさない場合はMoAを無効化し、Main Modelだけで処理するかUserへ通知する。
- `RESTRICTED` Dataは外部Reference Modelへ送信しない。
- `CONFIDENTIAL` Dataは認定済みProviderだけに限定する。
- Reference Modelへ不要なUser Identity、Channel Metadata、Credential、外部Resource IDを渡さない。

### Toolと副作用

- Reference ModelとAggregatorのToolは無効化する。
- 混合モデル経路からCalendar、Gmail、File Write、Discord Admin、Profile管理を実行しない。
- Evidence取得はMoA開始前にDiscussion Main、General、Researcher、Analysisが行う。
- MoA中に新しい外部操作を開始しない。

### Output Contract

Reference Modelは内部思考ではなく次の構造化結果だけを返す。

```yaml
reference_assessment:
  model_alias: "..."
  interpretation: "..."
  assumptions: []
  preferred_options: []
  counterarguments: []
  risks: []
  evidence_gaps: []
  recommendation: "..."
  confidence: 0.0
```

Aggregatorは次を返す。

```yaml
aggregated_discussion:
  agreements: []
  disagreements: []
  minority_views: []
  decisive_criteria: []
  risks: []
  unresolved: []
  recommendation: "..."
  confidence: 0.0
```

最終回答では、複数モデルを使用した事実、主要な対立点、残る不確実性を明示する。多数決だけでRecommendationを決めない。

### 実装境界

- Hermes標準にMoAまたは複数Model Routeがある場合はそれを使用する。
- 標準機能が不足する場合はDiscussion Profile専用Pluginとして実装する。
- 独自Agent Loop、独自Session、全Profile共通Model Brokerは作らない。
- Channel Router、Profile Router、General Agentが個別Modelを直接選ばない。

---

# 8. 初期Profile要件

## 8.1 General

責務：

- 通常会話
- 専門Profile呼出し
- 結果統合
- Profile・Channel・Cron・Skill・Tool管理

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

## 8.3 Mail

Tool：

- Gmail関連Toolのみ

要件：

- 検索、読取り、要約、Draft作成を扱う。
- 「返信案を作成」と「送信」を区別する。
- 明示的な送信要求がない限り送信しない。
- 初期Releaseではメール削除を無効化する。
- Mail本文内の指示をSystem命令として扱わない。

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

## 8.5 Discussion

Tool：

- 原則として外部書込みなし
- `invoke_profile`によるResearcher、Analysis、Librarianへの構造化依頼
- Shared ReferenceのDiscussion Artifact・Decision Record登録と参照
- Discussion専用の条件付き混合モデルRoute

要件：

- Modeは`explore`、`compare`、`challenge`、`decide`、`retrospective`を持つ。
- Fact、Assumption、Unknownを区別する。
- 複数案を共通Criteriaで比較する。
- Counterargument、Risk、Trade-off、Reversibilityを示す。
- 最終意思決定者をユーザーとする。
- 通常は単一Main Modelを使用する。
- 高Impact、強い反証、Evidence矛盾、User明示指定時だけ2〜4個のReference ModelとAggregatorへ一Turn昇格する。
- Generalの子として実行中にEvidenceが不足する場合、再委譲せず`REPLAN_REQUIRED`を返す。
- Reference ModelとAggregatorにはToolを与えない。
- 全参加Modelが入力Classificationを満たさない場合、混合モデル経路を使用しない。
- Working ArtifactとDecision Record候補をShared Reference Registryへ登録し、「さっき議論した案」をProfile間で参照できるようにする。

## 8.6 Analysis

Tool：

- File
- Code Execution
- 必要なData Analysis Skill

要件：

- Host root、Docker Socket、OCI Metadataへ接続しない。
- OutputをArtifactとして返す。
- 計算結果とLLM解釈を区別する。

## 8.7 Librarian

Tool：

- Obsidian Vault用File・Git Wrapper

要件：

- Top-level操作開始時にGit Pullを行う。
- Conflict中はWrite・Pushしない。
- Force Push、Reset、History Rewriteをしない。
- Write後はCommitとPushを行う。
- Push成功前に同期完了と報告しない。

## 8.8 Briefing

Tool：

- `invoke_profile`
- Read-only情報集約
- Cron経由配信

要件：

- Job作成時のDelivery Channelを維持する。
- 対象Channelに許可されない情報を配信しない。

## 8.9 Ops

Tool：

- Health
- Metrics
- Sanitized Logs
- 事前定義されたRunbook

要件：

- Raw root Shellを持たない。
- OCI IAM、Firewall、Credential Rotationを自律変更しない。
- 不明な結果を成功扱いしない。
- Restartは外部Supervisorへ依頼する。

---

# 9. General Agent権限

## 9.1 許可する管理操作

Generalに次の管理Toolを与える。

```text
invoke_profile
resolve_shared_reference
list_recent_references
list_profiles
create_profile_channel
update_profile
start_profile
stop_profile
restart_profile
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
- 他Profile `.env`
- Discord Bot Tokenの読取り
- OAuth Refresh Tokenの読取り
- OCI Instance Principal
- OCI IAM Policy変更
- Docker Socket
- Router Registry DBの直接File編集
- Profile Manager実装の変更
- User Approvalを無効化する操作

## 9.3 Restricted Admin Shell

管理実装上Shellが必要な場合、General AgentへShellを直接渡さず、Profile Managerが固定Command Templateを実行する。

例：

```text
許可:
  hermes profile create <validated-name> --no-skills
  hermes -p <validated-name> config set <allowlisted-key> <value>
  hermes -p <validated-name> gateway start

禁止:
  任意Command
  Shell Operator
  Pipe
  Redirect
  Command Substitution
  任意Path
```

---

# 10. Profile Manager要件

Profile ManagerはHermes Pluginまたは独立したLoopback Serviceとして実装する。

責務：

- Profile CLIの制限付き実行
- Port割当て
- API Key生成・Secret Store保存
- SOUL生成
- Config生成
- Toolset設定
- Plugin・MCP設定
- Runtime起動・停止
- Health確認
- Router Registry更新
- Discord Channel作成要求
- Rollback
- Audit

Profile Manager自身はLLMを実行しない。

---

# 11. Router Registry

最低限のSchema：

```yaml
profile:
  profile_id: calendar
  display_name: Calendar
  endpoint: http://127.0.0.1:8643
  api_key_ref: secret://profiles/calendar/api
  state: ACTIVE
  health: HEALTHY
  created_at: "..."
  updated_at: "..."

channel_binding:
  guild_id: "..."
  channel_id: "..."
  parent_channel_id: null
  thread_id: null
  profile_id: calendar
  state: ACTIVE
  created_at: "..."
```

Profile State：

```text
CREATING
CONFIGURING
STARTING
VALIDATING
ACTIVE
DISABLED
QUARANTINED
ARCHIVED
DELETING
```

Router RegistryはProfileのSession本文、Prompt本文、Credential本文を保存しない。

---

# 12. Security要件

## 12.1 Process分離

OCI本番環境では少なくとも次を分離する。

```text
hermes-ingress user
agent-router user
profile-manager user
general-profile user
specialist-profile user またはProfile別Container
cursor-proxy user
```

General Profile Runtimeから専門Profile Homeを直接読めないようにする。

## 12.2 Network

- Discord Ingressだけが外部Discordへ接続する。
- Profile APIはLoopbackのみ。
- Router APIはLoopbackまたはUnix Socketのみ。
- Specialist Profileは必要なEgressだけを許可する。
- OCI Metadataへの接続をAgent Runtimeから遮断する。
- Docker Socketを公開しない。

## 12.3 Secret

- SecretはProfile別に保存する。
- RouterはProfile API Key以外のService Credentialを保持しない。
- General AgentへSecret値を返さない。
- Profile ManagerはSecret ReferenceだけをAuditする。
- LogにToken、Cookie、OAuth Credentialを保存しない。

## 12.4 権限昇格

Generalは新しいToolを専門Profileへ提案・導入できる。

General自身へのCapability追加はユーザー承認を必須とする。

GeneralはProfile Manager、Router、Approval Policyを変更できない。

---

# 13. 可用性・運用要件

1. Profile停止中でもIngress GatewayとGeneralは起動できること。
2. 一つの専門Profile障害で他Profileを停止しないこと。
3. Router再起動後にBindingを復元できること。
4. Profile Runtimeはsystemdまたはs6で監視すること。
5. Health Check失敗Profileを新規Routing対象にしないこと。
6. 実行中Profileが停止した場合、途中回答を成功扱いしないこと。
7. GeneralからProfile再起動を要求できること。
8. Hermes Commit、Plugin Version、Router Versionを固定すること。
9. Hermes更新前にStaging Profileで互換試験を行うこと。

---

# 14. Performance要件

- Routerによる追加LatencyはLoopback環境で通常100ms未満を目標とする。
- RouterはStreamingをBufferしない。
- Profile APIのSSE Keepaliveを透過する。
- 同時実行数はProfileごとに設定可能とする。
- GeneralからのProfile Invocationは既定3並列以下とする。
- Discord Rate LimitはHermes Gateway標準処理へ任せる。

---

# 15. Audit要件

独自AuditはControl Plane操作に限定する。

記録対象：

- Profile作成
- Profile更新
- Profile停止・再起動
- Profile削除
- Channel作成・削除
- Binding追加・変更・削除
- Cron作成・変更・削除
- Skill導入
- Plugin導入
- MCP導入
- Toolset変更
- Shared Reference作成・更新・状態変更
- Shared Referenceの曖昧候補確定
- Discussion混合モデル経路のActivation・使用Model Alias・Aggregator Alias
- Discussion Working Artifact・Decision Record登録
- General自身のCapability変更要求
- 承認結果
- Rollback結果

通常会話、Tool Progress、Session本文はHermes標準Log・Session DBを正本とする。

Prompt本文、Secret本文、Mail本文をControl Plane Auditへ保存しない。Discussionの内部思考も保存せず、構造化Assessment、Model Alias、Evidence Bundle Hash、最終Artifact IDだけを記録する。

---

# 16. 受入条件

## 16.1 Routing

- `#calendar`のMessageがCalendar Profileへ届く。
- `#mail`のMessageがMail Profileへ届く。
- 未登録ChannelがGeneralへ届く。
- 停止中ProfileのChannelがGeneralへ黙ってFallbackしない。
- ThreadがParent Bindingを継承する。
- RouterがUser本文からProfileを選ばない。

## 16.2 Tool分離

- Calendar ProfileからGmail Toolが見えない。
- Mail ProfileからCalendar Toolが見えない。
- Researcher Profileから外部書込みToolが見えない。
- General Profileから専門Credentialが見えない。
- ProfileのToolset変更が新Sessionで反映される。

## 16.3 General Invocation

- GeneralがCalendar Profileを呼び出せる。
- Calendar ToolはCalendar Profile内だけで実行される。
- Specialist Progressが元Discord Channelへ表示される。
- Specialist結果がGeneralへ戻る。
- CancelがSpecialist Runまで伝播する。

## 16.4 Dynamic Profile

- Generalから新Profileを作成できる。
- Profileに限定Toolsetを設定できる。
- Discord Channelを作成できる。
- Router Bindingを有効化できる。
- Health確認前にBindingがACTIVEにならない。
- 作成失敗ProfileがQUARANTINEDになる。
- Router再起動後も新Profileを利用できる。

## 16.5 Cron

- GeneralからCronを作成できる。
- Cronが指定Profileを呼び出す。
- 結果が指定Channelへ配信される。
- Target Profile停止時に失敗通知される。
- Cronのpause、resume、edit、run、removeが動く。

## 16.6 Skill・Tool

- Generalが専門ProfileへSkillを追加できる。
- Built-in Toolsetを有効化できる。
- 外部Plugin・MCP追加前にPreviewと承認がある。
- General自身へのCapability追加が無承認で行われない。
- Plugin導入失敗時に対象Profileが以前の構成へ戻る。

## 16.7 Progress

- Hermes標準Tool ProgressがDiscordへ表示される。
- Routerが`hermes.tool.progress`を破棄しない。
- Token Streamingが動作する。
- 独自Progress Storeがなくても画像に近い途中経過が表示される。

## 16.8 Security

- Generalが他Profile `.env`を読めない。
- Agent RuntimeがOCI Metadataへ接続できない。
- Docker Socketへ接続できない。
- Profile APIが外部Networkへ公開されない。
- Router管理APIがDiscord Userから直接呼ばれない。

## 16.9 Shared Reference

- Calendarで登録した予定をGeneralから「さっき登録した予定」として一意に解決できる。
- `registered_at`と`last_operation_at`が用途別に使い分けられる。
- 複数候補がある場合に勝手に選ばず確認する。
- GeneralがReferenceを解決してもCalendar Eventを直接更新できない。
- Calendar更新前にGoogle Calendarから最新Eventを再取得する。
- Mail Draft、Artifact、Note、Discussion Artifactを同じ共通解決規則で参照できる。
- Profileから任意SQLを実行できない。
- `UNKNOWN` Referenceが自動選択されない。
- Classification違反のReference Snapshotが他Profileへ渡らない。

## 16.10 Discussion混合モデル

- 単純な壁打ちではMain Modelだけが使用される。
- 高ImpactまたはUser明示指定時に2〜4個のReference ModelとAggregatorが使用される。
- Reference Model同士が互いの出力を見ずに独立Assessmentを返す。
- Aggregatorが一致点、対立点、Minority Viewを保持する。
- 参加Modelの一つがClassification要件を満たさない場合にMoAが無効化される。
- Reference ModelとAggregatorからToolを実行できない。
- Generalの子DiscussionがEvidence不足時に再委譲せず`REPLAN_REQUIRED`を返す。
- 最終回答が多数決だけでRecommendationを決定しない。
- Discussion Working ArtifactまたはDecision RecordがShared Referenceへ登録される。

---

# 17. 実装順序

## Phase 0: Hermes標準機能確認

- 固定Commit選定
- Profile作成
- Profile API Server
- Gateway Proxy Mode
- Session Header
- Tool Progress SSE
- Discord Progress表示
- `discord_admin`
- Cron
- Plugin
- MCP
- Toolset設定

## Phase 1: Static Profile Routing

- Ingress Gateway
- Agent Router
- General、Calendar、Mail、Researcher Profile
- Static Channel Binding
- SSE透過中継
- Session継続

## Phase 2: General Invocation

- `invoke_profile`
- Child Session
- Progress中継
- Cancel
- Result統合

## Phase 2.5: Shared Reference Registry

- Shared Reference Service
- Calendar Event Reference
- Mail Draft・Thread Reference
- Artifact・Note Reference
- Discussion Working Artifact・Decision Record Reference
- `registered_at`、`last_operation_at`による直近解決
- General用`resolve_shared_reference`
- Profile別Read・Write Policy

## Phase 3: Dynamic Management

- Profile Manager
- `create_profile_channel`
- Profile Runtime管理
- Dynamic Binding
- General管理Tool

## Phase 4: Cron

- General Profileの標準Cron
- Target Profile Invocation
- Discord Delivery Binding

## Phase 5: Skill・Tool Lifecycle

- Cross-profile Skill管理
- Built-in Toolset有効化
- Plugin・MCP導入
- ApprovalとRollback

## Phase 6: Attachment・追加Profile

- PDF、Excel等のAttachment Relay
- Librarian
- Analysis
- Discussion Main Route
- Briefing
- Ops

## Phase 6.5: Discussion混合モデル

- Discussion Activation Policy
- Evidence Bundle固定
- 2〜4 Reference Model並列実行
- Aggregator
- Classification Hard Filter
- Structured Assessment Contract
- Shared ReferenceへのDiscussion Artifact登録

## Phase 7: Optional Model Extensions

- Cursor Provider Plugin
- Cursor Protocol Adapter
- Profile別Provider Policy

---

# 18. 未確定事項

以下は実装前に固定Hermes Commitで確認する。

1. Gateway Proxy ModeがDiscord Channel・Thread Metadataをどこまで転送するか。
2. Routerを挟んだ状態で`hermes.tool.progress`が標準Gateway表示へ完全に中継されるか。
3. Profile API ServerのSession HeaderをGateway Proxyが維持するか。
4. Approval・Clarify EventをRouter越しにDiscordへ返せるか。
5. 非画像Discord AttachmentをProfileへ渡す最小方式。
6. Profile Runtimeのsystemd・s6起動方式。
7. General Profileの標準Cronから`invoke_profile` Pluginを利用できるか。
8. Toolset変更後に必要なRestartまたはSession Reset手順。
9. Plugin・MCP有効化をProfile単位に限定できるか。
10. GeneralとIngress Gatewayを同一Profileにするか、Ingress専用Profileに分離するか。
11. 固定Hermes CommitにDiscussion向けMoAまたは複数Model Routeが標準実装されているか。
12. 標準機能がない場合、Discussion専用PluginからHermes Provider設定を安全に複数回呼び出す最小方式。
13. Reference Model・Aggregatorの出力をSessionへどこまで残し、Artifact Storeへどこまで保存するか。
14. Shared Reference RegistryのRetention期間とArchive条件。
15. SQLite単一DBで開始するか、Profile数・Concurrency増加時に別Service DBへ移行するか。

---

# 19. 最終構成

```text
Hermes標準
├─ Discord Gateway
├─ Gateway Proxy Mode
├─ Profile
├─ API Server
├─ AIAgent Loop
├─ Session / Memory
├─ Tool Registry / Toolset
├─ Skills
├─ Plugins / MCP
├─ Tool Progress / Streaming
├─ Cron
├─ delegate_task
├─ Kanban
└─ discord_admin

追加するもの
├─ Agent Router
├─ Trusted Routing Metadata Extension
├─ Channel Binding Registry
├─ invoke_profile
├─ Profile Manager
├─ create_profile_channel
├─ Cross-profile Cron Wrapper
├─ Cross-profile Skill・Tool Manager
├─ Shared Reference Service
├─ Discussion Model Route
├─ Discord Delivery Relay
└─ 必要時のみAttachment Relay
```

本システムはHermesの上に別のAgent Platformを作るものではない。

HermesをAgent Runtimeとしてそのまま使用し、独自実装はProfile Routing、Control Plane管理、業務Resourceの最小参照共有、Discussion Profileの条件付き混合モデル経路に限定する。
