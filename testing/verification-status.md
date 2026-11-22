# 検証状況一覧（2026-10-09 時点）

Mock・契約テストで確認した範囲と、OCI 実環境で確認した範囲を分けて記録する。OCI 列は `tests/live_e2e_runner.py` の JSONL レポート（`HERMES_E2E_REPORT`）で更新する。レポートに `pass` がない機能は「未検証」のまま扱い、完了と記載しない。

凡例: **Mock** = fake Hermes CLI・stub registry による自動テスト（CI で実行）。**OCI** = 実ゲートウェイでの確認。Runner = `tests/live_e2e_runner.py` のケース種別（`live` は自動、`manual` は `testing/acceptance.md` の手順で人が確認、`(副作用)` は `HERMES_E2E_ALLOW_SIDE_EFFECTS=1` が必要）。

| 機能 | Mock テスト | Runner ケース | OCI |
|---|---|---|---|
| Hermes 0.22.4 pin・preflight | `test_version_pins.py`、`test_deployment_contracts.py` | — | 未検証 |
| Gateway 起動・状態 | `test_ops_observer.py` | `Ops`（live） | 未検証 |
| Gateway 再起動・復旧 | `test_secretary_ops.py`、`test_registry_applier.py` | `restart recovery`（live・副作用） | 未検証 |
| Discord 受信・General → 専門 Bot | `test_router_*.py`、`test_secretary_router_plugin.py` | `Discord specialist dispatch`（manual・副作用） | 未検証 |
| Sticky Routing の再起動後復元 | `test_router_state_store.py`、`test_router_sticky_handoff.py` | `restart recovery` の後に manual で確認 | 未検証 |
| Bot Chat Handoff・セッション継続 | `test_router_sticky_handoff.py`、`test_hermes_plugins.py` | `Discord specialist dispatch`（manual） | 未検証 |
| Calendar / Mail | `test_temporal_contract.py`、`test_secretary_mail.py`、`test_gmail_connector_wiring.py` | `Calendar continuity`、`Mail continuity`（manual・副作用） | 未検証 |
| Cron | `test_official_ops.py` | `Cron continuity`、`Cron/Briefing`（manual） | 未検証 |
| Bot Admin（Preview → 承認 → 適用 → 検証） | `test_official_ops.py`、`test_secretary_control_plane.py`、`test_control_plane_registry.py` | `Bot Admin create Bot`（manual・副作用） | 未検証 |
| Profile 一覧・分離 | `test_runtime_foundation.py` | `Profile isolation`、`Bot/Profile isolation`（manual） | 未検証 |
| Shared Reference | `test_shared_reference_service.py` | `Shared Reference`（manual） | 未検証 |
| Ops 監視（health / metrics / logs） | `test_ops_observer.py`、`test_secretary_ops.py` | `Ops`（live） | 未検証 |
| Supermemory 共有メモリ | `test_governance_config_render.py`、`test_secretary_governance.py` | なし（Supermemory API が必要） | 未検証 |
| Smart Approvals | `test_governance_config_render.py`、`test_secretary_governance.py` | なし | 未検証 |
| GitHub PR 自動レビュー | `test_github_review.py`、`test_github_review_pending.py` | なし（GitHub・Discord が必要） | 未検証 |
| Bot Screen / Takeover | `test_official_ops.py`、`test_governance_config_render.py` | なし（Desktop 依存の導入が必要） | 未検証 |
| Librarian 同期 | `test_secretary_librarian.py` | `Librarian`（manual・副作用） | 未検証 |
| Pi / Worker / Kanban | `test_secretary_pi.py` | `Worker/Kanban`、`Pi Tool *`（manual・副作用） | 未検証 |

## 実行手順（OCI ホストのみ）

ローカルの開発機では実行しない。開発機に稼働中の Hermes がある場合、実ゲートウェイを操作してしまう。

```bash
sudo install -m 0600 -o hermes /dev/null /etc/hermes-secrets/e2e.env   # 必要な場合だけ値を記入
HERMES_E2E=1 \
HERMES_E2E_REPORT=/var/lib/hermes-secretary/e2e-$(date +%F).jsonl \
HERMES_E2E_SECRETS_FILE=/etc/hermes-secrets/e2e.env \
uv run pytest -m live tests/test_live_e2e_gate.py
# 副作用を伴うケースも実行する場合だけ HERMES_E2E_ALLOW_SIDE_EFFECTS=1 を付ける
```

`restart recovery` は `systemctl restart hermes-secretary-minimal.service` を使うため root 権限が必要である。`hermes gateway restart` は Hermes 管理の unit を前提とし、独自 unit で動くゲートウェイに対して 2 つ目の Discord 接続を起動するおそれがあるため使わない。

レポートは case・mode（`live` / `skipped`）・status（`pass` / `fail` / `skipped`）・固定の detail・時刻だけを記録し、CLI の出力や秘密情報は含めない。
