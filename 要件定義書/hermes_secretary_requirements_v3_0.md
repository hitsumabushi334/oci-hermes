# Hermes常駐秘書 要件定義書 v3.0

> 注記（2026-10-09）: 本書に記載の Hermes `0.21.2` は策定時点の基準版である。現行の固定版は `versions.lock.yml`（Hermes `0.21.6`）を正とする。

## Native Multi-Agent + Policy / Governance / Domain

| 項目 | 内容 |
|---|---|
| 文書状態 | 現行仕様、Hermes 0.21.2 native multi-agent 対応 |
| 基準日 | 2026-09-13 |
| 検証基準 | Hermes Agent `0.21.2` / release `v2026.9.11` / commit `939e45c91d751fadd94dcd1b873ac3cb44846213` |
| 配置先 | Oracle Cloud Infrastructure 上の単一ユーザー向け常駐環境 |
| 対象 | Hermes Gateway、Hermes Profiles/Bots、Discord、Desktop Bot Chat、Worker/Kanban、Policy/Governance/Domain tools |
| 現行仕様 | v3.0 |
| 旧仕様 | v2.3 は superseded な歴史資料 |
| schema version | `3.0.0` |

---

# 1. 目的と設計原則

## 1.1 目的

本システムは、Hermes 0.21.2 の native multi-agent platform を使って、Discord と Desktop Bot Chat から Calendar、Mail、Research、Discussion 等の専門 Bot を安全に利用できる常駐秘書を提供する。oci-hermes は Hermes の runtime を fork・再実装せず、Policy / Governance / Approval / Domain tools / Cross-Bot Resource Identity / Audit / Security を実装する。

## 1.2 最重要原則

1. Hermes Profile は専門 Agent ではなく Hermes-native Bot として扱う。
2. Hermes の Agent Loop、Bot Mode、session、memory、Bot Chat、delegation、Kanban、Cron、Gateway、peer、MCP、skills、toolsets、model pin を実行正本とする。
3. General は軽い作業の窓口であり、persistent specialist は Bot Chat、短い fresh-context は `delegate_task`、長期・依存・再起動・レビュー・承認作業は Worker + Kanban にルーティングする。
4. Policy は least privilege、classification ceiling、caller/target allowlist、approval、egress、secret scope を fail-closed に適用する。
5. `state.db` は Hermes の所有物である。oci-hermes plugin、bridge、sidecar、policy renderer は書き込みを行わない。
6. Profile 分離は logical isolation であり OS sandbox ではない。raw shell、任意 file、host root、docker socket、business credential の横断を許可しない。
7. セキュリティ境界を弱める暗黙 fallback、無制限 delegation、未承認 tool installation、secret の prompt 投入を行わない。

## 1.3 Hermes と oci-hermes の境界

| 領域 | Hermes 0.21.2 の責務 | oci-hermes の責務 |
|---|---|---|
| Agent | Bot Mode、Agent Loop、Bot Chat、session、memory | capability ceiling と audit |
| Profile | Bot identity、SOUL、`.env`、toolset、MCP、skills、model | role、caller/target、binding、policy expectations |
| Routing | Multiplex Gateway、profile route、peer | route candidate の検証、drift、fail-closed |
| Delegation | `delegate_task` | inherited capability、budget、classification、approval |
| Durable work | Worker Profile、Hermes Kanban | routing、human approval、recovery policy |
| Schedule | Hermes cron engine | target、delivery、classification、approval |
| Domain action | Profile-scoped Calendar/Gmail/Research tools | least privilege、external truth re-fetch、approval |
| Cross-Bot identity | Profile session/運用 memory は共有しない | typed resource identity の最小 registry。ユーザー長期記憶の共有は独立 LLM Wiki だけを使う |
| State | `state.db`、Kanban DB、session/memory | state DB への write 禁止、hash/metadata のみ |

---

# 2. 利用者、入口、Profile

## 2.1 入口

- Discord は単一 Hermes Multiplex Gateway の Bot Token で接続する。
- Desktop は Hermes native Bot Chat を利用する。
- Discord の General session は Bot Chat ではない。persistent specialist へ届ける場合は `message_specialist` bridge が公式 CLI で canonical Bot Chat に配送する。
- profile routing は Hermes の thread → channel → guild → default specificity を使用する。missing、disabled、unhealthy、hash drift の route は General へ fallback しない。

## 2.2 Profile 一覧

```text
general
worker
calendar
mail
researcher
analysis
librarian
ops
discussion
discussion_moa
briefing
```

### General

一般会話、軽量な要約・計画、policy で許可された管理要求を処理する。Google Calendar/Gmail credential、Obsidian write、OCI privileged operation、host root、raw shell、docker socket を持たない。Profile、Channel、Skill、Tool、Cron の変更は typed tool と approval を通す。

### Worker

Hermes Kanban を使う orchestrator。長時間、複数 Profile、依存関係、restart、review、human approval が必要な work を管理する。business credential、任意 shell、Calendar/Gmail/Mail domain write は持たない。

### Calendar

Calendar と time tool のみを基本 capability とし、Mail/Gmail、terminal、browser、web、ops tool を持たない。Calendar の create/update/delete は approval と外部正本の再取得を必要とする。Desktop と Discord bridge の両方から同じ Bot Chat continuity を再利用する。

### Mail

Gmail と time tool のみを基本 capability とし、Calendar、terminal、browser、web、ops tool を持たない。send/delete は最新 external truth の再取得と approval を必要とする。本文全量を Shared Reference に保存しない。

### Researcher / Analysis / Librarian / Ops

Researcher は Web/Browser を allowlist 付きで使うが、外部 write、form/login、business credential を持たない。Analysis は許可 workspace 内の artifact を処理する。Librarian は Obsidian/Git wrapper を使い force/reset/history rewrite を拒否する。Ops は列挙済み運用 command のみで、root shell、IAM、firewall、credential rotation を持たない。

### Discussion / discussion_moa

Discussion は意思決定支援、evidence 収集、classification、MoA activation を行う。条件成立時のみ Hermes native MoA を利用する。`discussion_moa` は internal profile であり、caller は Discussion に限定し、Discord binding、business credential、web/browser/shell、external tool、Shared Reference write、recursive MoA、delegation を持たない。

### Briefing

Hermes cron の fixed target として定期要約を処理する Bot。delivery destination と classification は cron job 作成時に固定し、本文や model 出力から変更しない。手動で連続会話が必要な場合は既存 Bot Chat を使用する。

---

# 3. Native communication contract

## 3.1 通信クラス

| Class | 判定 | 機構 |
|---|---|---|
| A persistent specialist | Calendar、Mail 等で過去の Bot Chat context が必要 | Desktop は Hermes native Bot Chat、Discord/non-Bot-Chat は `message_specialist` |
| B short fresh-context | 短く独立し、session continuity 不要 | Hermes `delegate_task` |
| C durable multi-agent | 依存、長時間、restart、review、human approval | Worker Profile + Hermes Kanban |
| D machine/gateway | 別 machine、別 gateway、運用 boundary | `hermes peer` |

## 3.2 Specialist Message Bridge

`message_specialist` は oci-hermes が所有する薄い bridge で、次の official CLI だけを使用する。

```text
hermes -p TARGET chat --in ~ -c "Bot Chat" --create-if-missing -Q --query-file FILE
```

bridge の責務は target validation、caller/target policy、classification ceiling、timeout/cancel、minimal result、audit metadata である。`HERMES_HOME`、`HERMES_BIN`（default `hermes`）、timeout は environment から取得し、LLM input から URL、API key、任意 command、state DB path を受け付けない。bridge は agent loop を spawn せず、`state.db` を write せず、独自の session/memory/body mirror を持たない。

Desktop の persistent specialist は Hermes native Bot Chat path を使う。`message_agent` は Hermes の Bot-Chat-only 条件を満たす session に限定し、Discord General session に対する authorization patch や bypass は行わない。

## 3.3 delegate_task

General は caller policy と capability ceiling を満たす短い独立作業に限り Hermes native `delegate_task` を使用する。child は親が持つ capability を超えず、credential、egress、classification ceiling を拡大しない。結果は親 session へ返すが persistent specialist continuity の代替としない。`discussion_moa` は `delegate_task` を禁止する。

## 3.4 Worker/Kanban

次の条件のいずれかで General は Worker へ routing する。

- 複数 specialist または dependency graph がある
- restart、retry/reconciliation、review、human approval が必要
- 長時間実行または複数 stage の artifact がある
- user が durable task として明示した

Worker は Hermes Kanban (`~/.hermes/kanban.db`) の task、lease、dependency、status、restart semantics を使用する。oci-hermes は Kanban engine を実装せず、policy、approval、idempotency、audit、business credential deny だけを担当する。

## 3.5 Cron

Cron の scheduler、state、delivery は Hermes cron の正本である。oci-hermes は target、destination、classification ceiling、approval、disable/failure policy を検証する。Disabled target は失敗通知とし、別 Profile へ送らない。独自 continuity DB や別 scheduler を作らない。

---

# 4. Profile capability and tool policy

## 4.1 Runtime capability verification

Policy の `capability-expectations.yml` は期待値であり、Hermes の live tool loader の代替ではない。起動時、Profile config apply 後、Gateway reload 後に次を取得して比較する。

- tool name、provider、kind（native/plugin/MCP/skill）
- scope、profile、classification ceiling
- egress、secret reference、workspace root
- model/provider alias と pin
- delegation、Bot Chat、Kanban、Cron、peer の capability

Calendar が calendar/time 以外、Mail が gmail/time 以外、Worker が business credential、General が raw shell/terminal/専門 credential、`discussion_moa` が MoA 以外を持つ場合は fail-closed にする。期待値と live inventory の hash、version、timestamp、decision を audit へ記録する。

## 4.2 Least privilege

- Tool は deny-by-default、Profile ごとの exact allowlist とする。
- MCP/skill は certified source、固定 hash、scope、egress、secret を承認してから profile に追加する。
- General の typed tool は列挙済み command template と検証済み引数だけを受け付け、pipe、redirect、substitution、任意 path を受け付けない。
- Calendar/Mail などの destructive operation は external source を再取得し、classification、approval、idempotency を検査する。
- `discussion_moa` へ業務 credential、外部 data write、reference write、recursive delegation を渡さない。

## 4.3 Model pin

すべての Profile は Hermes config の provider/model alias を明示し、version set として pin する。classification に適合しない alias、unknown provider、hash drift、未検証 model は run/route apply を拒否する。Cursor/OpenCodex provider plugin は保持し、tool ownership は Hermes Agent Loop に戻す。

---

# 5. Policy / Governance / Approval

## 5.1 Canonical policy

```text
policy/profiles.yml
policy/permissions.yml
policy/capability-expectations.yml
policy/governance.yml
```

`policy/profiles.yml` は role、classification ceiling、allowed capabilities、allowed initiators、allowed targets、Discord binding 名を定義する。IDs、token、OAuth secret は environment placeholder とし、実値を config、prompt、audit、LLM context に出さない。`policy/permissions.yml` は domain operation、approval、egress、secret scope を定義する。

## 5.2 Apply transaction

```text
candidate
  -> schema validation
  -> cross-reference validation
  -> least-privilege and security validation
  -> capability expectation validation
  -> preview diff
  -> approval
  -> temporary Hermes files
  -> preflight and runtime inventory
  -> fsync + atomic rename
  -> Gateway reload
  -> E2E verification
  -> version-set commit or rollback
```

Apply 中の session は Hermes の開始時 snapshot semantics に従う。途中の config drift、unknown route、unexpected tool、health failure は `PROFILE_ROUTE_UNAVAILABLE` 等の安全な error とする。

## 5.3 Approval

Approval を必須とする操作は Calendar delete、Mail send/delete、Profile/Channel/Credential delete、General capability expansion、new MCP、new skill source、new secret、new egress、Cron destination、Worker task の外部 side effect とする。モデル出力だけで approval を生成・満たしてはならない。

---

# 6. Shared Reference

Shared Reference Service の役割は Cross-Bot Resource Identity Registry だけである。Current Turn → Thread → Channel → User-wide の順で typed resource ID、owner bot、provenance、classification、state、最小表示 snapshot を解決する。既定 TTL は 30 分、候補保持は 24 時間、提示上限は 5 件。`UNKNOWN` を自動選択しない。

共有しないもの：

- Profile conversation history 全文
- Profile long-term memory 全文
- Mail 本文、Calendar 全予定、Attachment 本文
- OAuth token、API key、Cookie
- model internal reasoning
- Hermes session/state.db の複製

更新・送信・削除前は担当 Bot が外部正本を再取得する。Profile 間で「さっきの予定」を参照する場合も Calendar Bot Chat の continuity を正本とし、identity registry を会話 memory の代替にしない。

---

# 7. Security requirements

## 7.1 Trust boundary

Discord、Desktop text、Mail、Web、Attachment、外部 tool result は untrusted input である。Hermes Gateway、Profile toolset/MCP、secret scope、network、oci-hermes policy、approval が権限境界であり、system prompt の禁止文だけに依存しない。

## 7.2 Required controls

- Gateway listener と peer は allowlist、authentication、loopback/egress policy を強制する。
- URL、Path、command、profile ID は schema と allowlist で検証し、SSRF、Path Traversal、shell injection を拒否する。
- Logs は secret、token、prompt、mail本文、calendar description、internal reasoning を redaction する。
- Cursor/OpenCodex は Ask/Chat-only、Force/MCP 無効の policy を保持し、Hermes が tool を所有する。
- Profile isolation、Bot Chat identity、delegation、Worker lease、Cron fixed delivery、capability drift を audit する。
- oci-hermes は Hermes `state.db`、Kanban DB、session DB を書き込まない。Hermes native process の locking、restart、recovery を使用する。
- セキュリティ事故または policy mismatch 時は fail-closed とし、General・別 Profile・未 pin 版への暗黙 fallback を行わない。

## 7.3 Data classification

| Class | Cursor | 外部 MoA | Shared Reference |
|---|---|---|---|
| PUBLIC | 許可 | 許可 | 最小 snapshot |
| INTERNAL | 許可 | 認定 alias のみ | user/context 一致時 |
| CONFIDENTIAL | 認定 alias のみ | 明示認定 alias のみ | need-to-know 縮約 |
| RESTRICTED | 拒否 | 拒否 | ID と state のみ |

未ラベルの自由入力を完全自動判定できるとは主張せず、直接入力は既定 `CONFIDENTIAL` とする。

---

# 8. Non-goals

以下は実装しない。

- 独自 LLM Agent Loop、独自 Tool Calling Loop、独自 Sub-agent Engine
- 独自 Conversation History、Session DB、Memory Engine、Context Compression
- 独自 Streaming Protocol、Tool Progress Store、Discord Message Editor
- 独自 Kanban、独自 Cron Scheduler、独自 Model Broker、独自 MoA fan-out/Aggregator
- Hermes Core の恒常的 fork、`message_agent` authorization patch
- `state.db` write、Hermes session/Kanban/Cron の mirror
- Profile 別 Gateway、固定 Port、LLM による routing
- General への host root、raw shell、任意 file、docker socket、business credential
- Profile 分離を OS sandbox とみなす設計
- Profile の dual Source of Truth
- Shared Reference への会話、memory、Mail/Calendar 全量の複製

---

# 9. Functional requirements

| ID | 要件 | 受入の要点 |
|---|---|---|
| FR-001 | Hermes 0.21.2 pin | release、commit、model version set が一致 |
| FR-002 | Native Profile/Bot isolation と共有 Wiki | Profile session/運用 memory/toolset/MCP/skill/model は隔離する。許可された Profile のユーザー長期記憶だけを LLM Wiki で検索し、明示ツールで選別済み事実を登録する。会話を自動保存しない |
| FR-003 | Multiplex routing | Discord channel/thread specificity と fail-closed drift |
| FR-004 | General routing | self / persistent specialist / delegation / Worker を policy で選択 |
| FR-005 | Persistent specialist messaging | Desktop Bot Chat continuity と Discord official CLI bridge |
| FR-006 | `delegate_task` | fresh context、inherited tools、ceiling no-escalation |
| FR-007 | Worker/Kanban | durable task、dependency、restart、lease、approval |
| FR-008 | Hermes Cron | fixed target/delivery/classification、disabled failure |
| FR-009 | Runtime inventory | profile ごとの native/plugin/MCP/skill/tool/model を検証 |
| FR-010 | General governance tools | preview/apply/rollback、profile/channel/skill/tool request |
| FR-011 | Calendar domain | approval、external truth re-fetch、Bot Chat continuity |
| FR-012 | Mail domain | approval、external truth re-fetch、本文最小化 |
| FR-013 | Discussion/MoA | isolated MoA-only profile、classification、evidence hash |
| FR-014 | Cross-Bot Resource Identity | typed identity、provenance、最小 snapshot、TTL |
| FR-015 | Audit | policy、routing、delegation、Worker、Cron、reference、drift metadata |
| FR-016 | Provider integration | Cursor/OpenCodex retained、Hermes tool ownership、model pin |

## 9.1 非機能要件

| ID | 要件 |
|---|---|
| NFR-001 | least privilege と fail-closed を全 Profile、tool、MCP、skill、egress に適用 |
| NFR-002 | Secrets、Prompt、Mail本文、Calendar説明、internal reasoning をログ・shared DBへ保存しない |
| NFR-003 | `state.db` は oci-hermes が書かず、Hermes native restart/locking を尊重 |
| NFR-004 | version set、config hash、capability inventory hash を監査可能にする |
| NFR-005 | apply、rollback、Cron、Kanban、Bot Chat continuity は idempotency を持つ |
| NFR-006 | live gateway 外部依存試験を `HERMES_E2E=1` なしに実行しない |

---

# 10. Version and rollback boundary

Hermes pin、oci-hermes policy、plugin bundle、model alias、capability inventory を一つの version set として staging で検証する。未検証の Hermes `main`、部分的な Profile config、旧 scheduler、旧 invocation path を production に混在させない。

preflight または acceptance failure 時は policy/config/route/Cron の snapshot hash 単位で atomic rollback し、Hermes native process を再起動する。Calendar/Mail の external side effect を自動逆変換せず、最新 external truth と human review を要求する。Kanban は idempotency key と lease を確認し、重複実行を防ぐ。rollback metadata は audit に記録する。

# 11. 受入基準へのリンク

詳細な静的、unit、contract、integration、security、live E2E は [testing/acceptance.md](../testing/acceptance.md) に定義する。Live Gateway、Discord/Desktop Bot Chat、Kanban、Cron、state.db concurrency のケースは `HERMES_E2E=1` のときだけ実行し、skip を PASS と数えない。
