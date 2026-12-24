# Hermes Secretary v3.0 実装設計パッケージ

本パッケージの現行仕様は `要件定義書/hermes_secretary_requirements_v3_0.md` である。v2.3 は superseded な歴史資料であり、移行時の差分確認にだけ使用する。Hermes Agent の実行正本を拡張せず、Hermes Native Multi-Agent + oci-hermes Policy / Governance / Approval / Domain 層を構成する。

## 固定条件

- Current specification: v3.0
- Hermes Agent: `1.0.0`
- Release: `2026.9.24`
- Commit: `2e0157dd930767521e3f9ed1a7f61a7b59a0576d`
- Cursor Direct Provider: `2.0.0`（provider plugin は保持）
- OMP contract: `667111575ebba136dadfd6989379e7f67e0d40d9`
- Dependency lock: [`versions.lock.yml`](versions.lock.yml)
- Gateway: Hermes single Multiplex Gateway
- Deployment: OCI、systemd

Hermes が Profile/Bot、session、memory、Bot Chat、`delegate_task`、Worker/Kanban、Cron、MCP、skills、toolsets、model pin、peer、Gateway を所有する。oci-hermes は Policy / Governance / Approval / Domain tools / Cross-Bot Resource Identity / Audit / Security だけを担う。現行の specialist 呼び出しは persistent Bot Chat の native path と Discord 用 `message_specialist` bridge であり、旧 v2.3 の HTTP overlay を使用しない。

## 実装者向け入口

| 対象 | 参照先 |
|---|---|
| 現行要件 | [要件定義書/hermes_secretary_requirements_v3_0.md](要件定義書/hermes_secretary_requirements_v3_0.md) |
| 全体構成・境界 | [architecture/architecture.md](architecture/architecture.md) |
| 脅威と防御 | [architecture/threat-model.md](architecture/threat-model.md) |
| Hermes capability audit | [docs/hermes-0.22.4-capability-audit.md](docs/hermes-0.22.4-capability-audit.md) |
| v2.3 → v3.0 移行 | [docs/migration-v2.3-to-v3.0.md](docs/migration-v2.3-to-v3.0.md) |
| Policy / config | [policy/](policy/)、[config/models.yml](config/models.yml) |
| Profile Prompt | [profiles/](profiles/) |
| 独自拡張 | [extensions/extensions.md](extensions/extensions.md) |
| Cursor/OpenCodex | [cursor/README.md](cursor/README.md) |
| OCI運用 | [deployment/runbook.md](deployment/runbook.md) |
| 既知の問題 | [docs/known-issues.md](docs/known-issues.md) |
| 受入試験 | [testing/acceptance.md](testing/acceptance.md) |
| 要件対応 | [traceability.md](traceability.md) |

## 運用原則

1. Hermes 1.0.0 の Profile = Bot を作成し、Profile ごとの session、運用 memory、MCP、skills、toolsets、model pin を Hermes の正本として管理する。共有するユーザー長期記憶は、Wiki 有効 Profile のみが独立した LLM Wiki を参照・更新する。
2. Discord / Desktop は Hermes Multiplex Gateway の profile routes を使用する。General は軽い処理を自身で行い、短い独立作業は `delegate_task`、依存・長時間・再起動・レビュー・承認を含む作業は Worker + Kanban へ送る。
3. Calendar と Mail の persistent context は同じ Bot Chat を再利用する。Discord の非 Bot-Chat session からは `message_specialist` が公式 CLI で canonical Bot Chat へ届ける。
4. General、Worker、`discussion_moa` の capability ceiling を policy で fail-closed にする。Profile 分離は OS sandbox ではないため、raw shell、任意 file、business credential を許可しない。
5. `state.db` は Hermes が所有する。oci-hermes plugin、bridge、sidecar、policy renderer は state DB を write しない。
6. Shared Reference は Cross-Bot Resource Identity だけを持ち、conversation、memory、Mail本文、Calendar全量をコピーしない。
7. Cron、Kanban、delegation、Gateway、Bot Chat の実装を oci-hermes で二重化しない。Version set と runtime capability inventory を昇格前に検証する。
8. General チャンネルの投稿は、Router 層（`router_layer/`、`config/router.yml`）が TypeSafe AI の Jev で担当を判定する。担当は Discord スレッドごとに固定する。最初の判定は最上位確率 0.6 以上で担当を決め、以後は別の担当が 0.8 以上か、明確な領域の変化（noul 0.8 以上かつ候補 0.6 以上）のときだけ切り替える。専門 Profile へは `policy/callers.yml` に登録した `router` 呼び出し元として担当の Bot Chat へ送り、切り替えたターンだけ直近の会話を上限付きで引き継ぐ。General が担当のとき、および担当なしで判定が失敗したときは General が処理する。Hermes は Router のフックを認可より前に呼ぶため、Router は Hermes 自身の認可判定を通った投稿だけを扱う。詳細は `architecture/architecture.md` の Router 層を参照。`ops` と `bot_admin` は機密区分の上限が INTERNAL なので Router の候補に含めず、General 経由で扱う。
9. ユーザー向けの最終応答は Persona（Gemini 3.8 Flash と `japanese-tech-writing`）が整形する。Bot 間の応答は書き換えない。日付、時刻、ID、URL が失われる書き換えは破棄し、原文を送る。

## General のファイル作成と返信

General は軽量な依頼を委譲せず、`create_text_artifact` で Markdown・テキスト・CSV・JSON を作成できる。小さな計算や整形は `run_general_python_sandbox` で Docker 隔離下の Python を実行し、同じ文書形式と PNG を出力できる。Docker が使えない場合、ホストでは実行しない。重い分析や専門的な可視化は Analysis、長時間・複数段階・再開・依存関係・承認が必要な作業は Worker + Kanban に委譲する。

成果物は所有者と SHA-256 を記録する Artifact Store に登録される。依頼元の Discord チャンネルまたはスレッドへの返信で `ARTIFACT_MEDIA:<artifact_id>` を使うと、検証済みの文書や画像を添付できる。生の `MEDIA:/path` や任意の宛先は使えない。

## Apply 順序

```text
1. Hermes pin と version set を検証する
2. policy/ の schema、相互参照、least-privilege、classification を検証する
3. Hermes Profile、SOUL、toolset、MCP、skill、model config を生成する
4. Multiplex route と Worker/Kanban/Cron policy を preview する
5. runtime capability inventory と health preflight を実行する
6. approval 後に temporary files → atomic rename で apply する
7. Hermes Gateway を reload/restart し、E2E を実行する
8. 失敗時は snapshot hash 単位で rollback する
```

## 検証コマンド

```powershell
uv sync --group dev
uv run pytest -p no:cacheprovider -q
uv run python scripts/validate_artifacts.py .
uv run python scripts/cursor_canary.py --key-file <bridge-key-file>
```

Live Gateway、Discord、Bot Chat、Kanban、Cron、state.db の E2E は `HERMES_E2E=1` のときだけ実行する。実際の token、Discord ID、外部 Resource ID は記載せず、`<...>` を Secret Store または環境固有 overlay で置換する。
