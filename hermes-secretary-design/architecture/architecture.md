# 全体アーキテクチャ v3.0

## 文書境界

本設計は Hermes 0.21.2（release `v2026.9.11`、commit `939e45c91d751fadd94dcd1b873ac3cb44846213`）を実行正本とする。oci-hermes は Policy / Governance / Approval / Domain tools / Cross-Bot Resource Identity / Audit / Security の層であり、Hermes の Agent Loop、session、memory、Bot Chat、delegation、Kanban、Cron、Gateway、peer を再実装しない。

## 実行トポロジ

```mermaid
flowchart LR
    U["User\nDiscord / Desktop"] --> G["Hermes Multiplex Gateway\nroute + profile isolation"]
    G --> GE["General Bot\nHermes Profile"]
    G --> SP["Specialist Bots\nCalendar / Mail / Researcher / ..."]
    GE -->|persistent specialist| MS["message_specialist\noci-hermes policy bridge"]
    MS -->|official CLI → Bot Chat| SP
    GE -->|short fresh-context| DT["delegate_task\nHermes native"]
    GE -->|long / deps / restart / review| W["Worker Bot\nHermes Profile"]
    W --> K["Hermes Kanban\n~/.hermes/kanban.db"]
    D["Discord General session\nauxiliary path"] --> MS
    P["Policy / Governance / Approval\noci-hermes"] -. validates .-> G
    P -. capability inventory .-> SP
    P -. routing / approval .-> W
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

| 領域 | Hermes 0.21.2 | oci-hermes |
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

- 軽い質問と policy で許可された一般作業は General が処理する。
- 一つの persistent specialist への依頼は Calendar/Mail の Bot Chat continuity を壊さない `message_specialist` に送る。
- 短く独立した並列作業は `delegate_task` に送る。
- 依存関係、長時間、restart、review、human approval、複数 specialist の協調は Worker + Kanban に送る。
- `discussion_moa` は `discussion` からの native MoA 境界だけを受け、外部 tool、業務 credential、再帰 delegation、shared-reference write、Discord binding を持たない。

Route は Hermes Multiplex Gateway の標準 specificity（thread、channel、guild、default）を使う。route が missing、disabled、unhealthy、hash drift の場合は General へ暗黙 fallback せず fail-closed とする。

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

## 正本と保存境界

| 情報 | 正本 | oci-hermes が保存する最小情報 |
|---|---|---|
| Conversation / Session / Bot Chat | Hermes session/state.db | audit correlation と snapshot hash のみ |
| Long-term Memory | Profile 別 Hermes memory | なし |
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

Hermes と oci-hermes plugin/policy は version set として昇格する。Version set は Hermes `0.21.2` / release `v2026.9.11` / commit `939e45c91d751fadd94dcd1b873ac3cb44846213`、OCI policy hash、plugin bundle hash、model aliases、runtime capability inventory を含む。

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
