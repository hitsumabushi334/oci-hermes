# Hermes Secretary v2.3 実装設計パッケージ

本パッケージは `hermes_secretary_requirements_v2_3.md` を実装へ移すための
機械可読な契約、Profile Prompt、Toolset、API、運用設計をまとめたものである。
v2.1 は廃止構成の確認にだけ使用し、設計へ混在させない。

## 固定条件

- Hermes Agent: `0.19.0`
- Release: `2026.7.20`
- Commit: `3ef6bbd201263d354fd83ec55b3c306ded2eb72a`
- Cursor Direct Provider: `2.0.0`
- OMP contract: `667111575ebba136dadfd6989379e7f67e0d40d9`
- Dependency lock: [`versions.lock.yml`](versions.lock.yml)
- Gateway: 単一Multiplex Gateway、Loopback API `127.0.0.1:8642`
- Profile Invocation: 設定駆動の `invoke_profile`
- Cursor: Hermes Provider Plugin → Direct AgentService Bridge (OMP Connect/protobuf)
- Deployment: OCI Ampere A1、systemd

Hermes標準のAgent Loop、Session、Memory、Gateway、Profile Routing、Progress、
Cron、Toolset、Skill、MoAは再実装しない。

## 実装者向け入口

| 対象 | 参照先 |
|---|---|
| 全体構成・境界 | [architecture/architecture.md](architecture/architecture.md) |
| 脅威と防御 | [architecture/threat-model.md](architecture/threat-model.md) |
| 独立Architecture Review | [architecture/independent-review.md](architecture/independent-review.md) |
| 設定正本 | [config/profiles.yml](config/profiles.yml)、[config/permissions.yml](config/permissions.yml)、[config/models.yml](config/models.yml) |
| Profile Prompt | [profiles/](profiles/) |
| 独自拡張 | [extensions/extensions.md](extensions/extensions.md) |
| API | [api/](api/) |
| Cursor | [cursor/README.md](cursor/README.md) |
| OCI運用 | [deployment/runbook.md](deployment/runbook.md) |
| 受入試験 | [testing/acceptance.md](testing/acceptance.md) |
| 要件対応 | [traceability.md](traceability.md) |

## 適用順序

1. `schemas/`でCandidate Configを検証する。
2. `config/`の相互参照とSecurity Policyを検証する。
3. Hermes Profile、SOUL、Toolsetを生成する。
4. `gateway.profile_routes`を一時ファイルへ生成する。
5. Diffと承認要否を提示する。
6. Preflight後にAtomic Renameし、GatewayをReloadする。
7. Route、Profile Prefix API、Tool InventoryをE2E検証する。
8. 失敗時は直前Snapshotへ戻す。

## ローカル検証

```powershell
uv sync --group dev
uv run pytest -p no:cacheprovider -q

uv run python scripts/validate_artifacts.py .

uv run python scripts/cursor_canary.py --key-file <bridge-key-file>
```

実際の資格情報、Discord ID、外部Resource IDは例へ記載しない。`<...>`値は
Deploy前にSecret Storeまたは環境固有Overlayで置換し、LLM Contextには渡さない。
