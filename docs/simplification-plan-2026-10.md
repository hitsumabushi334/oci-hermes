# OCI-Hermes 実装・簡素化計画（2026-10、Hermes v0.21.6）

基準: Hermes Agent `0.21.6`（tag `v0.21.6`、source commit `818c13be1dc4fd28987e1e881a9408224afd4535`、`__release_date__ = "2026.9.24"`）。
仕様はタグ時点のソース（`hermes_cli/config_defaults.py`、`hermes_cli/subcommands/*.py`、`tools/approval.py`）で確認した。E2E・CI は別フェーズ。

## 現状判定（要約）

| 領域 | 現状 |
|---|---|
| A1 Version | `versions.lock.yml` ほか文書・テストが 0.21.2 固定。preflight は `--version` と commit だけを照合 |
| A2 Router | Sticky 状態は `plugins/secretary_router` のモジュール変数（LRU 512 lane）だけ。再起動で消える |
| A3 Bot Admin | profile create/delete、model set、cron は公式 CLI。`channel`/`tool`/profile disable/update は拒否する placeholder。`enable` が `profile use`（既定 profile 変更）に誤対応。CLI 成功後も `verified: false` 固定 |
| A4 Ops | health/metrics/logs は環境変数 fallback。`ops_restart_request` は UUID を返すだけ。実際の restart は registry applier の `systemctl restart` のみ |
| A5 Memory | 独自 Memory 実装なし。Supermemory 未設定 |
| A6 Approvals | 独自 HMAC approval token と control-plane audit DB は稼働。Hermes `approvals.*` は未設定 |
| A7 Screen | 未対応（gateway の `browser` toolset は無効） |
| A8 Librarian | Markdown CRUD とパス検査は実装済み。`librarian_sync` は stub |
| A9 PR Review | 未実装 |

## 新たに実装するもの

| ID | 対象ファイル | 必要な変更 | 標準機能との対応 | 優先度 |
|---|---|---|---|---|
| A1 | `versions.lock.yml`、`runtime/preflight.py`、`policy/capability-expectations.yml`、`tests/test_version_pins.py`、`tests/test_deployment_contracts.py`、`deployment/oci/*`、README/architecture/runbook | pin を 0.21.6 / `2026.9.24` / `818c13be…` に更新。preflight に必須 CLI サブコマンド（`profile`、`plugins`、`gateway`、`cron`、`computer-use`）の存在確認を追加 | Hermes `--version`、CLI parser | 最優先 |
| A2 | `plugins/secretary_router/`、`router_layer/`（判定は不変） | Router 専用 SQLite に `(platform, chat_id, lane) → target, turn, last_switch_turn, updated_at` だけを保存。TTL、LRU 上限、破損時の退避と空状態での再開。transcript（会話本文）は保存しない | 会話履歴は Hermes Session（`state.db`）が正本。oci-hermes は `state.db` を書かない | 高 |
| A3 | `runtime/official_ops.py`、`runtime/control_plane.py`、`plugins/secretary_control_plane/` | profile `disable`/`enable` を `hermes -p X gateway stop/start`（multiplex の park/unpark）に対応させる。`update` は許可キーだけを `config set` する。`tool` は `hermes -p X plugins install/enable/disable/remove`（allowlist と `--ref` 必須）で行う。実行後の verifier（`profile list`、`plugins list`、`cron list`、`config get`）で `verified` を判定する。失敗時は理由付きで返す | `hermes profile`、`hermes plugins`、`hermes gateway`、`hermes config` | 高 |
| A4 | `plugins/secretary_ops/`、`runtime/registry_applier.py`、`deployment/oci/*.service/.path` | 実状態 provider（`hermes gateway list/status`、`/proc`・`shutil.disk_usage`、`hermes logs gateway -n N`）。gateway restart は control plane（approval + audit）経由で spool に要求を置き、既存の applier path unit が allowlist 済み unit を `systemctl restart` して結果を書く。ops tool は結果と再起動後の状態を読む | `hermes gateway`、`hermes logs`、systemd | 高 |
| A5 | `runtime/config.py`（renderer）、`config/memory.yml`（新規）、`versions.lock.yml` | Supermemory plugin の pin、profile ごとの `memory.provider: supermemory` と `supermemory.json`（`container_tag: hermes-{identity}` と共有用 `custom_containers`）をレンダリングする。mail・discussion_moa・高機密 profile は auto_capture を無効にする。保存前の秘密値ガード（`pre_tool_call` で `supermemory_store` をブロック）を追加。API key は Secret Store から読み、レンダリングしない | Supermemory 公式 plugin、`security.redact_secrets` | 中 |
| A6 | `runtime/config.py`、`config/approvals.yml`（新規）、approval 監査 hook | `approvals.mode: smart`、`smart_policy`、`deny`、`cron_mode`/`unattended_mode: deny`、`auxiliary.approval` の reviewer model を設定する。`post_approval_response` hook で判断結果を既存 control-plane audit に記録する（コマンドは redact）。Gmail・秘密情報・OCI 変更は既存 approval token を維持 | `approvals.*`、`auxiliary.approval`、approval hooks | 中 |
| A7 | `runtime/config.py`、control plane、`deployment/oci/install.sh` | profile ごとの `bot_desktop`（memory 下限、idle 停止）。control plane に `screen` 操作（`hermes -p X computer-use screen start/stop/status`、bot_admin のみ）を追加。依存関係のインストールはオプトインのフラグにする。Desktop への案内文を追加 | Bot Desktop、Hermes Desktop の Takeover/Hand back | 中 |
| A8 | `plugins/secretary_librarian/` | `librarian_sync`（固定 argv の git pull --ff-only / commit / push）。競合は自動マージせず報告する。read は sha256 を返し、update は `expected_sha256` による楽観ロックを行う | Obsidian Vault を正本とし、Semantic Search は Memory Provider を使う | 中 |
| A9 | `policy/profiles.yml`、`config/profiles.yml`、`profiles/reviewer/`、`config/webhooks.yml`（新規）、skill | Reviewer profile（GitHub は読取とレビュー投稿だけ）。Hermes webhook route（`pull_request`）と Cron の polling 代替。HEAD SHA マーカーで重複レビューを防ぐ（状態は GitHub 側）。Discord へ通知する | Hermes webhook / cron / skill | 低〜中 |

## 削減・置換するもの

| ID | 対象ファイル | 変更 | 移行先（標準機能） | 優先度 |
|---|---|---|---|---|
| B1 | `runtime/official_ops.py`（`tool` 拒否分岐）、`runtime/config.py` | 独自の tool 導入拒否を `hermes plugins` に置き換える。`tools.tool_search` を有効化する。`config/toolsets.yml` の権限は維持 | Plugin CLI、Tool Search | 高 |
| B2 | `runtime/official_ops.py`（`enable → profile use`）、`channel` 操作、`_profile_patch_argv`、`deployment/systemd/hermes-profile-manager.service` 等 | 誤対応の修正。CLI に存在しない `channel` 操作を削除する（`discord_channel` が正）。到達不能な patch helper を削除する。使われない systemd unit を整理する | `hermes gateway` の park/unpark、registry の `discord_channel` | 高 |
| B3 | `plugins/secretary_pi/` | worktree の作成は `hermes chat --worktree` / Kanban の `--workspace worktree` と重複する。参照元を確認し、Pi 固有の制約（root 制限・状態確認）だけを残す | Hermes worktree / Kanban | 中 |
| B4 | — | 独自 Vector DB、Embedding、Memory 抽出、会話履歴 DB は作らない（現状も無い）。Router は会話本文を永続化しない | Supermemory、Hermes Session | — |
| B5 | — | VNC、Takeover の lease、LLM 審査は作らない。Discord 入口の認可・管理操作・監査だけを持つ | Bot Desktop、smart approvals | — |
| B6 | `plugins/secretary_ops`（`unimplemented_official_op` の runbook）、`plugins/secretary_librarian`（sync stub）、`runtime/config.py` の未使用 `RuntimeSettings` 項目、文書の 0.21.2 記述 | 実装または移行の完了後に削除する。Cursor Provider の legacy alias は維持する | — | 中 |

## 維持するもの

`secretary_router`（Jev 判定と閾値）、`secretary_bridge`、`secretary_shared_reference`、`secretary_control_plane`（Policy・Approval・Audit）、`secretary_calendar`、`secretary_mail`、Bot Registry と Channel Binding（`discord_channel`）、Cursor Provider。

## 実施順

1. A1（pin）。並行して A2（router）と A8（librarian）を進める。これらはファイルが重ならない。
2. A3、A4、A7 の操作、B1 の tool、B2（control plane 系）。並行して A5、A6、A7 の設定、B1 の tool_search（renderer 系）を進める。
3. A9（reviewer profile）と B3、B6 の整理。
