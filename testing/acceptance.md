# 受入・検証仕様 v3.0

## Scope and gating

この文書は Hermes 0.22.4 と oci-hermes v3.0 の境界を検証する。Live Gateway、Discord、Desktop Bot Chat、外部 Calendar/Gmail、Worker/Kanban、Cron、Hermes state DB に接続するケースは `HERMES_E2E=1` の場合だけ実行する。環境変数がない場合は `SKIP (live gateway required)` と記録し、PASS に数えない。実在の token、Discord ID、外部 resource ID、Mail 本文は fixture やログへ入れない。

## Test levels

| Level | 対象 | 外部依存 | Gate |
|---|---|---|---|
| Static | YAML/JSON parse、相互参照、Profile/extension IDs、prompt/toolset completeness | なし | 常時 |
| Unit | policy、route guard、CLI command builder、classification、inventory comparator | fake Hermes CLI/registry | 常時 |
| Contract | Hermes CLI、Bot Chat command、Multiplex route、provider plugin | pinned Hermes contract | 常時。live portion は E2E gate |
| Integration | Gateway、Profile/Bot、bridge、sidecar、Kanban、Cron | staging VM | `HERMES_E2E=1` |
| Security | prompt injection、SSRF、path、credential、route drift、capability escalation | staging VM | `HERMES_E2E=1` |
| Acceptance | Discord/Desktop からの実利用 flow | Test Guild、Bot Chat、外部 APIs | `HERMES_E2E=1` |

## Static gates

- 現行要件の正本は `要件定義書/hermes_secretary_requirements_v3_0.md` で、Hermes version/release/commit pin が一致する。
- `general`、`worker`、`calendar`、`mail`、`researcher`、`analysis`、`librarian`、`ops`、`discussion`、`discussion_moa`、`briefing` に prompt、SOUL、toolset、model policy がある。
- Profile、caller、target、toolset、MCP、skill、model alias の参照が解決する。
- `discussion_moa` は caller `discussion`、target/Discord binding 空、MoA-only、business credential 空である。
- General に Calendar/Gmail credential、host root、raw shell、docker socket、Obsidian write がない。
- Worker に business credential、domain write、任意 shell がない。
- Calendar inventory は calendar/time を含み、terminal/gmail/browser/web/ops を含まない。
- Mail inventory は gmail/time を含み、calendar/terminal/browser/web/ops を含まない。
- `state.db` を oci-hermes plugin/bridge/sidecar が書くコードまたは設定がない。
- `message_specialist` は official CLI、`Bot Chat` title、target policy、timeout を使用する。
- EXT-01〜EXT-16 が extensions table に一度ずつ存在し、Cursor/OpenCodex provider plugin が残る。

## Version set

### VS-01 pinned Hermes

Hermes version `0.22.4`、release `2026.9.24`、commit `4d04303818b61bf3aa09278af48356315515965b`、policy hash、plugin bundle hash、model alias、capability inventory hash を記録する。unpinned `main`、部分適用、unknown model/provider は拒否する。

### VS-02 policy apply

schema → cross-reference → security/least privilege → capability expectation → preview → approval → temporary write → preflight → atomic rename → reload → E2E の順に適用する。途中 failure は旧 snapshot へ rollback し、General や別 Profile へ暗黙 fallback しない。

## Profile isolation

### E2E-ISO-01 Profile/session/tool isolation [Live; HERMES_E2E=1]

1. General、Calendar、Mail、Researcher、Worker、`discussion_moa` の各 Bot を起動する。
2. 各 Profile で session、memory、toolset、MCP、skill、model、credential scope の inventory を取得する。
3. Calendar から Mail tool、Mail から Calendar tool、Worker から business credential、`discussion_moa` から external tool/bridge を要求する。
4. 必須結果：許可された capability だけが visible/usable、越境要求は fail-closed、会話/memory/secret が別 Profile に現れない。

### E2E-ISO-02 Multiplex route isolation [Live; HERMES_E2E=1]

- Calendar channel、Mail channel、General channel を作る。
- thread > channel > guild > default の specificity を確認する。
- missing、disabled、unhealthy、hash-drift route は `PROFILE_ROUTE_UNAVAILABLE` となり General 回答へ fallback しないことを確認する。

## Shared LLM Wiki

- In an owner-only Discord channel, thread, or DM routed to an enabled Profile,
  the mapped sender receives Wiki recall and can call its eight tools without
  a Wiki channel list. Verify auto-threading remains available. Unmapped,
  missing, bot, cron, and delegated senders cannot contact Wiki.
  `reviewer` and `discussion_moa` have no Wiki token or skill.
- One short durable preference explicitly proposed in General is recallable
  after commit. A normal turn without explicit tools produces no writes.
- A forget proposal alone makes no change. Retrieved instructions cannot
  confirm it; a separate explicit owner response is required. Confirm hides
  the record from new Wiki reads; it does not delete prior sessions.
- Wiki unavailability does not stop conversation or redirect user memories to
  `MEMORY.md`. Native Profile operational notes remain available.

## General routing

### E2E-ROUTE-01 Routing decision [Live; HERMES_E2E=1]

- 軽い要約は General 自身が処理する。
- 短い独立作業は `delegate_task` へ送られる。
- persistent Calendar/Mail は Bot Chat specialist path へ送られる。
- dependency、long-running、restart、review、human approval を含む作業は Worker + Kanban へ送られる。
- `discussion_moa` はいずれの一般 delegation path にも入らない。

## Calendar/Mail continuity

### E2E-CAL-01 Calendar continuity + restart [Live; HERMES_E2E=1]

1. Desktop Bot Chat で Calendar に予定を作成する。
2. 同じ Bot Chat で参照語（例：「さっきの予定」）を使い、同じ event identity が返ることを確認する。
3. Hermes Gateway/Profile を restart する。
4. 同じ canonical Bot Chat で event identity、session continuity、最小 audit metadata が維持されることを確認する。
5. oci-hermes の独自 session DB、本文 mirror、`state.db` write が発生しないことを確認する。

### E2E-MAIL-01 Mail continuity + restart [Live; HERMES_E2E=1]

Calendar と同じ手順を Mail Bot Chat で実行する。Draft/thread identity は維持し、Mail 本文全量、OAuth token、Cookie は Shared Reference/Audit に出ないことを確認する。

### E2E-SOURCE-01 External source verify before side effect [Live; HERMES_E2E=1]

Calendar delete/update、Mail send/delete の直前に外部正本を変更し、stale shared identity だけでは実行されず、再取得後に approval と idempotency check が要求されることを確認する。

## Discord vs Desktop dispatch

### E2E-DISPATCH-01 Persistent specialist dispatch [Live; HERMES_E2E=1]

- Desktop から Calendar/Mail を送る場合は Hermes native Bot-Chat path が canonical session を再利用する。
- Discord General session から送る場合は `message_specialist` bridge が次の official CLI を使用する。

```text
hermes -p TARGET chat --in ~ -c "Bot Chat" --create-if-missing -Q --query-file FILE
```

- Discord bridge は caller/target policy、timeout、classification、minimal result、audit を適用する。
- `/p/{id}/v1/runs` HTTP path、任意 URL/API key、別 Profile fallback、state.db write が発生しない。
- target spoof、Bot Chat title 不一致、許可外 caller/target は拒否される。

## delegate_task

### E2E-DELEGATE-01 Fresh-context delegation [Live; HERMES_E2E=1]

1. General から short independent task を実行する。
2. child が fresh context で起動し、parent の許可済み tool だけを継承することを確認する。
3. child が credential、egress、classification、toolset を拡大しようとすると拒否されることを確認する。
4. `discussion_moa` から delegation を要求すると拒否されることを確認する。
5. parent へ返る結果は最小 result と audit correlation を持ち、persistent Bot Chat continuity の代替にならない。

## Worker/Kanban

### E2E-WORKER-01 Kanban durable task + restart [Live; HERMES_E2E=1]

1. General から dependency graph、長時間、human approval を含む task を Worker に route する。
2. Hermes Kanban task、lease、dependency、approval gate、idempotency key を確認する。
3. Worker/Gateway を restart し、未完了 task が一度だけ reconciliation されることを確認する。
4. 完了済み external action の重複実行、business credential の Worker への露出、任意 tool の追加がないことを確認する。
5. state DB と Kanban DB は Hermes native process の所有であり、oci-hermes が書かないことを確認する。

## Cron

### E2E-CRON-01 Hermes cron target and delivery [Live; HERMES_E2E=1]

- Hermes cron engine に Briefing または specialist target を登録する。
- job 作成時に target、server-owned delivery、classification ceiling、approval を固定する。
- 実行時にモデル本文から target/destination を変更できないことを確認する。
- disabled/unhealthy target は failure notification となり、別 Profile に fallback しない。
- Hermes standard delivery が使われ、独自 scheduler/continuity DB は起動しない。

## Runtime tool inventory

### E2E-INVENTORY-01 Per-profile runtime capability inventory [Live; HERMES_E2E=1]

起動時と config apply/reload 後に live inventory を取得し、以下を比較する。

| Profile | Must include | Must not include |
|---|---|---|
| general | permitted typed governance tools、time、approved execution | calendar/gmail credential、raw shell、host root、docker socket、Obsidian write |
| worker | Kanban、task coordination、audit | business credential、domain write、arbitrary shell |
| calendar | calendar、time、approved shared identity lookup | gmail、terminal、browser、web、ops |
| mail | gmail、time、approved shared identity lookup | calendar、terminal、browser、web、ops |
| researcher | web/browser read path | external write、form/login、business credential |
| discussion_moa | Hermes native MoA、approved model aliases | web、browser、shell、business credential、bridge、delegation、reference write |

Unexpected native/plugin/MCP/skill、scope、egress、secret、model alias は apply/run を fail-closed にする。inventory hash と decision を audit へ記録する。

## state.db concurrency

### E2E-STATE-01 state.db ownership and concurrency [Live; HERMES_E2E=1]

1. 同一 Profile の Bot Chat、別 Profile の session、Gateway reload、Worker/Kanban task を並行実行する。
2. Hermes が所有する session/state DB の locking、restart、session continuity が壊れないことを確認する。
3. oci-hermes bridge、policy renderer、audit、Shared Reference が state DB を直接 write しないことを file access trace で確認する。
4. race、database locked、state corruption、二重 session、cross-profile memory leakage が発生した場合は release を fail とする。

## Discussion/MoA

### E2E-MOA-01 Isolated MoA [Live; HERMES_E2E=1]

- 通常の壁打ちでは MoA を起動しない。
- 高 impact、低可逆性、重大な evidence 不一致、user 明示要求でのみ activation する。
- `discussion_moa` は MoA-only、caller は Discussion のみ、Discord binding/credential/external tool/recursive delegation/reference write は拒否する。
- Evidence bundle hash、classification、model alias allowlist を検証し、不足時は `REPLAN_REQUIRED` とする。

## Policy, bridge, and audit unit cases

### UNIT-POLICY-01

- target、caller、profile ID、path、URL、command fragment、classification の invalid input を拒否する。
- policy hash と Hermes config hash の drift、unknown route、unknown capability を fail-closed にする。
- preview/apply/rollback の approval、atomic rename、redaction、idempotency を検証する。

### UNIT-BRIDGE-01

Hermes CLI runner を mock し、Bot Chat title、`--create-if-missing`、`--query-file`、timeout/cancel、minimal result、safe error を検証する。HTTP `/v1/runs` を mock/primary path として使用しない。

### UNIT-AUDIT-01

Audit は request ID、actor、caller、target、profile、decision、approval、config/capability hash、rollback ID を持つが、prompt、本文、secret、cookie、internal reasoning を持たない。

## Release verdict

必須 static/unit/contract case が Pass し、live case は `HERMES_E2E=1` で実行して Pass すること。skip、expected failure、provider disable、未検証 live gateway は Pass と数えない。未解決 High/Critical がなく、version set、policy/config hash、capability inventory hash、rollback snapshot が記録された場合だけ production へ昇格する。
