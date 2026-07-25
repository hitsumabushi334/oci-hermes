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
