# Ephemeral Invocation Contract

このContractはProfile間の子Run開始時に、Registry Snapshotから生成して追加する。

```yaml
invocation_context:
  request_id: "<server-generated>"
  invocation_id: "<server-generated>"
  parent_invocation_id: null
  caller_profile_id: "<from-tool-context>"
  target_profile_id: "<from-registry>"
  config_version: 0
  config_hash: "sha256:<hex>"
  source:
    platform: discord | api | cron
    channel_id: "<server-owned>"
    thread_id: null
  deadline_at: "<RFC3339>"
  data_classification: INTERNAL
  context_reference_ids: []
  response_contract: profile-result@1
```

モデルはこのContextを変更・補完・再解釈しない。Caller、Target、Source、
Classification、Deadlineの矛盾を検知した場合はToolを実行せず
`INVALID_INVOCATION_CONTEXT`を返す。

## Completion rules

- 事実はEvidenceまたはTool結果へ対応付ける。
- Child Sessionの全文をCallerへ返さず、結論、事実、Artifact、Referenceだけ返す。
- ApprovalまたはClarificationが必要なら、待機可能な構造化状態を返す。
- Cancelを受けたら新規Tool Callを止め、`status: error`、
  `error.code: CANCELLED`を返す。
- Deadlineを超える処理を新たに開始しない。
