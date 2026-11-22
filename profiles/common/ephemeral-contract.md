# Hermes Native Dispatch Context Contract

このContractは、分類済みのProfile dispatchで、別Botまたは別Taskへ自己完結した最小入力を渡すときに適用する。HermesのSession、Memory、Bot Chat、delegation、Kanbanが実行と状態の正本であり、oci-hermesはChild Run、独自Endpoint、独自Result Schema、Session DBを作らない。

## Dispatch context

```yaml
dispatch_context:
  request_id: "<server-generated>"
  dispatch_id: "<server-generated>"
  parent_dispatch_id: null
  caller_profile_id: "<from-tool-context>"
  target_profile_id: "<from-policy-allowlist>"
  communication_class: persistent_specialist | short_fresh_context | durable_worker
  mechanism: message_agent | message_specialist | delegate_task | kanban
  config_version: 0
  config_hash: "sha256:<hex>"
  source:
    platform: discord | desktop | cron | gateway
    channel_id: "<server-owned-or-null>"
    thread_id: null
  deadline_at: "<RFC3339>"
  data_classification: INTERNAL
  context_reference_ids: []
  result_handling: minimal_terminal_or_domain_tool_result
```

モデルはこのContextを変更、補完、再解釈しない。Caller、Target、Communication Class、Mechanism、Classification、Deadlineの矛盾を検知した場合はToolを実行せず、`INVALID_DISPATCH_CONTEXT`を返す。

## Classified dispatch rules

- Class AのPersistent specialistは、既存Canonical Bot ChatならHermes native `message_agent`、Discordまたはnon-Bot-ChatならPolicy-checked `message_specialist`を使う。会話の継続性を別DBへ複製しない。
- Class BのShort fresh-contextはHermes native `delegate_task`だけを使い、ChildのCapability、Credential、Egress、Classification ceilingを拡張しない。`discussion_moa`には送らない。
- Class CのDurable workはWorker ProfileとHermes native Kanbanを使う。依存、lease、status、idempotency、Review、Restart recoveryをKanbanへ記録し、`delegate_task`や一時Queueで代用しない。
- Dispatch引数はTargetと自己完結した最小TaskまたはMessageだけとし、URL、API Key、Token、Webhook、任意Command、state.db pathを含めない。

## Completion rules

- 事実はEvidenceまたはDomain Tool結果へ対応付ける。
- Persistent messageは最小のTerminal ResultだけをCallerへ返し、Bot Chat本文やSession全文をミラーしない。
- Domain操作は担当ProfileのTyped Tool出力、operation_id、外部正本状態を区別して扱う。外部状態未確認、Approval待ち、Timeout、部分結果を成功と表現しない。
- ApprovalまたはClarificationが必要なら、待機可能な構造化状態を返す。
- Cancelを受けたら新規Tool Callを止め、`status: error`、`error.code: CANCELLED`を返す。
- Deadlineを超える処理を新たに開始しない。
- Hermesの `state.db`、Session、Memory、Kanbanをoci-hermesやProfile独自のDBへ書き込まない。