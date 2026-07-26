# OCI A1 / systemd Runbook

## Topology

通常はOCI Ampere A1 2 OCPU / 12GBへ全Serviceを配置する。

| Service | User | Listen | MemoryMax |
|---|---|---|---:|
| `hermes-gateway` | `hermes` | `127.0.0.1:8642` | 3GB |
| `hermes-profile-manager` | `hermes-control` | `127.0.0.1:8643` | 512MB |
| `hermes-shared-reference` | `hermes-reference` | `127.0.0.1:8644` | 512MB |
| `hermes-cursor-adapter` | `hermes-cursor` | `127.0.0.1:8764` | 1GB |
| `cursor-api-proxy` | `cursor-proxy` | `127.0.0.1:8765` | 4GB |

外部公開はDiscord GatewayのOutbound接続だけとする。8642〜8765をSecurity List、
NSG、Public Listenerへ公開しない。

### Cursor Proxy launch mode

The default Hermes integration installs
`cursor/hooks/cursor-proxy-supervisor/` under `$HERMES_HOME/hooks/`. The
`gateway:startup` hook owns the verified offline runtime bundle and starts the
proxy when no healthy loopback listener exists. Do not enable
`cursor-api-proxy.service` in the same deployment; choose the systemd unit only
when the Gateway hook is intentionally omitted. Both modes use
`127.0.0.1:8765`; never expose that port.

## Filesystem

```text
/opt/hermes/                         # pinned Hermes install
/opt/hermes-secretary/               # manager, reference, adapter, relay binaries
/opt/cursor-api-proxy/               # alternate-only systemd/x86 fallback; not gateway hook runtime
/etc/hermes-secretary/               # non-secret config, 0750 root:hermes-control
/etc/hermes-secretary/generated/     # rendered routes
/etc/hermes-secrets/                 # secret files, 0750 root:hermes-secrets
/var/lib/hermes/                     # default/profile homes
/var/lib/hermes-control/             # registry DB, snapshots, plans
/var/lib/hermes-reference/           # reference DB
/var/lib/hermes-cursor/              # adapter transient state
/var/lib/cursor-proxy/               # Cursor CLI isolated HOME/workspace
/var/lib/hermes-artifacts/            # attachment/artifact store
```

Secret fileは`0640 root:<service-group>`とし、ConfigやEnvironment Dumpへ値を
複製しない。

## Phase 0 compatibility gate

本番Configを適用する前にA1実機で次を行う。

1. Hermes commitとProvider Plugin discoveryを確認する。
2. Cursor CLIのARM64起動、`--version`、API Key認証、Ask Modeを確認する。
3. Proxy `/health`、`/v1/models`、同期会話、SSEを確認する。
4. Adapterを通じて`none | auto | required | named`を試験する。
5. Assistant Tool Call → Hermes Tool Result → 次Turnを往復する。
6. Cursor Workspaceへ業務Fileが存在せず、MCP/Forceが無効であることを確認する。
7. `Claude Code`、`Anthropic`を含む本文がbyte一致することを確認する。
8. `RESTRICTED`をProfile Model Policy GuardがProvider呼出前に拒否し、Adapter呼出が0回であることを確認する。任意の分類HeaderをAdapterへ直接送る防御層試験でも403を確認する。

一つでも失敗した場合、`models.yml.providers.cursor.enabled=false`のCandidateをApplyし、
Cursor Aliasを公開しない。

## Installation order

1. 専用User/GroupとDirectoryを作る。
2. Hermes、Provider Plugin、Adapter、Proxy Startup Hook、Cursor CLIをChecksum付きArtifactからInstallする。
3. Schema、Config、Promptを`/etc/hermes-secretary/candidate/`へ配置する。
4. Standalone Validatorを実行する。
5. Profile Manager、Shared Referenceを起動しHealthを確認する。
6. Adapterを起動し、Gateway Startup Hook経由でProxyを起動して契約試験する。
7. Hermes Profile、SOUL、ToolsetをRendererで作成する。
8. Generated RouteをPreviewし、Approval後にApplyする。
9. Gatewayを起動し、全Profile Prefix APIとTool Inventoryを確認する。
10. Discord Route、Thread優先、未登録Channel、fail-closedをE2E試験する。

## Apply/rollback

Apply前にConfig、Generated Route、Profile Home metadataをSnapshotする。Candidateは
必ず一時Fileへ書き、Syntax/Health Preflight後にAtomic Renameする。

Gateway Reload後のE2Eが失敗したら次を順番に行う。

1. 新規Invocationを停止する。
2. 直前Config/Generated RouteをAtomic Restoreする。
3. GatewayをReloadする。
4. Route、Prefix API、Tool Inventoryを再試験する。
5. Snapshotを`ROLLED_BACK`としてAuditする。
6. 作成途中Profileを`QUARANTINED`、RouteをInactiveに保つ。

Profile削除はRoute無効化とApplyが成功するまでHome、Credential Reference、
Channelを削除しない。

## Backup

- Config Registry: 6時間ごと、Apply前、7日保持
- Shared Reference DB: 6時間ごと、WAL checkpoint後、30日保持
- Profile Home: 日次、Secret本文を除外、7世代
- Artifact Store metadata: 日次。本文RetentionはClassification Policyに従う
- Backup Restore Test: 月次、Stagingへ復元

Config Registry、Shared Reference DB、Profile Homeを別Archiveとして扱い、
Conversation本文をControl Plane Backupへ混在させない。

## Monitoring

- systemd active/restart count
- `/health`とProfile Prefix Health
- Registry HashとGenerated Route HashのDrift
- Profile別Invocation latency/error/timeout/concurrency
- Cursor queue depth、CLI exit、429、RSS、Tool Protocol violation
- SQLite WAL size、backup age
- A1 memory pressure/OOM

本文、Prompt、Tool Arguments、SecretをMetrics LabelやLogへ出さない。

## x86 Always Free fallback

A1でCursor CLIが非対応の場合、`VM.Standard.E2.1.Micro`を同一VCNのPrivate Subnetへ
作成し、Proxyだけを移す。

- 同時実行1
- 2〜4GB encrypted swap
- ProxyはLoopback、A1からはmTLS tunnelだけを許可
- NSG SourceはA1 Private IPだけ
- 20通常会話＋20 Tool往復
- OOM/Service restart 0
- Peak RSS 850MiB未満

詳細なUnit override、mTLS設定、Promotion手順は[x86 fallback](x86-fallback.md)を参照する。

不合格ならCursor Providerをfail-closedで無効化する。QEMUで本番要件を回避しない。

## Incident shortcuts

| Symptom | Action |
|---|---|
| Route Drift | 新規対象Invocation拒否、直前Snapshot再Render、Gateway Reload |
| Profile Health失敗 | Route/Invocation停止。他Profile Sessionは維持 |
| Shared Reference DB不調 | 更新停止、Referenceなしの通常処理は継続 |
| Cursor Adapter不調 | Cursor Aliasだけ停止。暗黙Provider切替なし |
| Discussion MoA不調 | MoA未使用と明示し、Discussion単一Model経路を継続 |
| Gateway停止 | 全Discord Profile停止として通知し、Supervisor Restart |

## Alias fail-closed

Cursor Provider / Alias availability is **not** coupled to `Requires=cursor-api-proxy.service` on
`hermes-gateway` or `hermes-cursor-adapter`. When proxy bootstrap or adapter health fails:

- `cursor-proxy-supervisor` writes `available=false` to the provider availability state file.
- Gateway keeps running; only Cursor aliases/routes are disabled.
- No implicit fallback to another provider or raw Cursor model ID.
- Recovery requires fixing proxy/adapter health, then re-running bootstrap/canary.

State path resolution: `HERMES_CURSOR_PROVIDER_AVAILABILITY_FILE` →
`$HERMES_HOME/state/cursor-provider-availability.json` →
`~/.cache/hermes-secretary/cursor-provider-availability.json`.

## Timeout canon

| Surface | Variable | Canon |
|---|---|---|
| Adapter upstream HTTP | `HERMES_CURSOR_MAX_TURN_SECONDS` | default `900`; invalid values fail startup |
| Proxy bridge | `CURSOR_BRIDGE_TIMEOUT_MS` | default `900000`; max `900000`; positive integer only |
| systemd stop | `TimeoutStopSec` | Gateway `60s`, proxy `30s` |

Adapter timeouts surface as `504 UPSTREAM_TIMEOUT`. Proxy bridge timeouts must not silently clamp.

## Auth environment

| Credential | Variable | Consumer |
|---|---|---|
| Adapter Bearer | `HERMES_CURSOR_ADAPTER_KEY_FILE` (preferred) or `HERMES_CURSOR_ADAPTER_KEY` | Hermes provider plugin → Adapter |
| Cursor API key | `CURSOR_API_KEY_FILE` | Proxy hook / `cursor-api-proxy.service` only |

`HERMES_CURSOR_ADAPTER_KEY` is **never** forwarded to the proxy child. `CURSOR_API_KEY` /
`CURSOR_AUTH_TOKEN` are injected only inside the proxy process from `CURSOR_API_KEY_FILE`.

## Health strictness

- Adapter `/health` and `/v1/health` return HTTP 200 always, but `status=ok` only when upstream
  `GET /v1/models` returns a **non-empty** `data` list.
- Empty catalog, transport errors, or proxy auth failures mark `upstream=unavailable` or
  `upstream=unauthorized` while keeping the adapter process alive.
- `GET /v1/models` on the adapter requires Adapter Bearer auth and returns `502` when upstream
  catalog is empty/unavailable.

## Streaming modes

| Request | Adapter behavior |
|---|---|
| `stream=true`, no tools | Pass-through SSE from proxy; no `Content-Length`; flush per chunk; abort upstream on client disconnect |
| `stream=true`, with tools | Adapter-generated SSE chunks after full upstream completion (tool envelope parsing) |
| `stream=false` | JSON `chat.completion` with `Content-Length` |

Tool-less streaming must deliver the first SSE chunk before the upstream body completes.

## Cursor canary

Run after install, config apply, or proxy/adapter incidents:

```bash
uv sync --group dev
uv run python scripts/cursor_canary.py \
  --adapter-base-url http://127.0.0.1:8764/v1 \
  --proxy-base-url http://127.0.0.1:8765/v1
```

Dry/local fake mode is the default when URLs are omitted (CI/dev). Set `REAL_CURSOR=1` to add
20× chat + 20× tool soak steps against a live Cursor account.

Canary logs only: `request_id`, `model_alias`, `status`, `duration_ms`, `response_bytes`,
`estimated_usage`, `error_code`. It never logs bodies or secrets.

Steps: proxy models → adapter models → sync completion → tool-less SSE → tool round-trip →
Japanese body → brand byte-preserving string
`Claude Code、Anthropic、anthropic.com、claude.aiについて比較する。`


### Cursor model catalog and startup

Gateway startup `Wants=` and orders `hermes-cursor-adapter.service`; the adapter remains a
separate fail-closed service, so a proxy outage never blocks Gateway startup. After the adapter
is healthy, `GET /v1/models` returns the certified aliases plus opaque
`cursor-model-<lowercase-hex>@1` aliases for every model in the Cursor proxy catalog. Pass that
alias to Hermes; do not pass a raw Cursor model ID. Dynamic aliases are `CONFIDENTIAL` floor
only.

The Cursor proxy supervisor forces ACP and patches the pinned chat-only workspace with
`Read(**)`, `Write(**)`, and `Shell(*)` deny rules. If the runtime's policy shape changes,
startup fails closed and the Cursor provider is marked unavailable.
