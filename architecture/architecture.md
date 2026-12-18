# 全体アーキテクチャ v3.0

## 文書境界

本設計は Hermes 0.22.4（release `2026.9.24`、commit `4d04303818b61bf3aa09278af48356315515965b`）を実行正本とする。oci-hermes は Policy / Governance / Approval / Domain tools / Cross-Bot Resource Identity / Audit / Security の層であり、Hermes の Agent Loop、session、memory、Bot Chat、delegation、Kanban、Cron、Gateway、peer を再実装しない。

## 実行トポロジ

```mermaid
flowchart LR
    U["User\nDiscord / Desktop"] --> G["Hermes Multiplex Gateway\nroute + profile isolation"]
    G -->|General channel| RL["Router layer\npost_gateway_admission + Jev"]
    RL -->|"handled: sticky current specialist\nofficial CLI → Bot Chat"| SP["Specialist Bots\nCalendar / Mail / Researcher / ..."]
    RL -->|"handled: durable"| W["Worker Bot\nHermes Profile"]
    RL -->|"fallback / ops / bot_admin"| GE["General Bot\n不明 / 複数領域"]
    SP -.->|"CLI result (handled path)"| RJ["Router job\nPersona → hermes send"]
    RJ -->|same General channel / thread| U
    G -->|static profile routes| SP
    SP -->|gateway output| PN["Persona\ntransform_llm_output / persona_render"]
    GE -->|gateway output| PN
    GE -->|persistent specialist| MS["message_specialist\noci-hermes policy bridge"]
    MS -->|official CLI → Bot Chat| SP
    GE -->|short fresh-context| DT["delegate_task\nHermes native"]
    GE -->|long / deps / restart / review| W
    W --> K["Hermes Kanban\n~/.hermes/kanban.db"]
    Cron["Hermes Cron"] --> B["Briefing"]
    B -->|persona_render| PN
    P["Policy / Governance / Approval\noci-hermes"] -. validates .-> G
    P -. capability inventory .-> SP
```

### 通信クラス

| Class | 用途 | 正本となる機構 |
|---|---|---|
| A | Calendar、Mail など persistent specialist | Desktop は Hermes native Bot Chat、Discord は `message_specialist` bridge |
| B | 短い fresh-context の独立作業 | Hermes `delegate_task`。`discussion_moa` には使わない |
| C | 依存、再起動、レビュー、human approval を含む durable work | Worker Profile + Hermes Kanban |
| D | machine/gateway 境界 | `hermes peer`。同一 OCI の Profile RPC には使わない |

Discord specialist bridge は補助経路であり、新しい agent runtime ではない。bridge は target validation、caller/target policy、official CLI delivery、timeout/cancel、最小結果、audit metadata だけを担当する。Persistent target は必ず title `Bot Chat` の canonical session を使う。

## Hermes と oci-hermes の境界

| 領域 | Hermes 0.22.4 | oci-hermes |
|---|---|---|
| Agent execution | Agent Loop、Bot Mode、Bot Chat | 実行を作らず policy を検証 |
| Profile | Profile = Bot、SOUL、session、memory、`.env` | role、capability ceiling、caller/target policy |
| Tools | toolsets、skills、MCP、profile inventory | allow/deny、source/egress/secret approval |
| Delegation | `delegate_task` | caller、classification、budget、監査 |
| Durable work | Worker Profile、Kanban | routing、approval、recovery policy |
| Scheduling | Hermes cron | target、delivery、classification policy |
| Gateway | Multiplex routes、peer、session state | route generation、drift detection、fail-closed |
| State | Hermes session/state.db | **state.db は書かない**。観測と restart verification のみ |
| Domain | 外部 API の Profile tools | Calendar/Mail approval、再取得、Cross-Bot identity |

## Profile と routing

Profiles は Hermes-native Bots として次を用意する。

```text
general, worker, calendar, mail, researcher,
analysis, librarian, ops, discussion, discussion_moa, briefing
```

Router 層と Persona は Hermes の Profile ではない。`router` は `policy/callers.yml` に登録した Hermes の Bot ではない呼び出し元で、対象 Profile の `allowed_initiators` に書かれる。Persona は `config/models.yml` の `service_models.persona` にあるモデル設定と、`services/persona/` の SOUL.md とスキルで構成する。どちらも `~/.hermes/profiles/` には生成しない。

- General チャンネルの投稿は、先に Router 層が振り分ける（次節）。General は担当が不明な依頼と、複数領域にまたがる依頼を扱う。
- 軽い質問と policy で許可された一般作業は General が処理する。
- 一つの persistent specialist への依頼は Calendar/Mail の Bot Chat continuity を壊さない `message_specialist` に送る。
- 短く独立した並列作業は `delegate_task` に送る。
- 依存関係、長時間、restart、review、human approval、複数 specialist の協調は Worker + Kanban に送る。
- `discussion_moa` は `discussion` からの native MoA 境界だけを受け、外部 tool、業務 credential、再帰 delegation、shared-reference write、Discord binding を持たない。

Route は Hermes Multiplex Gateway の標準 specificity（thread、channel、guild、default）を使う。route が missing、disabled、unhealthy、hash drift の場合は General へ暗黙 fallback せず fail-closed とする。

## Router 層（Jev）

Hermes 0.22.4 の `post_gateway_admission` は `{"action": "handled"}` で投稿を消費するか、何も返さず General の通常処理に任せるかのどちらかだけができる。Profile はフックより前に静的 route で決まるため、Hermes の機構では別 Profile へ振り替えられない（Hermes issue #72942 の route action が入れば置き換える）。Router 層はこの制約の中で、判定、呼び出し、投稿の3つだけを行う。session と memory は Hermes が持つ。

1. Hermes 0.22.4 は `post_gateway_admission` を、認可、Bot の受け入れ、pause、clarify の割り込み、実行中 session の lane、slash command の処理がすべて済んだあと、承認済みの投稿ごとに一度だけ呼ぶ。再起動後の replay では再発火しない。そのため `secretary_router` に独自の認可、Bot、pause、slash command の判定はなく、`source.profile` が `general` で本文が空でない投稿だけを扱う。
2. `router_layer` が TypeSafe AI の Jev（`jev-latest`）で `config/router.yml` の候補から担当を選ぶ。同じスレッドの会話スナップショット（次節の transcript から決定的に作る、ユーザーと Assistant の直近ターン）を `Recent conversation:` として、現在の投稿を `Current user request:` として分けて判定に渡す。現在の投稿はスナップショットに入れない。`history_messages` は使われなくなった旧設定で、読み込みだけ残す。Jev の choice の確率は候補全体で合計がほぼ 1 になる一つの分布として扱う。有限で 0〜1、既知の候補だけ、合計が 1 から 0.02 以内でなければ不正な応答とする。
3. 担当は Hermes の session（platform, chat_id, session_key）ごとに固定する（sticky routing、次節）。General チャンネルから作られたスレッドは、Hermes の Profile route が `parent_chat_id` で親チャンネルの route に一致するため（`gateway/profile_routing.py`）、スレッド内でも General として Router を通る。参加者ごとの分離は Hermes の `session_key` がそのまま決める。General も担当の一つとして扱う。General が担当なら dispatch せず、Hermes の通常処理に任せる。
4. 担当が専門 Profile なら、`router` が対象へ CONFIDENTIAL で送れることを policy で確かめてから handled を返す。送れない対象では handled を返さない。固定中の担当が policy で拒否されたら、スレッドの担当を未決定に戻して General が処理する。`ops` と `bot_admin` は上限が INTERNAL のため候補に含めず、General 経由で扱う。
5. handled にした投稿は、上限付きの待ち行列からフック外のワーカーが処理する。公式 CLI で対象の Bot Chat へ送り、結果を Persona で整形し、`hermes send` で同じチャンネルとスレッドへ投稿する。失敗しても General へは差し戻さない。重複実行を避けるため、失敗は事実だけの通知として投稿する。投稿の失敗は1回だけ再試行する。
6. ログには理由コード、対象、切り替えの有無、handoff の有無、status、所要時間だけを出し、本文と例外メッセージは出さない。

### Sticky routing

```text
Discord General Thread
       ↓
sticky Router  (current_target: None | general | specialist)
       ↓
current specialist（同じ Profile の canonical Bot Chat を継続）
```

| 状態 | 条件 | 結果 |
|---|---|---|
| 担当なし | 最上位 ≥ `initial_threshold`（0.6） | 最上位を担当にする |
| 担当なし | 最上位 < `initial_threshold` | General を担当にする |
| 担当あり | 最上位 = 現在の担当 | 維持 |
| 担当あり | 別の候補 ≥ `switch_threshold`（0.8） | 切り替える |
| 担当あり | `domain_change` ≥ `domain_change_threshold`（0.8）かつ別の候補 ≥ `domain_change_target_threshold`（0.6） | 切り替える |
| 担当あり | それ以外 | 維持 |
| 担当あり | Jev の失敗・タイムアウト・busy・不正な応答 | 維持 |
| 担当なし | Jev の失敗・タイムアウト・busy・不正な応答 | General が処理し、担当は未決定のまま |

`domain_change` は、担当があるときだけ choice と同じ System One リクエストに追加する noul 質問（`domain_change_instructions`）の答えである。`current_target` は noul の instructions にだけ入れ、「現在の担当」のような行として choice の state には入れない。state に現れる Profile 名は、会話スナップショットの `ASSISTANT via <profile>:` という出所の見出しだけである。確率は一つの分布なので、0.8 の候補は現在の担当を上回っており、差の判定は置かない。閾値は `config/router.yml` で変える。旧キー `threshold` は `initial_threshold` として読む。

### 会話スナップショット、Agent switch と handoff

```text
transcript（スレッドごとの上限付きバッファ）
       ↓
会話スナップショット（決定的、現在の投稿を含まない）
       ├→ Jev の routing context
       └→ 担当が変わるときの handoff（conversation_hint）
```

- スレッドの短期の会話は `transcript` 一つで持つ。ユーザーの投稿、専門 Profile の応答、General の応答を時系列で並べる。Jev 専用のユーザー投稿だけの履歴は持たない。
- フックは投稿を記録する前に、`transcript` からスナップショットを一度だけ作る。Jev はそれで判定し、担当が変わればその同じスナップショットに `Origin:` 行を付けて handoff にする。判定中に届いた応答は、このターンの handoff には入らない。
- handoff は担当が変わるターンだけ作る。同じ担当が続く間は送らず、その Profile の Bot Chat の継続性に任せる。
- スナップショットはスレッドの直近のターンを決定的に切り出したもので、LLM の要約は使わない。新しい順に `USER:` と `ASSISTANT via <profile>:` を採り、`handoff_max_messages`（6）件または `handoff_max_chars`（6000）字を超える古いターンから落とす。現在の依頼はスナップショットに入れず、本文として送る。
- 専門 Profile の応答も入る。フック時点で応答の枠を予約し、ワーカーが応答を受け取った時点で埋める。応答が届く前に次の投稿が来ても、ターンの順序は崩れない。まだ埋まっていない枠はスナップショットに出さない。
- General の応答も入る。General に任せるターン（General の選択、専門 Profile から General への handoff、policy 拒否、フックの例外）では、General が受け取る本文を添えて応答の枠を予約する。Hermes の `post_llm_call`（`agent/turn_finalizer.py` の `_apply_output_hooks`）は tool loop の後、`transform_llm_output` の後にターンごとに一度、最終応答を `assistant_response` として渡す。このフックには chat や thread の ID がないため、`user_message` が予約した本文と一致する（または gateway の前置きの中に含まれる）枠を探す。一致する枠が一つのスレッドだけにあるときに限り、そのスレッドで最も新しい枠を埋める。複数のスレッドが同じ本文を待っていれば記録しない。保存するのはユーザー向けの最終応答だけで、system prompt、tool、推論、中間の tool 呼び出しは保存しない。空の応答と `[SILENT]` は送信されないため記録しない。`post_llm_call` は配送の完了通知ではない。中断したターンでは発火しない。処理中に届いた後続の投稿は `post_gateway_admission` を通らずに結合されることがあり（Hermes issue #125923）、その場合は記録されないか、結合後の最も新しい枠だけが埋まる。
- 出所は `Origin: Discord General thread <opaque-id>` と書く。opaque-id は (platform, chat_id, session_key) のハッシュで、Discord の生 ID はモデルへ渡さない。
- 専門 Profile から General へ戻るときは、Hermes の `pre_llm_call` が返す `context` で同じ形の handoff をそのターンのユーザー投稿に一度だけ付ける。routed のターンは `handled` で General を通らなかったため、General の session に残っていないからである。

### Prompt cache

handoff は `SpecialistMessenger` が新しいユーザーターンの本文（`--query-file`）の中だけに置く。

```text
Stable System Prompt / Stable Tools / Existing Bot Chat history
-----------------------------------------------------------------
[conversation_hint]
Origin: Discord General thread <opaque-id>
USER: ...
ASSISTANT via researcher: ...
[/conversation_hint]
Current user request:
<message>
```

System Prompt、Tool の一覧と順序、MCP、Skill、Profile の Toolset、model/provider の設定、CLI の引数は、handoff の有無で変わらない。各 Profile の System + Tools + Bot Chat history が安定した cache の単位として残り、同じ担当が続く間は現在の依頼だけが末尾に足される。handoff 内に `[conversation_hint]` の区切りが現れても、ブロックを閉じないよう無害化する。

### 文脈の持ち主

| 要素 | 役割 |
|---|---|
| Hermes Session / Bot Chat | 正本の会話状態 |
| Routing State | スレッドごとの軽い担当メタデータ（`current_target`、ターン数、最後に切り替えたターン） |
| Handoff | 切り替え時だけ送る上限付きの受け渡し文脈 |
| Shared Reference Registry | Cross-Bot Resource Identity 専用。会話履歴は保存しない |

Routing State と transcript（Jev の判定と handoff に使う直近ターン）は、Router プロセスのメモリに置く（最大 512 スレッド、古いものから忘れる）。Hermes 0.22.4 には、このフックから安全に書ける session metadata の公開 API がない。`hermes send` は投稿を General の session へ mirror しない。`gateway.mirror.mirror_to_session` は state.db の SQLite へ直接書く内部関数である。このため Hermes の state.db には書かない。代わりに Routing State（担当メタデータだけ。本文は含めない）を Router 専用の SQLite `$HERMES_HOME/secretary_router/state.db`（`SECRETARY_ROUTER_STATE_DB` で変更可、gateway ユーザー所有）へ書き込み、再起動後も `state_ttl_seconds`（既定 7 日、最大 4096 スレッド）の間は担当の固定を復元する。読めない・スキーマが違うファイルは `state.db.corrupt-<ts>` へ退避して作り直す。ファイルを消すと全スレッドの担当がリセットされる。handoff 用の直近ターンは再起動で消える。`HERMES_HOME` が無い・DB が使えない場合はプロセス内だけで保持する。

## Persona

`service_models.persona` のモデル（`opencodex-gemini-flash@1`、OpenCodex の Responses API）が、`services/persona/` の SOUL.md と `japanese-tech-writing` スキルに従ってユーザー向けの応答を整形する。

- `transform_llm_output` フックは `platform == "gateway"` のターンだけを書き換える。Bot 間の `cli`、`subagent`、`cron`、`api_server` のターンは書き換えない。
- Router 層の handled 経路と Briefing の定時配信は、同じ整形処理を明示的に呼ぶ（`persona_render`）。
- 書き換え後の文は、日付、時刻、インラインコード、URL、コードフェンス、数値の多重集合、否定・失敗を表す語が原文と一致し、原文にない成功・承認を表す語が増えていない場合だけ採用する。どれかが崩れたら原文を送る。
- `RESTRICTED` の区分表示を含む本文はモデルへ送らない。モデルの失敗、空の出力、設定の不備でも原文を送る。

## Persistent specialist bridge

Desktop の Bot Chat では Hermes native `message_agent` が canonical path である。Discord General session は Bot Chat ではないため、Discord から Calendar/Mail に送る場合だけ `message_specialist` が次の official CLI を実行する。

```text
hermes -p TARGET chat --in ~ -c "Bot Chat" --create-if-missing -Q --query-file FILE
```

bridge は `HERMES_HOME`、`HERMES_BIN`、timeout、policy の `allowed_initiators` / `allowed_targets` を使用する。URL、API key、任意 command、state DB path は入力として受け付けない。bridge は state.db を書かず、agent loop を spawn せず、本文を独自 DB に保存しない。

## Policy control plane

Canonical policy は次のファイル群であり、Hermes の runtime loader と混同しない。

```text
policy/profiles.yml
policy/permissions.yml
policy/capability-expectations.yml
policy/governance.yml
```

Apply は次の順序で行う。

```text
validate schema
  -> cross-reference and capability validation
  -> security / least-privilege checks
  -> render Hermes profile and route config
  -> preview and approval
  -> write temporary files
  -> preflight and runtime inventory
  -> atomic rename
  -> reload Hermes Gateway
  -> E2E verify
  -> commit version set or rollback
```

Policy は role、classification ceiling、capabilities、caller/target、Discord binding 名、approval を定義する。Discord IDs、token、OAuth secret は environment/secret store の placeholder とし、LLM context に渡さない。

### Bot Admin による登録簿の変更

Bot Admin は `registry`（エージェントのポリシー登録・削除、Router 候補の追加・削除）と `discord_channel`（チャンネルの作成・紐付け・紐付け解除）を、preview → 承認 → apply で扱う。Gateway は `hermes` ユーザーで動き、`/opt/hermes-secretary` を書けない。この境界を保つため、書き込みは root の別プロセスが行う。

```mermaid
flowchart LR
    BA["Bot Admin\npreview_registry / preview_discord_channel"] --> CP["Control Plane\nruntime/registry.py で差分を作り\n一時コピーで validate_artifacts"]
    CP -->|承認済み apply| SP[("spool\n/var/lib/hermes-secretary/control-plane/registry-requests")]
    SP -->|".path unit"| AP["hermes-secretary-registry-applier\n(root, oneshot)"]
    AP -->|create / archive| DC["Discord REST API"]
    AP -->|atomic write| PF[("/opt/hermes-secretary\nconfig / policy / profiles")]
    AP -->|validate → 失敗なら rollback| PF
    AP --> RC["runtime.config --output"] --> RS["systemctl restart gateway"]
```

- preview の時点で、変更後のファイル一式を一時コピーに書いて `validate_artifacts` を通す。通らない差分は承認に進まない。
- applier は preview 時のファイルのハッシュと現在の内容を照合し、違えば `stale` として何も書かない。
- Discord の操作を先に行い、失敗したらファイルは書かない。チャンネルの作成で得た ID は `config/discord-routes.yml` の `${created:<route>}` を置き換える。
- 書き込み後にもう一度 `validate_artifacts` を通し、失敗したら元の内容に戻す。
- 紐付け解除は既定でチャンネルを消さず、`archive-` を付けて改名し、`@everyone` の送信を禁止する。
- applier が書いたファイルは `/opt/hermes-secretary/.registry-managed` に記録する。`install.sh` はこれらを上書きしない（`REGISTRY_RESET=1` のときだけ上書きする）。
- Discord のルートは `gateway.env` の `DISCORD_*_CHANNEL_ID` を既定とし、`config/discord-routes.yml` の同名の項目が上書きする。
- Hermes 0.22.4 の `discord_admin` にはチャンネルの作成・削除がないため、チャンネル操作は oci-hermes の型付きラッパーから Discord REST API を直接呼ぶ。Bot には「チャンネルの管理」権限が必要になる。

## 正本と保存境界

| 情報 | 正本 | oci-hermes が保存する最小情報 |
|---|---|---|
| Conversation / Session / Bot Chat | Hermes session/state.db | audit correlation と snapshot hash のみ |
| Profile 運用メモ | Profile 別 Hermes `MEMORY.md` | なし |
| 共有ユーザー長期記憶 | 独立 LLM Wiki（現在の記憶・出典・忘却の正本） | Wiki 有効 Profile の `shared-wiki` Provider と共通 Skill |
| Profile / Toolset / MCP / Skill | Hermes profile config + policy expectations | policy version、approval、inventory |
| Calendar Event | Google Calendar | resource ID、classification、最小表示 snapshot |
| Gmail Draft / Thread | Gmail | ID、件名等の最小 identity |
| Cross-Bot resource identity | Shared Reference Service | typed identity、provenance、state |
| Artifact | Artifact store | URI、hash、MIME、size |
| Audit | append-only audit store | prompt、本文、secret、internal reasoning は保存しない |

「さっきの予定」は Calendar Bot Chat の session/memory から解決する。Cross-Bot Reference は identity の橋渡しだけであり、conversation history、long-term memory、mail 本文、calendar 全予定を共有しない。destructive action は外部正本を再取得する。

## Security invariants

- General に Google Calendar/Gmail credential、Obsidian write、OCI privileged operation、host root、raw shell、docker socket を与えない。
- Worker に business credential を与えず、Kanban toolset だけを許可する。
- Calendar は calendar/time、Mail は gmail/time を中心とし、互いの domain tool を許可しない。
- `discussion_moa` は MoA-only。web/browser/shell/business credential/shared-reference write/recursive MoA/bridge を許可しない。
- Model pin と capability inventory は profile ごとに検証し、unexpected tool/MCP/skill/egress は fail-closed にする。
- `state.db` の write は Hermes native process のみが行う。oci-hermes plugin、sidecar、policy renderer は書かない。

## 明示的な非採用

- LLMを使うAgent Router（LLM を使う独自 Agent Router）
- 独自Agent Loop（独自LLM Agent Loop）
- 独自 Agent Loop、独自 Tool Calling Loop
- 独自 Conversation History、Session DB、Memory Engine、Context Compression
- 独自 Streaming Protocol、Tool Progress Store、Discord Message Editor
- 独自Kanban、独自 Sub-agent Engine、独自 Cron Scheduler
- Hermes Core の恒常的 fork
- `message_agent patch`、Bot-Chat 条件の迂回
- `state.db write`、`state.db` への oci-hermes write、session mirror、独自 locking
- LLM による Discord Channel Routing、Profile別API Server Port、Profile 別 Gateway、固定 API Port
- Callerが指定するURL、API Key、信頼済みRouting Metadata
- Hermes SSEを置換する独自Progress Store
- 独自MoA fan-out、Aggregator、Model Broker
- Profile分離をOS Sandboxとみなす設計
- dual Profile Source of Truth、Profile別Gateway、Generalへの無制限credential

## バージョン境界

Hermes と oci-hermes plugin/policy は version set として昇格する。Version set は Hermes `0.22.4` / release `2026.9.24` / commit `4d04303818b61bf3aa09278af48356315515965b`、OCI policy hash、plugin bundle hash、model aliases、runtime capability inventory を含む。

昇格前に次を staging で確認する。

- Multiplex route specificity と isolation
- Bot Chat continuity、restart semantics、official CLI bridge
- `delegate_task` の inherited tools と `discussion_moa` deny
- Worker + Kanban lease、restart、idempotency
- Hermes cron fixed target/delivery
- per-profile MCP、skills、toolsets、model pin
- state.db concurrency に対する no-write boundary
- Cursor/OpenCodex provider plugin の model/tool ownership

Hermes の native capability と oci-hermes policy の hash が一致しない場合は production apply を拒否し、別 Profile への fallback や unpinned `main` への移行を行わない。
