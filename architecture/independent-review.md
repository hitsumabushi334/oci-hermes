# Architecture Review Record

## Review scope

Hermes 0.22.4 の Provider Plugin 境界、OMP 由来の Cursor AgentService 接続、tool ownership、
streaming、credential isolation、fail-closed lifecycle を再審査した。

## Findings resolved

### AR-01 Model identity split

- Severity: High
- Problem: Cursor の表示名と wire request ID を混同すると、Hermes が Composer 2.5 を表示しても
  別モデルを実行し得る。
- Resolution: 認証済み catalog entry に display、Alias、wire ID を固定し、Run の protobuf 二 field
  へ同じ wire ID を設定する。raw ID は Hermes 境界へ公開しない。
- Evidence: [Model Policy](../cursor/model-policy.md)、`test/model-catalog.test.mjs`、
  `test/cursor-session.test.mjs`

### AR-02 Tool ownership

- Severity: High
- Problem: Cursor 組み込み Read/Shell が動作すると Hermes の承認・監査境界を迂回する。
- Resolution: Hermes request の OpenAI `tools` だけを MCP 定義へ変換する。Tool request は OpenAI
  `tool_calls` として Hermes へ戻し、同じ Run stream を suspend/resume する。
- Evidence: `test/tool-bridge.test.mjs`、`test/cursor-session.test.mjs`

### AR-03 Buffered or empty success

- Severity: High
- Problem: 応答を全量 buffer すると streaming 契約を破り、空 text の正常終了は Grok low の
  不具合を成功として隠す。
- Resolution: Connect frame ごとに SSE delta を flush し、空終了を
  `CURSOR_EMPTY_RESPONSE` として失敗させる。
- Evidence: `test/openai-sse.test.mjs`、`test/cursor-session.test.mjs`

### AR-04 Credential and lifecycle

- Severity: High
- Problem: 任意 listener の再利用や環境継承は、未知 process と token 漏えいにつながる。
- Resolution: loopback、Bearer key、strict health identity、固定 bundle hash、file-based Cursor token、
  child environment allowlist を強制する。
- Evidence: `test/auth-diagnostics.test.mjs`、`tests/test_cursor_provider_plugin.py`

## Architecture conformance

| Attribute | Result | Evidence |
|---|---|---|
| Standard Hermes reuse | conformant | Agent Loop、Session、tools、streaming transport |
| Model identity | conformant with live gate | catalog Alias と wire ID の相関 |
| Tool isolation | conformant with live gate | Hermes-only tool execution |
| Failure isolation | conformant | stable error、no implicit provider fallback |
| Credential isolation | conformant | path-only config、redacted diagnostics |
| Operations | conformant with live gate | plugin autostart、strict health、bundle check |

## Residual live gates

1. Installed Hermes Plugin が `cursor-model-composer-2-5@1` を列挙し選択する。
2. Hermes CLI 非対話モードで複数 content chunk が逐次観測される。
3. Cursor の tool request を Hermes `read_file` が実行し、その result で回答が継続する。
4. Grok 4.5 low が非空回答、または stable empty-response error のどちらかになる。
5. diagnostics に token、prompt、tool arguments、raw wire model ID が残らない。

これらは実資格情報を使う acceptance script の JSON evidence でのみ完了とする。
