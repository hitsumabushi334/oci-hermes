# Calendar Agent tools

このディレクトリはCalendar Agent専用の実装を含む。Agent-facingな操作は次の5つである。

`calendar_list_events`、`calendar_get_event`、`calendar_create_event`、
`calendar_update_event`、`calendar_delete_event`

`calendar_create_event`、`calendar_update_event`、`calendar_delete_event`は、外部Calendar
Providerの変更と、検索用の最小限のSQLite Reference更新を同じ`CalendarService`が所有する。
モデルやSystem PromptがProviderとDBへ別々に書き込むことは想定しない。MCPを使う場合も、
MCPはこのサービスのProviderアダプターまたはFacadeに限定し、複合操作の調整はこの層で行う。

## Layout

- `calendar_tool/`: Agent-facing tool names and composite service
- `calendar_adapter/`: Provider protocol and deterministic fake adapter
- `shared_reference/`: Calendar-Bot-local event identity, TTL, ledger, tombstones.
  This is not the cross-bot Shared Reference Service. Intra-bot "さっきの予定"
  resolves via Hermes Session first. Cross-bot resource identity uses the
  oci-hermes Shared Reference Service. Destructive ops always re-fetch Google Calendar.
- `jobs/`: event-end-plus-two-local-calendar-days retention job
- `schemas/`: Hermes Pluginがモデルへ公開する5つの入力契約。`owner_user_id`は
  PluginがTool Contextから注入するため含めない
- `tests/`: Calendar Agent contract and domain tests

外部Google Calendarへの接続はProviderアダプター境界（`calendar_adapter/protocol.py`）に
実装する。現在の`FakeCalendarProvider`は再現性のあるテスト・ローカル開発用であり、認証情報を
リポジトリへ保存しない。

## Operation semantics

書込みは任意の`operation_id`を受け付け、省略時はToolsetがUUIDを発行する。同じ論理操作で
同じIDを再利用した場合は保存済み結果を返し、冪等に処理する。`operation_id`は認可情報ではない。
`calendar_get_event`はReference IDに加え、読取り専用の直接`external_event_id`検索を許可するが、
更新・削除には保存済みReference IDを必須とする。Providerの結果が不明な場合は
`reconciliation_required`として記録し、成功とは報告しない。Referenceは
イベント終了日時からイベントTimezoneのローカル暦で2日経過すると通常検索から除外される。
将来Occurrenceのある繰り返し親は保持する。

## Local verification

リポジトリルートから次を実行する。

```powershell
hermes-secretary-design\.venv\Scripts\python.exe -m pytest -p no:cacheprovider tools/Calendar-agent/tests -q
```
