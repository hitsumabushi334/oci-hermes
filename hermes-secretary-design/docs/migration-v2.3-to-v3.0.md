# v2.3 から v3.0 への移行

## 移行の前提

v3.0 は Hermes 0.21.2 native multi-agent を実行正本とし、oci-hermes を Policy / Governance / Approval / Domain 層へ縮小する。対象 pin は Hermes `0.21.2`、release `v2026.9.11`、commit `939e45c91d751fadd94dcd1b873ac3cb44846213` である。v2.3 の要件書は歴史資料として保持するが、現行仕様ではない。

## Removed

- 旧 v2.3 の `invoke_profile` HTTP Prefix API / run polling overlay（`/p/{id}/v1/runs`）を現行実行経路から削除する。
- Profile ごとの独自 agent loop、child-session orchestration、独自 progress store、独自 Kanban、独自 cron scheduler を削除する。
- `message_agent` を patch して Discord の一般 session に注入する方式を削除する。
- oci-hermes が Hermes `state.db` を直接 write する registry/session mirror を削除する。
- Profile を二重管理する second source of truth、Profile 別 Gateway、固定 Port を削除する。
- custom `POST /p/{id}/v1/runs` を specialist continuity の代替にしない。

## Replaced by Hermes

| v2.3 overlay | v3.0 native owner |
|---|---|
| Profile-scoped pseudo-agent | Hermes Profile = Bot |
| session/memory/child-run wrapper | Hermes session, memory, Bot Mode, Bot Chat |
| short synchronous cross-profile call | Hermes `delegate_task`（fresh context）または native Bot Chat message |
| long-running multi-agent coordinator | Worker Profile + Hermes Kanban |
| cron wrapper/scheduler | Hermes cron engine |
| route/process fan-out | Hermes Multiplex Gateway と profile routes |
| profile-level MCP/skill/tool loader | Hermes profile-scoped MCP、skills、toolsets |
| machine boundary sidecar RPC | `hermes peer` |

## Retained

- 単一 Hermes Multiplex Gateway と fail-closed route policy。
- Calendar、Mail、Researcher、Analysis、Librarian、Ops、Discussion、Briefing の domain separation。
- Calendar delete、Mail send、Credential、Profile/Channel 変更に対する approval と least privilege。
- `discussion` と `discussion_moa` の分離。後者は MoA-only、業務 credential なし、Discord binding なしとする。
- Shared Reference Service。ただし役割は Cross-Bot Resource Identity Registry に限定し、会話・memory・本文を複製しない。
- Cursor/OpenCodex provider plugins、model alias、classification ceiling、audit、redaction、security gates。
- Hermes CLI を包む薄い control-plane wrappers（Policy、validation、preview、apply、rollback）。Hermes runtime の再実装は行わない。
- v2.3 と v2.1 の要件書を歴史資料として保存すること。

## Changed

### Specialist communication

- Desktop の persistent specialist（Calendar、Mail）は Hermes native `message_agent` と Bot Chat を使う。session title が `Bot Chat` であることを確認し、同じ Bot Chat を再利用する。
- Discord の General から persistent specialist へ送る場合は oci-hermes の `message_specialist` bridge を使う。bridge は target、caller、classification、timeout、result size を policy で検証し、公式 CLI のみを実行する。
- 公式 delivery は次の形に固定する。

```text
hermes -p TARGET chat --in ~ -c "Bot Chat" --create-if-missing -Q --query-file FILE
```

- `message_specialist` は state DB を書かず、agent loop を起動せず、最小結果と監査 metadata だけを返す。

### Routing

- 軽い処理は General 自身、短く独立した処理は `delegate_task`、依存・再起動・レビュー・human approval・長時間処理は Worker + Kanban へルーティングする。
- `discussion_moa` は `delegate_task` の経路からも隔離する。
- `hermes peer` は machine/gateway boundary のみで使用し、同じ OCI 内の Profile RPC の代替にはしない。

### Policy and capabilities

- canonical policy は `policy/profiles.yml`、`policy/permissions.yml`、`policy/capability-expectations.yml`、`policy/governance.yml` とする。
- Hermes の profile config、toolset、skills、MCP、model pin は runtime の正本であり、oci-hermes は policy をレンダリング・検証する。
- runtime capability inventory を起動時と変更時に確認し、期待外の tool、MCP、skill、credential、egress は fail-closed にする。

## Security impact

改善される点：

- 旧 HTTP run endpoint、URL/API key の入力、独自 polling、暗黙 fallback を廃止し、Hermes の認証・session・Bot Chat continuity を利用する。
- Calendar/Mail の continuity は同一 Bot Chat に置かれ、別 run DB や body mirror にコピーされない。
- Worker は kanban capability のみを持ち、business credential を持たない。General も raw shell、host root、Google/Gmail credential、Obsidian write を持たない。
- `state.db` の同時書き込み競合を oci-hermes が作らない。Hermes 所有データは Hermes の locking と restart semantics に任せる。
- すべての routing、delegation、CLI target、Cron delivery に caller/target policy と監査を適用する。

維持する制約：

- Profile は論理分離であり OS sandbox ではない。raw shell、任意 file、悪意ある plugin を許可しない。
- Prompt instruction は権限境界ではなく、Toolset、MCP、network、secret scope、approval、route guard が強制境界である。
- 外部本文、mail、web、attachment は untrusted data のままであり、モデル出力から secret、本文、internal reasoning を監査へ保存しない。
- セキュリティを緩和する fallback、無制限 delegation、未承認 tool installation は追加しない。

## Data migration

1. Hermes 0.21.2 を指定 commit で provision し、既存 profile home をバックアップする。
2. v2.3 の Profile 定義を `policy/profiles.yml` と capability expectations に写像する。legacy `api_profile`、run path、session mode、invocation mode は移行しない。
3. 各 Profile の Hermes-native `config.yaml`、SOUL、toolset、skills、MCP、model pin を生成し、General/Worker/Specialist の capability inventory を取得する。
4. Calendar と Mail の既存 conversation/session は対象 Bot Chat の title と profile scope を確認してから再利用する。Bot Chat でない旧 session は自動結合せず、必要な continuity は user-approved summary として新しい Bot Chat に移す。
5. 旧 run/result、polling 状態、独自 session mirror、`state.db` の oci-hermes 管理レコードは runtime に import しない。必要な audit は redacted append-only export として保持する。
6. Shared Reference は resource ID、type、provenance、classification、state の最小 identity record だけを移す。Calendar/Mail の本文と token は移さない。destructive action 前には外部正本を再取得する。
7. Cron は Hermes cron job として再登録し、target、delivery、classification ceiling を固定する。旧 scheduler の checkpoint をコピーしない。
8. Worker Kanban は Hermes の `~/.hermes/kanban.db` で新規初期化し、未完了 work item は idempotency key と audit を確認してから human-approved に再登録する。
9. 旧 route と旧 bridge を無効化し、staging で isolation、calendar continuity、Discord/Desktop dispatch、Kanban restart、runtime inventory を実行する。

## Rollback

- Rollback unit は version set（Hermes pin、oci-hermes policy/config hash、plugin bundle、model aliases）とし、単一ファイルだけを混在させない。
- v3.0 apply 前に Hermes profile config、policy、routes、Cron definitions、Shared Reference metadata の redacted snapshot を保存する。
- preflight または E2E が失敗したら、Hermes config/routes と policy snapshot を atomic restore し、Hermes native process を再起動する。旧 v2.3 runtime endpoint を自動 fallback として再有効化しない。
- Calendar/Mail の新しい Bot Chat session を v2.3 の別 run history に逆変換しない。rollback 後は last known good Bot Chat snapshot へ戻し、未送信 draft と external side effects を明示的に検査する。
- Kanban work は idempotency key、lease、audit を確認して重複実行を防ぐ。完了済み external action を巻き戻すと主張せず、再取得と human review を要求する。
- rollback 実施者、理由、snapshot hash、影響 Profile、未解決 task を audit に記録する。
