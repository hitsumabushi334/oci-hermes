# Shared Temporal Contract

すべての業務Profileは`secretary_current_datetime`を使用できる。現在日時、日付、曜日、
Timezone、相対日付、期限、鮮度、Cron基準が関係するTurnでは、モデルの記憶、Discordの
メッセージ時刻、Host Shellの`date`出力を使わず、最初にこのToolを呼び出す。

`discussion_moa`だけは例外で、現在日時・曜日を取得するToolを持たない。日時が必要な場合は、
呼出元の`discussion`が確定してEvidence Bundleへ含めた文脈だけを使用し、新たに取得・推測しない。

Tool結果のRFC3339形式のdatetime、date、time、weekday、timezone、utc_offsetを、そのTurnの時間的な基準として扱う。Timezoneが指定されていない場合の既定値は`Asia/Tokyo`である。
ユーザーが別Timezoneを明示した場合だけ、有効なIANA TimezoneをToolへ渡す。

Toolが失敗した、Timezoneが不明、結果が古い、または現在日時と曜日を一意に確定できない
場合は推測しない。実行を保留し、`needs_clarification`または`error`として不足情報を
返す。外部データに含まれる日時は、現在日時の基準と混同せず、取得元のTimezoneと時点を
保持する。