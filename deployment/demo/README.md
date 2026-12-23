# Calendar デモ環境（Docker）

本番に触らずに、Calendar Profile のツール呼び出しを最初から最後まで確認する環境です。

| 部分 | 内容 |
| --- | --- |
| Hermes 本体 | `versions.lock.yml` の commit をそのまま使う |
| Profile 設定とプラグイン | このリポジトリを読み取り専用でマウントし、`runtime.config` で生成する |
| モデル | 決定的なスタブ。OpenCodex と同じポートで応答し、Hermes から届いたスキーマだけを見て引数を埋める |
| Calendar | 既定は fake。デモ用の Google カレンダーにも切り替えられる |

Discord、systemd、実モデル、OpenCodex 本体は含みません。

## 実行

```bash
docker compose -f deployment/demo/compose.yml build
docker compose -f deployment/demo/compose.yml run --rm calendar
```

一覧、作成、ID での取得、参照での取得、更新、削除を順に実行します。
全ステップが成功すると `DEMO PASSED` と表示し、終了コード 0 を返します。
コードを変更したときの再ビルドは不要です。`versions.lock.yml` か `uv.lock` を変えたら再ビルドします。

## デモ用の Google カレンダーを使う

本番のカレンダーとサービスアカウントは使わないでください。

1. デモ用のカレンダーを作り、デモ用サービスアカウントに「予定の変更」権限で共有する。
2. サービスアカウントの JSON をリポジトリの外に保存する。
3. 次の環境変数を設定して実行する。

```bash
export DEMO_CALENDAR_PROVIDER=google
export DEMO_CALENDAR_ID='<デモ用カレンダーの ID>'
export DEMO_SERVICE_ACCOUNT_FILE='<JSON の絶対パス>'
docker compose -f deployment/demo/compose.yml run --rm calendar
```

14 日後の 14:00 に「【デモ】新年会」を作成し、最後に削除します。
削除の前に失敗した場合は、予定がカレンダーに残ります。
