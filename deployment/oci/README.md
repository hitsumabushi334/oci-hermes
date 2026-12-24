# OCI minimal deployment

このディレクトリは、Hermes 1.0.0（release `2026.9.24`、commit
`2e0157dd930767521e3f9ed1a7f61a7b59a0576d`）と oci-hermes policy layer を
OCI Linux（Ampere A1 Flex を推奨）へ配置するための実行資産です。

## v3 の境界

Hermes が次を所有します。

- Profile = Bot、Bot Chat の session / memory / `state.db`
- toolset、skill、MCP、native delegation、native MoA
- Worker Profile と Kanban、Cron、Gateway、必要な peer 境界

oci-hermes が次を所有します。

- `policy/` の Profile、capability、permissions、governance
- 承認、target / caller policy、domain tool の安全境界、audit
- Profile をまたぐ resource identity のみを扱う shared-reference service
- 非 Bot-Chat 入力を canonical Bot Chat へ渡す `message_specialist` bridge

OCI 内には単一の multiplex Gateway だけを常駐させます。Profile ごとに
独立した agent loop、session DB、Kanban、cron scheduler、または peer
process を追加しません。`hermes peer` は machine / gateway 境界に限って
使い、OCI 内 Profile 配送には使いません。

```text
Discord -> Hermes Gateway（全 Bot、routing、Kanban dispatch）
                    |
                    +-> message_specialist -> Hermes CLI Bot Chat
                    +-> native delegation / MoA / Kanban
                    +-> shared-reference（Cross-Bot identity registry）
```

## Bot Chat bridge

Discord など Bot Chat 以外の入力では、oci-hermes の
`message_specialist` が caller / target を `policy/profiles.yml` で検証し、
公式 CLI で target の canonical `Bot Chat` に配信します。bridge は
Hermes の `state.db` を書かず、agent loop を生成せず、private HTTP run
endpoint を呼びません。

```bash
"${HERMES_BIN:-hermes}" -p TARGET chat --in ~ -c "Bot Chat" \
  --create-if-missing -Q --query-file FILE
```
Discussion からの bridge target は `discussion_moa` に限定します。
`discussion_moa` 自身には bridge capability を与えず、Hermes native MoA
だけを実行します。

`HERMES_HOME` は Gateway と bridge で共有し、`HERMES_BIN`（既定値は
`hermes`）と `HERMES_SPECIALIST_TIMEOUT_SECONDS` を service environment
から渡します。target allowlist や認証用 URL / API key を環境変数で別管理
しません。送信先・caller の判定は policy を正本にします。

## 構成

- `hermes-secretary-minimal.service`: 単一 Hermes multiplex Gateway
  （`install.sh` が導入する唯一の Gateway unit）。policy の render / approval と
  Cross-Bot Resource Identity Registry は別 unit を持たず、Hermes の Profile /
  session の第二の正本にもなりません。
- `opencodex.service`: OpenCodex Profile が解決されたときだけ必要。
- `hermes-secretary-calendar-retention.timer`: calendar identity の retention。

全 unit は `NoNewPrivileges=true`、`PrivateTmp=true`、
`ProtectSystem=strict`、`ProtectHome=true`、`RestrictSUIDSGID=true`、
`LockPersonality=true` を維持します。General に host root、OCI IAM mutation、
任意 shell、Docker socket、Calendar / Gmail credential を与えません。

Worker は Hermes Kanban の durable orchestrator です。Kanban dispatch は
Gateway 内で有効化し、Hermes が管理する `~/.hermes/kanban.db` を使います。
oci-hermes 独自の Kanban DB や Worker agent loop は作りません。Worker に
business credential はありません。

## 前提

1. OCI Ubuntu ARM64（Ampere A1 Flex 推奨）と固定 public IP。
2. Hermes 1.0.0 を `/opt/hermes/venv` に事前インストール済みであること。
   `install.sh` は Hermes 本体をインストールしません。
3. oci-hermes の preflight と Calendar tool 用の Python 3。
4. Cursor Profile を使う場合のみ Node.js 20.11 以上。
5. `CALENDAR_PROVIDER=google` を使う場合の Google Calendar API と
   service-account access。
6. Discord Bot の View Channel、Send Messages、Read Message History、
   auto-thread 用の Create Public Threads と Send Messages in Threads 権限。
   メンション不要のチャンネルでも、新規メッセージはスレッドを作成し、
   そのスレッドで会話を続けます。
   Gateway が直接処理する応答はメッセージを編集しながら逐次表示し、
   実際のツール呼び出しの進捗を表示します。General から別 Profile に
   ルーティングされた応答は、Profile の CLI 実行が完了した時点で配信します。
   `tool_describe` などのスキーマ参照を表示しないよう Tool Search は無効化し、
   許可されたツールは直接モデルに渡します。
   `DISCORD_GENERAL_CHANNEL_ID` は cron 結果などの配信先（ホームチャンネル）にもなります。
   この構成で使用しない `weixin` と `hermes-mobile-app-connector` は無効にしています。
7. GitHub CLI (`gh`) を事前インストール済みであること。`install.sh` は
   `command -v gh` で確認し、未導入なら停止します。

## 設定とインストール

`gateway.env.example` をコピーし、編集後の実体は Git 外で mode 0600 にします。
`/etc/hermes-secrets/` には credential の実体を置き、env には file path だけを
記載します。

```bash
sudo install -d -m 0750 /etc/hermes-secretary
sudo cp deployment/oci/gateway.env.example \
  /etc/hermes-secretary/gateway.env
sudo chmod 600 /etc/hermes-secretary/gateway.env
sudoedit /etc/hermes-secretary/gateway.env

sudo deployment/oci/install.sh
sudo deployment/oci/smoke-test.sh
```

`sudo env START_SERVICE=0 deployment/oci/install.sh` はユニットを配置するだけで、
サービスやタイマーを起動・有効化しません。

`install.sh` は `HERMES_INSTALL_STATE_DIR`（既定値は
`<HERMES_HOME>/oci-install-state`）を `gateway.env` に書き込みます。Gateway は
この設定で Hermes の自動生成環境ではなく、インストーラーが準備した Python 環境を
使います。

### systemd の暗号化 credential

新規 OCI 配置では `gateway.env` に `OCI_ENCRYPTED_CREDENTIALS=1` と
非秘密設定のみを置けます。秘密管理ツールから次のキーを持つ JSON object を
stdin で渡してください（シェル引数や一時ファイルには置きません）。

```text
DISCORD_BOT_TOKEN GEMINI_API_KEY GOOGLE_CALENDAR_ID GOOGLE_SERVICE_ACCOUNT_JSON
OPENCODE_API_KEY
```

Researcher 用に `TAVILY_API_KEY` または `PARALLEL_API_KEY` を少なくとも
一つ指定してください。両方を指定すると Tavily を優先し、Parallel にフォールバックします。

```bash
sudo systemd-creds setup
# Pipe the JSON from your secret manager to this command:
sudo /usr/bin/python3 deployment/oci/oci_credentials.py encrypt
sudo env START_SERVICE=0 deployment/oci/install.sh
```

暗号化 bundle は `/etc/credstore.encrypted/hermes-secretary`（root、0700、
ファイルは 0600）に保存されます。ローカル API キーも生成されます。
Gateway、Registry applier、OpenCodex の drop-in は
`LoadCredentialEncrypted=` を使います。Gateway と OpenCodex は起動時に
`$CREDENTIALS_DIRECTORY` から tmpfs の `RuntimeDirectory` に必要なファイルを
展開します（ディレクトリ 0700、ファイル 0600）。Gateway の各 Profile の
`.env` はそのランタイムファイルへのリンクです。永続ディスクに平文は
保存しません。OpenCodex の `opencodex.env` はこのモードでは読み込まれません。
既存の空でない Profile `.env` はインストーラーが置き換えません。
この構成では Discord の `/secret` ではなく bundle の再生成と対象サービスの
再起動で更新してください。サービス外で実行する CLI には credential が
自動で渡されないため、Gateway 起動後の実サービスで動作を確認してください。

最低限、`HERMES_HOME`、`HERMES_BIN`、Discord の channel IDs、
`HERMES_TIMEZONE` を設定します。解決された provider に応じて
OpenCodex / Cursor の設定、Calendar provider の値を追加します。推論の
model alias は `config/models.yml`、policy と bootstrap overlay は
`policy/` および `config/` が正本です。通常運用で `HERMES_MODEL` を設定
する必要はありません。

`install.sh` は `config/profiles.yml` に列挙された全 Profile（`worker` を
含む）の初期設定と prompt asset を配置します。operator が既に管理して
いる Bot prompt は上書きしません。

## Discord

本番 traffic の前に Discord Developer Portal の **Bot -> Privileged Gateway
Intents -> Message Content Intent** を **ON** にします。無効な場合は通常の
channel message 本文を読めず、mention だけが届くことがあります。

`general` と `calendar` は設定により mention-free channel にできます。
その他の route は `require_mention: true` を維持します。policy の binding
name（例 `general-channel`、`calendar-channel`）と実際の Discord ID を
混同しません。Guild / channel IDs は environment または生成済み runtime
config にだけ置きます。

## Claude Code サブスクリプション（General）

公式 Claude Code CLI 2.1.280 以上を `hermes` ユーザーが実行できるようにインストールし、同じユーザーでサブスクリプションにログインします。`ANTHROPIC_API_KEY` は設定しません。Hermes の公式カタログから、Gateway と General の両方のホームにモデルプロバイダーをインストールしてください。

```bash
sudo -u hermes -H claude auth login
sudo -u hermes -H env HERMES_HOME=/var/lib/hermes /opt/hermes/venv/bin/hermes plugins install claude-subscription-directsdk
sudo -u hermes -H env HERMES_HOME=/var/lib/hermes/profiles/general /opt/hermes/venv/bin/hermes plugins install claude-subscription-directsdk
```

## Researcher の Web 検索（Tavily → Parallel）

Researcher の `web_search` は Tavily を先に使います。Tavily が失敗し、
Researcher に `PARALLEL_API_KEY` がある場合だけ、Parallel に同じ検索を送ります。
Parallel のキーだけがある場合は Tavily を呼ばず、直接 Parallel を使います。
Tavily が正常に 0 件を返した場合は再検索しません。両方が失敗した場合は
エラーを返します。Researcher では Hermes の匿名レスキューを無効にします
（検索・抽出共通の設定）。抽出先と他の Profile の設定は変更しません。

検索キーは gateway.env ではなく Researcher の secret scope に置きます。
認可済みの Discord ユーザーが `/secret set`（登録済みなら `/secret update`）
で `researcher` の `TAVILY_API_KEY` と `PARALLEL_API_KEY` を登録してください。
手動で管理する場合は Hermes サービスユーザー所有・権限 `0600` の
`$HERMES_HOME/profiles/researcher/.env` に設定します。

Parallel を使う前に、Gateway と同じ Hermes インストールでオプション依存
`parallel-web` を Hermes のパッケージマネージャーで追加します:

```bash
sudo -u hermes -H env HERMES_HOME=/var/lib/hermes \
  /opt/hermes/venv/bin/hermes pm install --extra parallel-web
```

## OpenCode Go（Researcher / Calendar / DST）

Researcher と Calendar の既定モデルは DeepSeek V4.1 Flash 1214
（`deepseek-v4.1-flash`）です。Hermes はモデル ID
`opencode-go/deepseek-v4.1-flash` を OpenCodex のローカル Responses API に送り、
OpenCodex が OpenCode Go にルーティングして必要な `x-opencode-session` を付けます。

OpenCodex に `opencode-go` が未登録なら、サービスユーザーが作成された後に次のように登録します。
OpenCode Go のサブスクリプションキーは root 所有・権限 `0600` の
`/etc/hermes-secretary/opencodex.env` に `OPENCODE_API_KEY` として設定します。
`--api-key` にはキーの実値ではなく、以下の環境変数参照をそのまま指定します。

```bash
sudo -u opencodex env OPENCODEX_HOME=/var/lib/opencodex /opt/opencodex/bin/ocx \
  provider add opencode-go --default-model deepseek-v4.1-flash --api-key '${OPENCODE_API_KEY}'
sudo systemctl restart opencodex.service
```

旧構成からの移行後、Researcher / Calendar の `.env` から `OPENCODE_GO_API_KEY` を削除できます。
面接デモの対話状態抽出（DST）も同じ OpenCodex 登録を利用します。`gateway.env` に `OPENCODE_GO_API_KEY` が必要なのは、ネイティブの `opencode-go` プロバイダーを明示的に使う場合だけです。
スモークテストは各対象プロファイルのホームから Hermes CLI を実行し、
OpenCodex 経由の応答を検証します。

## OpenCodex（使用 Profile がある場合のみ）

`versions.lock.yml` の pin に従って install します。

```bash
sudo npm install -g --prefix /opt/opencodex @bitkyc08/opencodex@2.100.29
sudo -u opencodex env OPENCODEX_HOME=/var/lib/opencodex /opt/opencodex/bin/ocx init
sudo -u opencodex env OPENCODEX_HOME=/var/lib/opencodex /opt/opencodex/bin/ocx login
sudo systemctl daemon-reload
sudo systemctl enable --now opencodex.service
curl --fail http://127.0.0.1:10100/healthz
curl --fail http://127.0.0.1:10100/v1/responses
```

`HERMES_OPENCODEX_KEY` は Hermes の provider runtime を満たす local
placeholder であり、vendor credential ではありません。health だけでなく
低 quota authenticated canary も成功するまで deploy-ready としません。
OpenCodex の readiness と Cursor Direct の readiness は独立して判定します。

各プロファイルは回答を直接生成し、返信後の再整形は行いません。設定生成時に `profiles/persona.md` を Gateway と全プロファイルの `SOUL.md` に合成します。再実行時は共有ブロックだけを更新し、既存の固有プロンプトは保持します。旧環境で本文に残っている再整形の指示は削除してください。承認レビュー用の OpenCodex モデル `opencodex-gemini-flash@1`（upstream `gemini-3.8-flash`）は変更していません。

## Bot Admin による登録簿とチャンネルの変更

Bot Admin の `apply_registry` と `apply_discord_channel` は、承認済みの変更依頼を `/var/lib/hermes-secretary/control-plane/registry-requests/` に置くだけです。`hermes-secretary-registry-applier.path` が依頼を検知し、root で動く `hermes-secretary-registry-applier.service` が次を行います。

1. preview 時からファイルが変わっていないことを確かめる（変わっていれば `stale` で中止）。
2. Discord のチャンネルを作成またはアーカイブする（失敗したらファイルは書かない）。
3. `/opt/hermes-secretary` の設定を書き換え、`validate_artifacts` を通す（失敗したら元に戻す）。
4. Hermes の設定を再生成し、`hermes-secretary-minimal.service` を再起動する。

結果は依頼と同じ場所の `*.result.json` に残ります。Discord Bot には「チャンネルの管理」権限が必要です。

applier が書いたファイルは `/opt/hermes-secretary/.registry-managed` に記録され、`install.sh` を再実行しても Bot Admin による変更は保持されます。プロファイル登録簿の Hermes バージョン情報と許可プロバイダー一覧はリリースに合わせて更新されます。リポジトリの内容で戻したいときは `REGISTRY_RESET=1` を付けて `install.sh` を実行します。

## Router 層（Gemini Decisions）

General チャンネルの振り分けには既定で Gemini Decisions API（`gemini-decision-2`、`v1beta`）を使います。`gateway.env` に `GEMINI_API_KEY`（代替: `GOOGLE_API_KEY`）を設定します。TypeSafe JeV を使う場合は `config/router.yml` の `provider: typesafe`、`model: jev-latest`、`api_key_env: TYPESAFE_API_KEY` と、`gateway.env` の `TYPESAFE_API_KEY` を設定してください。

認証未設定なら General、分類の失敗または `config/router.yml` の `timeout_seconds` 超過なら現在の担当（なければ General）が処理します。プロバイダー間で自動再送はしません。振り分けた応答本文は整形せず、Discord では最終チャンクだけに担当署名を付けます。

認可後の Gateway フックがローカル画像を提供する場合、Gemini には本文・ルーティング用文脈と画像を送り、専門担当には元画像を渡します。TypeSafe はテキストのみで分類します。固定版 Hermes 1.0.0 の Discord フックは添付情報を渡さないため、標準構成では Discord からの画像分類・転送に Gateway 側の対応が別途必要です。

面接デモでは `HERMES_INTERVIEW_DEMO=1` を設定して Gateway 設定を生成します。
振り分け先の候補は General、Calendar、Researcher の3つになり、Calendar は読み取り専用になります。
対話状態（DST）の抽出には `config/models.yml` の `service_models.dst` を使い、OpenCodex のローカル Chat Completions API 経由で OpenCode Go の `hy4-flash` を呼びます。振り分けモデルとは別です。OpenCodex は `versions.lock.yml` のバージョンと、上記 OpenCode Go の登録手順を使います。
`gateway.env` の `HERMES_OPENCODEX_KEY` はローカル OpenCodex 用です。上流用の `OPENCODE_API_KEY` は Gateway ではなく OpenCodex サービス側に設定します。担当の回答が確定した後、同じ利用者・スレッドの Working Memory、直近の履歴、最新の発言、回答、許可されたカレンダー結果の要約、JST の受信日時と曜日を送ります。履歴は `config/router.yml` の `history_messages` 件、合計 `handoff_max_chars` 文字までです。履歴内の相対日は各発言・応答の JST タイムスタンプを基準に解釈します。振り分けや Discord の返信はモデルを待ちません。
モデルは [汎用スキーマ](../../schemas/working-memory.schema.json) の `entities`、`relations`、`focus`、`current_goal` に対する RFC 6902 JSON Patch のみを返します。`hy4-flash` の構造化出力で操作・パスを制限し、適用後のスキーマ、日時形式、ID 参照を検証し、不正なパッチや競合した更新は破棄します。キーなし・通信失敗時の正規表現は、面接デモのローカルな日付・社名補完にだけ使い、Working Memory は更新しません。
`RESTRICTED`、資格情報の形式、または添付ファイル用の指示が検出された入力は DST モデルへ送信しません。制限された入力や引き継ぎに基づく応答も、マーカーがなくても制限付きの履歴として扱います。ツールの生出力、内部 ID、予定の詳細メモも送信しません。Working Memory は権限を絞った SQLite（既定: `${HERMES_HOME}/secretary_router/working-memory.db`、`SECRETARY_ROUTER_STATE_DB` 指定時はそのパスに `.dst` を追加）に保存します。どちらの環境変数もない場合はプロセス内だけに保持します。
General は Discord で本人と Bot のみに公開し、`DISCORD_FREE_RESPONSE_CHANNELS` には General の ID だけを指定します。
`HERMES_TIMEZONE=Asia/Tokyo` とし、既存の読み取り用カレンダーを使う場合も架空の予定を用意します。
未設定の場合は `CALENDAR_PROVIDER=fake`、`CALENDAR_OWNER_ID`、`CALENDAR_FAKE_FIXTURE_PATH` を設定します。
fixture は各 Calendar プロセスが読み取り、予定名には「架空デモ」が付きます。
以下の形式で、当日の日本時間を基準に `day_offset: 1` が翌日を表します。

```json
[
  {"day_offset": 1, "start": "10:00", "end": "10:30", "title": "資料確認"},
  {"day_offset": 1, "start": "15:00", "end": "15:30", "title": "株式会社アストロン 面接"}
]
```

## Cursor Direct（使用 Profile がある場合のみ）

`cursor/provider-plugin/cursor/` を
`${HERMES_HOME}/plugins/model-providers/cursor/` に配置し、upstream credential
として `CURSOR_API_KEY_FILE` と `CURSOR_ACCESS_TOKEN_FILE` のどちらか一方
だけを指定します。`HERMES_CURSOR_DIRECT_AUTOSTART=true` を設定します。

provider plugin は loopback 上で checked-in Node bridge を起動し、
`hermes-cursor-direct` identity、protocol version、bundle digest を検証します。
Cursor 用の追加 systemd service、proxy、adapter はありません。foreign
listener、stale bundle、credential path 欠落、startup timeout は fail-closed
になります。

```text
Cursor AgentService requests execution -> bridge emits OpenAI tool_call ->
Hermes policy/tool executor runs it -> bridge returns ExecClientMessage.
```

bridge は filesystem / subprocess executor を import しません。diagnostics に
prompt、tool result、credential value を記録しません。

## Calendar と shared reference

Google Calendar を使う場合は Hermes の venv に `google-auth[requests]` を
インストールし、`GOOGLE_SERVICE_ACCOUNT_FILE` の root-only JSON を用意します。
初回 smoke だけなら `CALENDAR_PROVIDER=fake` と
`CALENDAR_REFERENCE_DB=:memory:` を使えますが、再起動で state が消えるため
本番 readiness には使いません。

business Bot は `secretary_current_datetime` で明示的に timezone、現在日時、
曜日を確定します。`discussion_moa` は MoA-only のため time tool も公開しません。

shared-reference は Profile 間の resource identity と provenance の registry
だけです。Bot 内の「さっきの予定」の継続性は Hermes の Bot Chat session / memory
が担当します。Calendar / Gmail の破壊的操作前には外部サービスの真実を再取得
します。

## Obsidian Vault（librarian）

`install.sh` は `OBSIDIAN_VAULT` を空ディレクトリとして作るだけで、Git
リポジトリの用意やリモート設定はしません（リモートは運用者の管理物です）。
`librarian_sync` は Vault が Git worktree の root でないと
`vault_not_git_repo` を返すため、librarian を使う前に hermes ユーザーで
Vault リポジトリを用意します。

```bash
sudo -u hermes git clone <vault-remote-url> /var/lib/hermes-secretary/obsidian-vault
# 新規に始める場合: sudo -u hermes git -C /var/lib/hermes-secretary/obsidian-vault init
#                   sudo -u hermes git -C ... remote add origin <vault-remote-url>
sudo -u hermes git -C /var/lib/hermes-secretary/obsidian-vault config user.name "Hermes Librarian"
sudo -u hermes git -C /var/lib/hermes-secretary/obsidian-vault config user.email "<address>"
```

Vault を親リポジトリのサブディレクトリにしないでください（root 一致を検査して
拒否します）。push 用の認証は SSH deploy key か credential helper を使い、
URL にトークンを埋め込まないでください。

## Verification

```bash
sudo deployment/oci/smoke-test.sh
sudo systemctl status hermes-secretary-minimal.service
sudo journalctl -u hermes-secretary-minimal.service -f
```

次を確認してから Discord traffic を有効にします。

- Hermes が `general`、`worker`、全 specialist、`discussion_moa` を認識する。
- Gateway の `agent.bot_mode_protocol: true` と
  `kanban.dispatch_in_gateway: true` が有効である。
- General に business credential、host root、raw shell、Docker socket がない。
- Calendar は calendar + time のみ、Mail は Gmail + time のみ、Researcher は
  web / browser を持つが Calendar / Gmail send / ops を持たない。
- `discussion_moa` は MoA だけを持ち、recursive MoA と specialist message が
  deny される。
- bridge canary が target の `Bot Chat` を作成または再利用し、credential や
 不要な model output を露出せず minimal result を返す。
- Cursor を使う場合は `hermes-cursor-direct` health が確認できる。
- OpenCodex を使う場合は health と authenticated canary が成功する。
- OCI 内に追加 peer、private Profile RPC endpoint、Profile ごとの runtime が
 ない。

## Terraform と運用

Terraform は VCN、public subnet、SSH ingress、compute instance の準備だけを
行います。OCI credential は通常の OCI CLI config または secret manager で管理し、
Discord / Google / provider / Hermes credential を Terraform state、user-data、
log、Git に入れません。

```bash
cd deployment/oci/terraform
cp terraform.tfvars.example terraform.tfvars
${EDITOR:-vi} terraform.tfvars
terraform init
terraform plan
terraform apply
```

OCI security list は SSH 以外の不要な inbound を許可しません。service の
restart や profile capability escalation は policy の approval rule を通し、
OCI IAM を直接変更したり任意 shell を実行したりしません。
