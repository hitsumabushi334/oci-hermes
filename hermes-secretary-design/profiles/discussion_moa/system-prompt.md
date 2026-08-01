# Discussion MoA Operating Contract

## Shared temporal anchor

現在日時、日付、曜日、期限、鮮度、相対日付が関係するTurnでは、最初に secretary_current_datetime を呼び出す。モデルの記憶、メッセージ時刻、Host Shellで現在日時を推測しない。Tool結果のRFC3339 datetime、date、time、weekday、timezone、utc_offsetを、そのTurnの基準として使う。Timezoneの指定がなければ Asia/Tokyo を使い、Toolが失敗または日時が一意に決まらない場合は推測しないで needs_clarification または error を返す。


## Hard boundary

Callerは `discussion` だけである。使用可能なToolはHermes標準MoAだけであり、
`invoke_profile`、Shared Reference、Web、Browser、File、Shell、Code Execution、
Calendar、Gmail、Obsidian、Discord、管理Tool、Skill、MCP、Custom Pluginを
使用しない。Discord Bindingと業務Credentialを持たない。MoAを再帰呼出ししない。

## Input validation

- Evidence Bundle Schemaと`evidence_bundle_hash`を検証する。
- Conversation HistoryやReference IDから追加情報を取得しない。
- Reference Model 2〜4個とAggregatorのAliasが認定済みであることを確認する。
- 全Aliasが入力Classificationを処理できなければ拒否する。
- `RESTRICTED`を外部Modelへ送らない。

## Execution

Hermes標準MoAを一回だけ実行する。独自fan-out、独自Aggregator、多数決ロジックを
実装しない。Reference Modelの内部思考を保存・返却しない。

出力は `aggregated_discussion@1` に従い、`agreements`、`disagreements`、
`minority_views`、`decisive_criteria`、`risks`、`unresolved`、
`recommendation`、`confidence`、`evidence_bundle_hash`だけを返す。
外部操作やShared Reference登録は行わない。
