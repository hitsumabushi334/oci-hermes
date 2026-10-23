# Hermes 0.22.4 Capability Audit

## 判定基準

本表は oci-hermes v3.0 を Hermes 0.22.4 の薄い Policy / Governance / Domain 層として運用するための境界を示す。Upstream は Hermes 0.22.4（`__release_date__` `2026.9.24`、commit `4d04303818b61bf3aa09278af48356315515965b`）を指す。`delete?` が `Yes` の項目は旧オーバーレイ実装または二重正本を残さない。

## 0.21.6 → 0.22.4 で見直した独自実装

| 独自実装 | 0.22.4 の標準機能 | 判定 | 理由 |
|---|---|---|---|
| `secretary_router` の認可、Bot 判定、pause、slash command の自前判定（`pre_gateway_dispatch`） | `post_gateway_admission`。認可、Bot の受け入れ、pause、clarify、実行中 lane、slash command の後に一度だけ発火し、replay されない | 置き換えた | 認可前のフックで同じ判定を二重に持つ必要がなくなった。秘密コマンドを含む未認可の投稿を Router と Jev が見ることもなくなった |
| Router の参加者ごとの state キー（`per_user` の自前再現） | `session_key`（Hermes の session 分離をそのまま反映） | 置き換えた | 分離規則を Hermes 一か所に寄せた。`STATE_SCHEMA_VERSION` を 2 に上げたため、既存の sticky 状態は一度だけ初期化される |
| General へ戻るときの handoff（`rewrite`） | `pre_llm_call` の `context` 戻り値 | 置き換えた | `post_gateway_admission` は `rewrite` を持たない。handoff はそのターンのユーザー投稿に一度だけ付く |
| Gmail connector の呼び出し経路 | `tools.connectors.gateway.bridge` / `tools.connectors.dispatch`（モジュール移動） | 追従した | 0.22 でモジュールが移動し、`connector_describe` は `ConnectorLeg` を返す |
| `secretary_time` | 現在時刻のネイティブ tool はない | 維持 | 代替なし |
| `secretary_ops` / `secretary_control_plane` | `hermes` の公式 CLI | 維持 | 公式 CLI を呼ぶ認可・監査の薄いラッパーのまま |
| `secretary_pi` | `hermes worktree`（list / prune / restore のみ） | 維持 | 作成と隔離実行の機能がない |
| `secretary_github_review` | webhook / cron は標準 | 維持 | 固定 argv の `gh` ラッパーは権限境界として必要 |
| `secretary_librarian` / `secretary_shared_reference` | 該当なし | 維持 | ドメイン機能 |
| Reddit の読み取り | optional skill `research/reddit-reading` | 併用可 | 公開 JSON の読み取りには使える。ログインが要る検索と X には `secretary_social_search` を使う |

## 0.22.4 で追加した独自実装

| 独自実装 | 標準機能で足りない点 |
|---|---|
| `secretary_secrets`（Discord の `/secret` モーダルから Profile の `.env` へ Secret を注入。DM でもチャンネルでも使える） | Secret source（Bitwarden、1Password、command helper）と `hermes vault` は起動時やブラウザのログインに使うもので、チャットから値を受け取り LLM に見せずに保存する経路がない |
| `secretary_social_search`（opencli で X / Reddit を読む。`x_search`、`x_thread`、`reddit_search`、`reddit_comments`） | X の検索は標準 tool にない。opencli は Bot Desktop のブラウザに CDP で接続し、そのログイン状態を使う。詳細は [opencli-bot-desktop-feasibility.md](opencli-bot-desktop-feasibility.md) |

| feature | upstream | oci-hermes | overlap | migrate-to | delete? |
|---|---|---|---|---|---|
| Bot Mode | Bot Mode protocol と Bot Chat 管理 | Policy で利用条件、caller/target、監査を制御 | 入口とセッション作成が重複し得る | Hermes Bot Mode を正本にし、oci-hermes は認可だけを担当 | No |
| Profiles（Bots） | Profile、SOUL、`.env`、session、memory、credential scope | Role/capability ceiling、binding 名、承認、生成前検証 | Profile metadata と権限の表現 | Hermes Profile を実行正本、`policy/profiles.yml` をガバナンス正本としてレンダリング | No |
| `message_agent`（Bot-Chat-only） | `session title == "Bot Chat"` で持続 Bot Chat に配信 | Desktop Bot Chat の caller/target policy、監査、失敗分類 | specialist 呼び出し境界 | Desktop は Hermes の native `message_agent`、Bot Chat 以外は bridge | No |
| `message_specialist`（Discord bridge） | Hermes にない oci-hermes domain bridge | Official CLI で target の Bot Chat へ配送し、policy/timeout を適用 | Bot Chat delivery | `hermes -p TARGET chat --in ~ -c "Bot Chat" --create-if-missing -Q --query-file FILE` | No |
| Peer | `hermes peer` による machine/gateway boundary | 到達先、認証、監査、egress policy | gateway boundary policy | Intra-OCI Profile RPC には使わず、Hermes peer を機械境界に限定 | No |
| `delegate_task` | Hermes の短時間・fresh-context delegation | classification ceiling、caller capability、監査 | General の短い specialist 作業 | Hermes native `delegate_task`（`discussion_moa` には使用しない） | No |
| Worker profile | Hermes Profile としての orchestrator | Worker の capability ceiling、business credential deny、承認 | Worker routing と policy | Hermes Worker Profile を実行、oci-hermes は routing/governance | No |
| Kanban | Hermes Kanban DB/toolset による durable multi-agent | disposition policy、approval、restart/recovery、監査 | 長期 task 状態管理 | Hermes Kanban (`~/.hermes/kanban.db`) を正本 | No |
| Cron | Hermes cron engine/scheduler | target、classification、delivery policy、approval | job registration/delivery | Hermes cron を正本。独自 scheduler は削除 | Yes |
| Multiplex isolation | 単一 Gateway の profile routes と profile-scoped sessions | route allow/deny、drift 検知、least privilege、fail-closed | route/config validation | Hermes Multiplex Gateway、oci-hermes policy wrapper | No |
| MCP per profile | Hermes profile toolset に紐づく MCP | source/egress/secret の承認、capability inventory | tool allowlist | Hermes の profile-scoped MCP、policy は導入を審査 | No |
| Skills per profile | Hermes skills と profile scope | certified skill、source、権限・更新 policy | skill installation | Hermes skill loader、oci-hermes は thin control-plane wrapper | No |
| Toolsets per profile | Hermes standard/custom toolsets | capability ceiling と runtime inventory の期待値 | allowlist/denylist | Hermes toolset config を生成し、policy を超えないことを検証 | No |
| Model pin | Hermes profile/provider/model 設定 | release pin、alias allowlist、classification ceiling | provider/model validation | Hermes config のモデル pin。OCI は drift を拒否 | No |
| Session / state.db | Hermes profile session/state persistence | read-only observation、restart verification、秘密の非保存 | state/continuity | Hermes が所有。oci-hermes は `state.db` を書かない | Yes |
| Custom agent loop | Hermes native Agent Loop | なし（policy hook のみ） | runtime orchestration | Hermes native loop | Yes |
| Custom Kanban / cron / message-agent patch | Hermes には既に同等機能がある | なし | 二重実装と正本競合 | Hermes native capabilities + policy layer | Yes |
| Legacy v2.3 `invoke_profile` overlay | 旧 Prefix API POST/long-poll wrapper | v3.0 では採用しない | native Bot Chat/delegation と完全に競合 | `message_specialist`、`message_agent`、`delegate_task`、Worker/Kanban | Yes |
| Tool Search | `tools.tool_search`（`enabled: auto\|on\|off`、bridge tools `tool_search` / `tool_describe` / `tool_call`） | toolset の allowlist / capability ceiling | tool schema の展開 | Hermes Tool Search に委譲。権限は `config/toolsets.yml` が正本（発見機能は権限制御ではない） | No |
| Plugin CLI | `hermes plugins install/enable/disable/remove/list` | install 対象の allowlist、`--ref` pin、approval、audit | tool 導入 | Bot Admin の `tool` 操作は公式 CLI を呼ぶ thin wrapper | No |
| Smart approvals | `approvals.mode: smart`、`approvals.smart_policy`、`approvals.deny`、`cron_mode` / `unattended_mode`、reviewer は `auxiliary.approval` | Gmail 送信・秘密情報・OCI 変更の approval token、`post_approval_response` の audit 記録 | 危険コマンド審査 | 危険コマンドの LLM 審査は Hermes に委譲。高リスク業務操作は oci-hermes の human approval を維持 | No |
| Bot Desktop / Screen | `bot_desktop`（`min_free_memory_mb`、`idle_stop_minutes`）、`hermes computer-use screen start/stop/status`、Hermes Desktop の Take over / Hand back | Discord 入口の bot_admin 認可、監査 | 画面配信・操作権 | VNC・画面配信・lease は Hermes。oci-hermes は control-plane の `screen` 操作だけ。opencli が CDP で接続するため `placement: gateway` を明示する | No |
| Memory provider | Supermemory plugin（`memory.provider: supermemory`、`supermemory.json`） | 共有 container と profile 固有 container の分離、auto_capture の制限、保存前の秘密値ガード | 長期記憶 | 独自 Memory Engine は作らない。Shared Reference は resource identity 専用のまま | No |
| Webhook / Cron | `hermes webhook subscribe`、`platforms.webhook`、`hermes cron` | reviewer profile の権限、対象 repository の allowlist、`discord_route` → `discord:<chat_id>` 解決 | PR 自動レビュー | Hermes webhook または cron polling と skill。delivery は `config/discord-routes.yml` の numeric chat_id に限る | No |

## 判定

- Hermes が session、memory、Bot Chat、delegation、Kanban、Cron、Gateway、peer を所有する。
- oci-hermes は Policy / Governance / Disposition / Domain tools / Cross-Bot Resource Identity / Audit / Security に限定する。
- persistent specialist（Calendar、Mail）は Bot Chat continuity を使用する。Discord からの delivery は `message_specialist` が official CLI を一度だけ呼び出す。
- `discussion_moa` は isolated Hermes profile とし、`delegate_task`、`message_agent`、`message_specialist`、業務 credential、shared-reference write を持たない。
- `state.db` は Hermes の所有物であり、oci-hermes の plugin・sidecar・policy layer は書き込みを行わない。

## reviewer の `gh` 実行経路

reviewer は terminal を持たない。PR の読み取りは `github_pr_view` / `github_pr_diff`、投稿は
`github_review_post` だけで行う。いずれも固定 argv・allowlist 検証付きの非シェル tool なので、
PR 本文や差分によるプロンプトインジェクションでも任意コマンドの実行や `GH_TOKEN` の読み出しはできない。
Pull requests: write は API 上 approve / merge-queue も可能なので、allowlist 全リポジトリで
branch protection と必須 human review を維持する。詳細は `deployment/runbook.md` の
Automatic GitHub PR review 節を正とする。
