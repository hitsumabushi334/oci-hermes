# Cursor Model Policy Guard

## Purpose

HermesのProvider Pluginをセキュリティ境界にしない。Cursor利用可否はProvider呼出前の
Runtime Classification Guard（`cursor/runtime_guard.py` の `evaluate_cursor_access`）、
Adapterの認定Alias Catalog、Tool Registryの三層でfail-closedに強制する。

## Authority chain

1. Shared Reference、Evidence Bundle、Attachment Relayは型付き
   `classification`を返す。
2. 自由入力、分類欠落、複数入力の混在は、Runtime Classification Guardが
   `CONFIDENTIAL`へ引き上げる。複数分類は最も厳しい値を採る。
3. Guardは`config/models.yml`のProfile別`selectable_aliases`とAlias別
   `allowed_classifications`を検査する。拒否時はCursor adapter/provider HTTPを0回とし、
   別Providerへ暗黙Fallbackしない。
3a. SupervisorRuntimeが書き込む`cursor.provider_availability`状態（
   `read_cursor_availability()`）で`available=false`のときは`PROVIDER_UNAVAILABLE`
   または永続化された`reason`で拒否する。状態ファイル未作成時は並行導入中とみなし
   Guard単体ではfail-openしない（分類・Alias検査は継続）。
4. `RESTRICTED`が一つでも含まれる場合は、Cursor Providerを候補から除外する。
   明示的にCursorを指定された場合も`CLASSIFICATION_DENIED`で停止する。
5. Rendererは認定Policy Aliasを、そのままOpenAI Requestの`model`へ設定する。
   Raw Cursor model IDはHermesへ公開しない。
6. AdapterはRequest本文の`model`を唯一の正本として、ローカルの署名済み
   Certification Catalogと照合する。Catalog内でだけPolicy AliasからRaw Cursor
   model IDへ変換する。

`cursor-auto@1`は`PUBLIC | INTERNAL`、`cursor-confidential@1`は
`PUBLIC | INTERNAL | CONFIDENTIAL`を上限とし、`RESTRICTED`を許可するCursor Aliasは
作成できない。

## Transport contract

Hermes 0.19.0 / commit `3ef6bbd201263d354fd83ec55b3c306ded2eb72a` の
Provider Pluginで確実に伝搬する値はOpenAI Requestの`model`である。そのため
`X-Hermes-Model-Alias`と`X-Hermes-Data-Classification`は必須にしない。

- `X-Hermes-Model-Alias`がある場合は本文`model`との一致を要求する。
- `X-Hermes-Data-Classification`がある場合は追加の縮小判定にだけ使う（typed入力より
  緩くできない）。Runtime Guardは`claimed_data_classification`として同じ規則を適用する。
- Header欠落はAdapter側で`CONFIDENTIAL`へ床上げする（PUBLIC扱いにしない）。`cursor-auto@1`は拒否され、`cursor-confidential@1`のみ通過する。改変・古いPluginも許可を拡張できない。
- AdapterはPayloadの意味から分類を推測しない。上流Guardを回避できる経路を
  Loopbackにも作らない。

動的Headerまたは`extra_body`の伝搬はPhase 0で固定commitに対する契約試験を行う。
試験に成功しても防御層としてのみ採用し、`model` Aliasを正本とする契約は維持する。
Hermes CoreのForkは行わない。

## Certification Catalog

AdapterのCatalog Entryは少なくとも次を含む。

```yaml
alias: cursor-confidential@1
raw_cursor_model: cursor-auto
max_classification: CONFIDENTIAL
capabilities: [text, tools]
provider_plugin_version: 1.0.0
adapter_version: 1.0.0
proxy_version: "<pinned>"
cursor_cli_build: "<pinned>"
hermes_commit: 3ef6bbd201263d354fd83ec55b3c306ded2eb72a
certification_record_hash: "<sha256>"
enabled: true
```

CatalogはProfile Model設定と同じ`validate → render → plan → apply → verify → commit`
経路で配布し、未知Alias、未認定Version組合せ、Hash不一致を`MODEL_NOT_FOUND`として
拒否する。

## Required contract tests

- 全10 Profileが両Cursor Aliasを選択できる。
- Requestの`model`がRaw ID、未知Alias、無効化Aliasなら拒否する。
- 任意HeaderでAliasの許可分類を拡張できない。
- `RESTRICTED`を含むTyped ContextでCursor Provider呼出が0回である。
- 分類欠落の自由入力は`CONFIDENTIAL`として扱われる。
- Hermes固定commitでAlias文字列がAdapterまでbyte一致する。
- 動的Header未対応でも通常会話、SSE、Tool Result往復が動作する。

## Dynamic model catalog

`cursor-model-<slug>@1` is the listed dynamic alias form (for example,
`cursor-model-cursor-grok-4-5-low@1`). The Adapter emits it from the authenticated proxy
`/models` catalog. It uses the proxy's display `name` (or `displayModelId`) for the readable
alias and keeps the entry's `id` as the wire target, so a display alias cannot silently execute a
different catalog entry. Legacy lowercase-hex aliases remain accepted but are no longer listed.
Runtime Guard allows the dynamic token `cursor-model-*` only for profiles that
explicitly list it and only at `CONFIDENTIAL` or stricter (never `RESTRICTED`) classification.
