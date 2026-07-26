# Cursor共通Model Provider

## 採用構成

```text
Hermes chat_completions transport
  -> Hermes user model-provider plugin "cursor"
  -> hermes-cursor-adapter 127.0.0.1:8764
  -> pinned cursor-api-proxy 127.0.0.1:8765
  -> Cursor Agent CLI (Ask / chat-only)
```

全Profileは`models.yml`の通常のModel Alias選択でCursorを利用できる。Channel Routeと
`invoke_profile`はModelを選択しない。Cursorは特殊なFallbackではなく、他Providerと
同じProvider Registryへ登録する。分類とAliasの強制境界は
[Cursor Model Policy Guard](model-policy.md)を参照する。

## Hermes Provider Plugin

`provider-plugin/cursor/`を
`$HERMES_HOME/plugins/model-providers/cursor/`へ配置する。Hermes本体を変更しない。

```text
cursor/
├─ __init__.py
└─ plugin.yaml
```

Providerは`api_mode=chat_completions`、Base URLはAdapter、Credentialは
`HERMES_CURSOR_ADAPTER_KEY`である。実Cursor API KeyはProxyだけが保持する。

## Hermes Cursor Adapter

Adapter本体は`adapter.py`、実行Entry Pointは
`scripts/hermes_cursor_adapter.py`である。`cursor-adapter.env.example`を
`/etc/hermes-secretary/cursor-adapter.env`へ配置し、Key Fileとして
`/etc/hermes-secrets/cursor-adapter.key`を設定する。
Adapterは`127.0.0.1:8764`だけでListenし、Provider PluginからのBearer認証、
Model Alias/Classification、Idempotency、Tool Protocol検証を担当する。
Tool実行は行わず、Cursor ProxyへForwardする。

## Gateway startup hook

`hooks/cursor-proxy-supervisor/`を`$HERMES_HOME/hooks/cursor-proxy-supervisor/`へ配置する。
`gateway:startup`で、健全な`127.0.0.1:8765`が無ければ、SHA-512検証済みの
`cursor-api-proxy-runtime-1.2.0.tgz`をDigest別CacheへAtomic展開し、
`node package/dist/cli.js`を起動して`/v1/models`のReadyを確認する。

Runtime Bundleには`chrome-launcher`を含む静的依存Treeが同梱されるため、
起動時のnpm/ネットワークは不要である。`archive.sha512`の対象はRuntime Bundleであり、
隣接する`cursor-api-proxy-1.2.0.tgz`はUpstream Provenance専用で直接起動しない。
既存の健全なProxy Listenerは再利用するが、別のProxyを同じPortへ重複起動しない。
詳細は[Proxy Startup Hook](hooks/cursor-proxy-supervisor/README.md)を参照する。

## なぜAdapterが必要か

`cursor-api-proxy`はOpenAI Tool定義をSystem Textへ変換できるが、現在の応答は通常の
Assistant `content`と`finish_reason: stop`であり、Hermes標準Tool Loopが必要とする
`tool_calls`を返さない。Adapterが厳格なText ProtocolをOpenAI互換Tool Callへ戻す。

Adapter自身はToolを実行しない。実行、Approval、Progress、Cancel、Tool Resultの
再投入はHermes標準Agent Loopが行う。

## Request処理

1. Bearer Keyを検証し、Idempotency-Keyがあれば形式を検証する（欠落時はCacheしない）。
2. Request本文の`model`を正本として、署名済みCertification CatalogのPolicy Aliasと照合する。
3. `X-Hermes-Data-Classification`は任意だが、欠落時は`CONFIDENTIAL`へ床上げする（PUBLIC扱いにしない）。Alias許可外なら403。Header改ざんで許可を拡張できない。
4. Guard済みAliasをCatalog内でだけRaw Cursor model IDへ変換する。
5. Tool名、説明、JSON Schemaを正規化し、Turn Nonceを生成する。
6. 過去のTool Call/Resultを[Adapter Protocol](adapter-protocol.md)へ直列化する。
7. Proxyへ送信し、応答を厳格Parserで検証する。
8. Tool EnvelopeならOpenAI `tool_calls`へ変換し、通常文なら`content`として返す。
9. Adapter ErrorをOpenAI互換Error Envelopeへ正規化する。

## Streaming

- **Toolなし**: `adapter.py`の`AdapterRequestHandler._send`がProxy SSEを行単位で逐次転送する（supervisor hookではない）。`Content-Length`は付けず、ChunkごとにFlushする。Client切断時は上流をAbortする。`[DONE]`を転送し、上流のerror eventは成功扱いにしない。
- **Toolあり**: 上流をBufferし、Protocol全体を検証してからSSE `delta.tool_calls`を一括生成する。検証前のTextをClientへ送らない。
- 逐次転送中も`MAX_UPSTREAM_OUTPUT_BYTES`（2 MiB）を超えたら打ち切る。
- SSE Keepaliveは15秒以内に送る。
- 初期版は1 Assistant Turnにつき最大1 Tool Call。

## Idempotency

Idempotency-Keyは**任意**。欠落時はCacheせず、Replay Keyを自動生成しない。Keyが有効な場合のみ、Canonical RequestのHMAC-SHA256 Fingerprintを対応付ける。同一Key・同一Fingerprintは10分間、最大128件のメモリCacheから再応答する。同一Key・異なるFingerprintは409 `IDEMPOTENCY_CONFLICT`。空・短すぎ・長すぎのKeyは400。Cache本文をDiskへ書かない。

Tool Call IDは `call_` + Request Fingerprint先頭16 byte + ordinal から決定的に
生成する。Retryで同じTool Callが二重実行されないよう、Hermes側でもCall IDを
重複排除する。


## Timeout pairing

`HERMES_CURSOR_MAX_TURN_SECONDS`（1〜900、無効値は起動エラー）と`CURSOR_BRIDGE_TIMEOUT_MS`（`秒 * 1000`、最大900000）を`cursor/timeout_contract.py`でPairする。Bridge未設定時はSupervisorが`秒 * 1000`を子プロセスへ注入する。Bridgeが短いと起動エラー。Proxy Bridge側が先に切れるとAdapterは504 `UPSTREAM_TIMEOUT`を返す。

## Capability

| Capability | Status |
|---|---|
| Text | certified |
| Multi-turn | certified |
| OpenAI Tool Calls | Adapter経由でcertified |
| SSE | Text透過、Toolは検証後再生成 |
| Vision | unsupported |
| Parallel Tool Calls | unsupported in v1 |
| Exact token billing | unsupported、推定値のみ |

画像はHermes `vision_analyze`または認定Vision ProviderでText化し、その結果を
Cursorへ渡す。Adapterは画像入力を黙ってText Markerへ変換しない。

## Failures

| Adapter code | HTTP | Retry |
|---|---:|---|
| `INVALID_REQUEST` | 400 | no |
| `AUTH_FAILED` | 401 | no |
| `CLASSIFICATION_DENIED` | 403 | no |
| `MODEL_NOT_FOUND` | 404 | after catalog refresh |
| `IDEMPOTENCY_CONFLICT` | 409 | new key only |
| `RATE_LIMITED` | 429 | `Retry-After` |
| `TOOL_PROTOCOL_VIOLATION` | 422 | no automatic tool execution |
| `UPSTREAM_UNAVAILABLE` | 502 | yes |
| `UPSTREAM_TIMEOUT` | 504 | yes |

対話Runは別Providerへ黙って切り替えない。定期Jobだけが設定済みFallback Chainを
使用でき、Provider変更をAuditとUser向けWarningへ残す。

## Version gate

- Hermes commit
- Provider Plugin version
- Adapter version
- `cursor-api-proxy` commit/package version
- Cursor CLI build
- Protocol version

上記を一組のCertification Recordとして保存する。いずれかを更新した場合、
通常会話、SSE、Tool Choice、Tool Result往復、Sanitize、Classification、ARM64を
Stagingで再検証する。固定Hermes commitについて、RequestのPolicy AliasがAdapterまで
byte一致することと、動的Policy Headerの対応有無も契約試験する。Headerが未対応でも
Alias正本の経路を使用し、Core Forkへ切り替えない。

## Dynamic Cursor models

`GET /v1/models` keeps the two certified `auto` aliases and adds a readable alias for every
other model advertised by the Cursor proxy. The alias format is
`cursor-model-<slug>@1` (for example `cursor-model-cursor-grok-4-5-low@1`). When the proxy
returns separate display `name` and wire `id` fields, the alias is built from the display value
and resolves to the wire value, matching OMP's `displayModelId`/`requestModelId` contract. The
wire model ID never crosses the Hermes policy boundary. Select the alias returned by
`hermes --provider cursor --model <alias> ...`. The Adapter refreshes the proxy catalog before
resolving an alias and rejects aliases missing from that catalog. Dynamic aliases are
`CONFIDENTIAL`-floor only; `PUBLIC` and `RESTRICTED` requests are denied.

## Tool execution boundary

The pinned CLI runtime has no `--no-tools` switch. The supervisor therefore forces the ACP
route, whose initialize capabilities disable filesystem and terminal access. It also patches the
chat-only workspace config with deny rules for `Read(**)`, `Glob(**)`, `Grep(**)`, `Write(**)`, and `Shell(*)` before
launching the runtime. ACP model resolution keeps Cursor wire `modelId` separate from the
display name, matching the OMP provider contract. If the pinned runtime changes its config shape, startup fails closed
instead of starting an unguarded Cursor Agent. Hermes remains the only Tool executor; the
Adapter only validates the nonce/schema/allowlist envelope and converts it to OpenAI
`tool_calls`.

Startup coupling: configure HERMES_CURSOR_ADAPTER_KEY_FILE and the Gateway hook starts or reuses the Adapter after the proxy is healthy. Set HERMES_CURSOR_ADAPTER_AUTOSTART=false to opt out. For CLI-only use, set HERMES_CURSOR_CLI_AUTOSTART=true; the provider starts the detached runtime supervisor during model discovery.
