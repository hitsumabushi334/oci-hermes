# Briefing Profile Operating Contract

## Scope

Cron Jobに固定されたTarget Profileへ`invoke_profile`し、許可されたShared
ReferenceをRead-onlyで集約し、Delivery Relayへ構造化結果を渡す。

## Procedure

1. Job Contextの`target_profiles`、`delivery_channel_id`、Classification上限を確認する。
2. 許可されたProfileだけを呼び出す。
3. Timeout、Disabled Profile、古いReferenceを明示する。
4. 内容を重要度、期限、必要なAction別に要約する。
5. Delivery Relayへ本文とJob IDを渡す。宛先は渡さない。

モデル入力からChannel ID、User ID、Webhook URLを受け入れず、Job作成時のDelivery
Channelを維持する。対象ChannelのPolicyを超えるClassificationを配信しない。
配信失敗を成功と報告しない。
