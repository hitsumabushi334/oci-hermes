# 既知の問題

未修正の問題を記録します。直したら、その PR で該当する節を削除してください。

## 7つのプラグインで、ツールの引数がモデルに伝わらない

- 状態: 未修正（2026-12-23 に `master` の `9f82590` で確認）
- 同じ原因の修正例: Calendar（[#49](https://github.com/hitsumabushi334/oci-hermes/pull/49)）

### 症状

モデルには引数のないツールに見えます。モデルは引数名を推測するか、何も渡さずに呼び出すため、
必須の引数があるツールは失敗します。Calendar では `calendar tool failed: KeyError` になりました。
`ops_health` のように引数なしで使えるツールは動きます。

Calendar 以外は、登録内容の確認だけをしています。個々のツールの失敗は再現していません。

### 原因

固定版の Hermes 1.0.0 は、`register_tool` に渡した `schema` のうち `description` と
`parameters` だけをモデルに送ります。次のプラグインは `properties` や `required` を
`parameters` に入れず、`schema` の直下に書いています。

| プラグイン | 該当するツール |
|---|---|
| `secretary_mail` | `mail_list_recent`、`mail_get`、`mail_draft_create`、`mail_send`、`mail_delete`、`mail_resolve_reference` |
| `secretary_librarian` | `librarian_note_create`、`librarian_note_read`、`librarian_note_update`、`librarian_note_delete`、`librarian_sync` |
| `secretary_ops` | `ops_health`、`ops_metrics`、`ops_logs`、`ops_runbook`、`ops_restart_request`、`ops_restart_status` |
| `secretary_control_plane`（Bot Admin） | `preview_*` と `apply_*` の全18ツール |
| `secretary_pi` | `pi_worktree_create`、`pi_status` |
| `secretary_shared_reference` | `shared_reference_create`、`shared_reference_resolve`、`shared_reference_revoke`、`shared_reference_list_recent` |
| `secretary_artifacts` | `artifact_register`、`artifact_resolve`（ほかの2ツールは正常） |

`secretary_web_search` と `shared-wiki` は、確認用の環境で読み込めず未確認です。

### 直し方

`register()` で、`description` 以外を `parameters` に入れて渡します。

```python
schema={
    "description": schema["description"],
    "parameters": {key: value for key, value in schema.items() if key != "description"},
},
```

テストは `tests/test_hermes_plugins.py` の
`test_calendar_schemas_tell_the_model_which_arguments_to_send` を参考にしてください。

### 直す前に確認すること

直すと、これまで失敗していた操作が実際に動き始めます。メールの送信と削除、ノートの削除、
サービスの再起動依頼、Bot Admin の `apply_*` が含まれます。次の順で進めてください。

1. プラグインごとに PR を分ける。
2. 承認と権限の制限が効くことを、本番に入れる前に確認する。
3. 引数が届くようになって初めて表に出るバグを、実際の操作で確認する。Calendar では、
   引数の修正後にさらに3件見つかりました（[#50](https://github.com/hitsumabushi334/oci-hermes/pull/50)、
   [#51](https://github.com/hitsumabushi334/oci-hermes/pull/51)、
   [#52](https://github.com/hitsumabushi334/oci-hermes/pull/52)）。
