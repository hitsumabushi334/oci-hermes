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
- `shared_reference/`: searchable SQLite references, operation ledger, tombstones
- `jobs/`: event-end-plus-two-local-calendar-days retention job
- `schemas/`: five tool input contracts
- `tests/`: Calendar Agent contract and domain tests

外部Google Calendarへの接続はProviderアダプター境界（`calendar_adapter/protocol.py`）に
実装する。現在の`FakeCalendarProvider`は再現性のあるテスト・ローカル開発用であり、認証情報を
リポジトリへ保存しない。

## Operation semantics

書込みはサーバー側で`operation_id`を発行でき、同じIDの再試行は冪等に処理する。Providerの
結果が不明な場合は`reconciliation_required`として記録し、成功とは報告しない。Referenceは
イベント終了日時からイベントTimezoneのローカル暦で2日経過すると通常検索から除外される。
将来Occurrenceのある繰り返し親は保持する。

## Local verification

リポジトリルートから次を実行する。

```powershell
hermes-secretary-design\.venv\Scripts\python.exe -m pytest -p no:cacheprovider tools/Calendar-agent/tests -q
```
