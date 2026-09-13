# Cursor Direct Model Policy

## Authority chain

1. Hermes の Profile Model Policy が利用可能な Alias と分類上限を決める。
2. `RESTRICTED` を含む入力では Cursor Provider を呼ばない。
3. OpenAI request の `model` は Hermes Alias の正本であり、raw Cursor wire ID を受け付けない。
4. Direct Bridge は認証済み `GetUsableModels` catalog 内だけで Alias を wire ID に解決する。
5. Cursor が返した tool request は Hermes Agent Loop が検証・実行する。

Composer 2.5 の認定 Alias は `cursor-model-composer-2-5@1` である。動的 Alias は
`cursor-model-<display-slug>@1` の形式とし、`config/models.yml` で明示された
`PUBLIC | INTERNAL | CONFIDENTIAL` の範囲だけを許可する。`RESTRICTED` を許可する Alias は
作成しない。

## Transport contract

Hermes 0.21.2 / commit `939e45c91d751fadd94dcd1b873ac3cb44846213` の Provider
Plugin が Bridge へ追加する request field は `hermes_session_id` だけである。分類、資格情報、
raw model ID を request body の補助 metadata で上書きしない。

Provider は次を固定する。

- `api_mode=chat_completions`
- `base_url=http://127.0.0.1:8764/v1`
- `stream=true`
- `supports_native_tools=true`
- `native_tools_via=hermes_openai_tool_loop`

Bridge は streaming を無効化した request を拒否する。別 Provider への暗黙 fallback、非
loopback listener、未知 bundle の再利用も拒否する。

## Model catalog integrity

Catalog entry は表示名、Hermes Alias、wire request model ID を一つの immutable record として
保持する。Alias は表示名から作るが、Run へ設定する ID は同じ record からだけ取得する。
重複表示名は安定した suffix で分離し、refresh 後に対応が変わった Alias は実行しない。

`Run` request では OMP の契約どおり model ID を protobuf の primary field と metadata field
へ同じ値で設定する。これにより表示名だけが Composer 2.5 で実際は別モデル、という選択を
防ぐ。

## Tool boundary

Cursor へ公開する tool catalog は Hermes request の `tools` から生成する。Cursor 組み込み
ツール、業務 workspace、ローカル file content は送らない。Tool call ID、session ID、tool
name、arguments schema を相関し、同一 Run stream の suspend/resume で結果を返す。

未知ツール、別 session の result、重複 result、不正 JSON は upstream 再開前に fail-closed
とする。ツール副作用の承認境界は Hermes のまま維持する。

## Required evidence

- Composer 2.5 Alias が `/v1/models` と全 SSE event で一致する。
- Grok 4.5 low が空なら成功ではなく `CURSOR_EMPTY_RESPONSE` になる。
- Assistant text が複数 SSE content chunk として到着する。
- Cursor の request が Hermes tool を呼び、Hermes の tool result で同じ Run が継続する。
- Cursor 組み込み Read/Shell を公開・実行しない。
- raw wire model ID、token 本文、prompt 本文を診断ログへ出さない。
