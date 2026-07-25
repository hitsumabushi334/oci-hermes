# Architecture Review Record

## Review scope

v2.3要件に対するBounded Context、Trust Boundary、Failure Isolation、Configuration
Atomicity、Model Provider境界、OCI運用性を、実装成果物全体に対して再審査した。

## Outcome

実装着手を妨げる設計上の未解決事項はない。Production PromotionはPhase 0の実機
契約試験を通過するまで不可とする。

## Findings resolved

### AR-01 Dynamic Provider Header assumption

- Severity: High
- Problem: 初期Adapter契約がModel AliasとData Classificationの動的Headerを必須と
  していたが、固定Hermes Provider Pluginからの伝搬は契約で保証されていなかった。
- Resolution: OpenAI Request本文の`model`を認定Policy Aliasの唯一の正本とした。
  Headerは防御層として任意にし、欠落時も権限を拡張しない。Provider呼出前のProfile
  Model Policy GuardとAdapter Certification Catalogを分離した。
- Evidence: [Model Policy Guard](../cursor/model-policy.md)、
  [Adapter OpenAPI](../api/cursor-adapter.openapi.yaml)、
  `test_cursor_policy_transport.py`

### AR-02 Mutable upstream baseline

- Severity: High
- Problem: ProxyとCursor CLIを固定する方針はあったが、初期Baselineに具体的な
  Version/Commitがなかった。
- Resolution: `cursor-api-proxy` v1.2.0 /
  `74aa005bd89390c156a8681a96f6c9655521cbde`、Cursor Agent CLI
  `2026.02.27-e7d2ef6`をDependency Lockへ固定した。Patch後Artifactには別途
  Commit、SBOM、Checksumを保存する。
- Evidence: [versions.lock.yml](../versions.lock.yml)、
  [Proxy patch](../cursor/proxy-patch.md)、`test_version_pins.py`

### AR-03 Split-host systemd coupling

- Severity: Medium
- Problem: 通常UnitのAdapterがLocal Proxyを`Requires`しており、x86 MicroへProxyを
  分離した場合に起動できなかった。
- Resolution: x86 fallback用drop-inでLocal `Requires`を解除し、A1 Loopback mTLS
  Tunnelへ接続する。Adapter/Proxyを同時実行1、Proxyを850MiBに制限した。
- Evidence: [x86 fallback](../deployment/x86-fallback.md)、
  `test_deployment_contracts.py`

### AR-04 Calendar approval mismatch

- Severity: Medium
- Problem: 予定作成のBehavior Caseが、要件上のPreview義務をApproval義務として
  扱っていた。
- Resolution: 作成はPreviewを必須Factとし、削除と参加者変更だけをApproval必須に
  維持した。
- Evidence: `testing/profile-behavior-cases.yml`、`permissions.yml`

## Architecture conformance

| Attribute | Result | Evidence |
|---|---|---|
| Standard Hermes reuse | conformant | Agent Loop、Session、Gateway、Progress、Cron、MoAをNon-goal化 |
| Profile isolation | conformant | Tool Registry、Credential Scope、Route Guardの三層 |
| Failure isolation | conformant | Cursor Aliasだけ停止、Reference更新停止、Profile単位quarantine |
| Configuration atomicity | conformant | `validate → render → plan → apply → verify → commit`とSnapshot |
| Data egress | conformant | Classification Guard、Alias上限、RESTRICTED deny |
| MoA boundary | conformant | `discussion_moa`内部専用、Hermes標準`moa`のみ |
| Operations | conformant with gate | A1 Phase 0、x86 soak、rollback、WAL restoreをPromotion条件化 |

## Residual validation gates

次は設計欠陥ではなく、対象Binaryと資格情報を使う環境試験でのみ解消できる。

1. Hermes固定commitでProvider Pluginが発見され、Policy AliasがAdapterまで
   byte一致すること。
2. Cursor CLI固定buildのARM64起動、API Key認証、Ask Mode。
3. Patch後ProxyのSanitize `telemetry-only`が本文をbyte-preservingにすること。
4. `none | auto | required | named`、SSE、Tool Result往復のCanary Contract。
5. A1再起動、SQLite WAL復旧、x86 Microの20+20 soakとRSS上限。

いずれかに失敗した場合はCursor Aliasまたは対象Profile Routeだけをfail-closedで
無効化し、Hermes Core Forkや暗黙Provider Fallbackを回避する。
