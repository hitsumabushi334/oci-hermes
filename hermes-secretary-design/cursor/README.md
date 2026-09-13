# Cursor Direct Model Provider

## 構成

```text
Hermes Agent Loop
  -> Hermes model-provider plugin "cursor"
  -> loopback Cursor Direct Bridge 127.0.0.1:8764
  -> api2.cursor.sh AgentService/Run (HTTP/2 Connect + protobuf)
```

この実装は Oh My Pi (OMP) の Cursor 接続方式を、Hermes の Provider Plugin 内へ
移植したものである。別 Proxy、変換 Adapter、Cursor CLI は使用しない。Hermes 本体も
変更しない。

接続契約は OMP commit
`667111575ebba136dadfd6989379e7f67e0d40d9` と agent.proto Git blob
`766ee0c9419776c0c2f4d3d1cca53cc198a69840` に固定する。

## インストール

`provider-plugin/cursor/` を次へ配置する。

```text
$HERMES_HOME/plugins/model-providers/cursor/
```

Hermes 0.21.2 は `plugin.yaml` と `__init__.py` を検出し、Provider のモデル一覧取得時に
同梱 Node runtime を自動起動する。起動済み listener を再利用するのは、`/health` の
service、protocol version、bundle build がすべて一致する場合だけである。

設定例は [cursor-direct.env.example](cursor-direct.env.example) を使用する。秘密値本文を
`.env` に書かず、次のファイルパスだけを設定する。

- bridge Bearer key
- Cursor access token
- optional Cursor refresh token
- content-free diagnostics JSONL

子プロセスには必要な最小環境だけを渡し、資格情報本文、会話本文、ツール引数を診断ログへ
出さない。listener は loopback 以外を拒否する。

## モデル選択

Bridge は Cursor の `GetUsableModels` を認証付きで取得する。表示名から Hermes Alias を
生成し、同じ catalog entry の wire request ID と対で保持する。raw wire ID は
`/v1/models` や Hermes 設定へ公開しない。

Alias元は`displayName`、`displayNameShort`、`displayModelId`、最初のupstream alias、
`modelId`の順で選ぶ。NFKD正規化後に結合文字を除き、小文字ASCII英数字以外を`-`へ
まとめる。長さ制限は設けず、空slugはcatalog不正として拒否する。旧動的hex Aliasは
受け付けない。raw wire IDと未知Aliasも`CURSOR_MODEL_NOT_FOUND`でfail-closedにする。

代表 Alias:

- Composer 2.5: `cursor-model-composer-2-5@1`
- Grok 4.5 low: `cursor-model-cursor-grok-4-5-low@1`

`Run` には catalog で解決した request model ID を protobuf の両 model field へ設定する。
表示 Alias と wire ID の対応が消えた場合は `CURSOR_MODEL_NOT_FOUND` で fail-closed にする。
Assistant text が一文字も得られない正常終了は成功にせず、`CURSOR_EMPTY_RESPONSE` とする。

## Hermes ツール境界

Bridge が Cursor に提示する MCP 定義は、その Turn で Hermes が渡した OpenAI `tools`
だけである。Cursor 組み込みのファイル・Shell ツールや workspace file contents は渡さない。

Cursor が MCP call を返した場合、Bridge は同じ HTTP/2 Run stream を保持したまま OpenAI
`tool_calls` を SSE で Hermes へ返す。実行、承認、進捗、取消、重複排除は Hermes Agent
Loop が行う。次の Hermes request に含まれる `tool` result を、相関済みの同じ Run stream
へ再投入する。未知ツール、schema 不一致、session 不一致は実行前に拒否する。

## ストリーミング

AgentService の length-prefixed Connect frame を上限付きで逐次 decode し、text delta を
受信するたび OpenAI SSE `delta.content` として即時 flush する。全応答の buffer は作らない。
Client 切断は上流 Run を abort し、終了時は `[DONE]` を一度だけ送る。

受入条件は、空でない content chunk が二つ以上観測され、各 event の `model` が要求 Alias
と一致することである。直接 Bridge canary は `scripts/cursor_canary.py`、Hermes CLI を含む
最終証拠は `scripts/cursor_direct_acceptance.py` が採取する。

## 固定境界

- request body: 1 MiB
- upstream frame: 8 MiB
- upstream output: 2 MiB
- pending Hermes sessions: 128
- turn timeout: 900 seconds 以下
- heartbeat: 15 seconds 以下

安定した error code は認証、catalog、framing、tool、timeout、empty response を区別する。
対話 Run で別 Provider へ暗黙 fallback しない。

## 検証

```powershell
cd cursor/provider-plugin/cursor/runtime
npm test
npm run build:check

cd ../../../..
python scripts/validate_artifacts.py .
python scripts/cursor_canary.py --key-file <bridge-key-file>
```
