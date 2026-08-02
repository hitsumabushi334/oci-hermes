# OCI minimal deployment

このディレクトリは、Hermes Gateway、Discord、Calendar Profile、Researcher Profile、
共有日時ツール、最小 Profile Router、**Cursor Direct model-provider** を OCI Linux に載せるための
実行資産です。Calendar の5操作はリポジトリの tools/Calendar-agent をそのまま使い、
Hermes plugin は薄い境界として動きます。

## 構成

* Discord Gateway は指定 Guild の general / calendar チャンネルを Profile にルーティングします。
  gateway.env の `DISCORD_GENERAL_CHANNEL_ID` と `DISCORD_CALENDAR_CHANNEL_ID` を設定し、
  それぞれ general / calendar Profile へ接続します。Researcher は Discord channel route ではありません。
* loopback の Hermes API server を 127.0.0.1:8642 で有効化します。
* invoke_profile は HERMES_ALLOWED_TARGET_PROFILES にある Profile だけを呼び出します。OCI minimal の
  既定 allowlist は `calendar,researcher` で、general から researcher への deep research 委譲に使います。
* **Cursor Direct は必須**です。install.sh が design リポジトリの provider plugin を
  `${HERMES_HOME}/plugins/model-providers/cursor/` に配置し、Node bridge
  (`runtime/dist/cursor-direct-bridge.mjs`) を起動します。Cursor 用の別 systemd unit は
  ありません。gateway と同じ `hermes-secretary-minimal.service` が plugin 経由で bridge を
  管理します。
* calendar plugin は CalendarToolset → CalendarService → GoogleCalendarProvider と
  SQLite ReferenceRepository を使います。初回 smoke では CALENDAR_PROVIDER=fake に切り替えられます。
* `CALENDAR_PROVIDER=google` では Hermes venv に `google-auth[requests]` が入り、
  `google.auth.transport.requests.AuthorizedSession` が import できる必要があります。
  smoke-test.sh もこの import を確認します。
* secretary_current_datetime は業務Profileで利用でき、相対日付の基準を明示します。MoA専用のdiscussion_moaには公開しません。
* Calendar 検索用 Reference の期限切れ削除は `hermes-secretary-calendar-retention.timer` が
  毎日 `hermes-secretary-calendar-retention.service` を起動します。`CALENDAR_REFERENCE_DB=:memory:`
  のときは retention は安全にスキップされます。

## 前提

1. OCI Ubuntu ARM64 インスタンス（A1 Flex など）と固定 public IP。
2. Hermes を /opt/hermes/venv に手動でインストール済みで、/opt/hermes/venv/bin/hermes が
   実行可能であること（install.sh は Hermes 本体を入れません）。
3. **Node.js 20.11 以上**がインストール済みで、`HERMES_CURSOR_DIRECT_NODE`（未設定時は `node`）
   が実行可能であること。install.sh と smoke-test.sh は Cursor Direct なしでは失敗します
   （fail closed）。
4. Discord Bot に対象 Guild の View Channel、Send Messages、Read Message History、
   Create Public Threads（auto_thread を使う場合）の権限。
5. Google Calendar API を有効化し、サービスアカウントに対象 Calendar を共有。
   サービスアカウント JSON はリポジトリ外の root-only ファイルに置きます。

## モデルとシークレット

推論 provider は `HERMES_MODEL_PROVIDER` で切り替え可能です。登録済み provider は
Cursor (`cursor`) と Opencodex (`opencodex`) の2つです。未設定・空文字・`cursor` は
runtime が `cursor` に正規化し、それ以外の非 Cursor 値は `opencodex` に正規化します。
gateway の `config.yaml` と各 Profile の `profiles/<name>/config.yaml` には、正規化後の
`model.provider` が必ず出力されます。旧値 `openai-api` / `openai-codex` / `custom` も
`opencodex` に正規化されるため、新しい設定では `opencodex` を指定してください。

**OCI minimal の install.sh / smoke-test.sh は、推論 provider に関係なく Cursor Direct
runtime（plugin 配置・Node 20.11+・シークレットファイル・loopback `/health`）を常に要求します。**
`HERMES_MODEL_PROVIDER=opencodex` など非 Cursor 値にしても、Cursor Direct の設定と
シークレットは省略できません。

### Cursor Direct（必須）

gateway.env に Cursor Direct 用のファイルパスを設定します。値そのものではなく
**パスのみ**を gateway.env に書き、実体は `/etc/hermes-secrets/` に置きます
（install.sh が `0750 root:hermes` でディレクトリを用意し、既存ファイルは
`root:hermes 0640` に揃えます）。

| 変数 | 用途 |
|---|---|
| `HERMES_MODEL` | 使用するモデル alias（**必ず明示**）。例: `cursor-model-composer-2-5@1` |
| `HERMES_MODEL_PROVIDER` | 登録済み provider は `cursor`（既定）または `opencodex`。未設定・空文字・`cursor` は `cursor`、それ以外は `opencodex` に正規化 |
| `HERMES_CURSOR_DIRECT_KEY_FILE` | loopback bridge 用ローカル bearer key ファイル |
| `CURSOR_API_KEY_FILE` | Cursor API key ファイル（OAuth 交換用）。**access token と排他** |
| `CURSOR_ACCESS_TOKEN_FILE` | 代替: OAuth access token ファイル。**API key と排他** |
| `CURSOR_REFRESH_TOKEN_FILE` | 任意: refresh token。**access token 認証時のみ**（API-key-only では不可） |
| `HERMES_CURSOR_DIRECT_NODE` | 任意: Node 実行ファイル（既定 `node`） |
| `HERMES_CURSOR_DIRECT_HOST` | 任意: loopback bind（既定 `127.0.0.1`） |
| `HERMES_CURSOR_DIRECT_PORT` | 任意: loopback port（既定 `8764`） |

Cursor 上流認証は **API key か access token のどちらか一方だけ**を設定します（XOR）。
`CURSOR_REFRESH_TOKEN_FILE` は access token パスを選んだときだけ使えます。
API key のみの構成で refresh を設定すると install / smoke / runtime は fail closed します。
詳細は `hermes-secretary-design/cursor/cursor-direct.env.example` を参照してください。

plugin の配置先:

```text
/var/lib/hermes/plugins/model-providers/cursor/
├── plugin.yaml
├── __init__.py
└── runtime/dist/cursor-direct-bridge.mjs
```

### Opencodex（非 Cursor 推論）と OpenAI 互換設定（任意）

**Cursor Direct 自体は必須**です（plugin・Node・secret・`/health` が無いと install/smoke が失敗します）。
そのうえで、Opencodex の追加推論先を gateway.env から設定できます。登録済み provider ID は
`opencodex` だけを使い、OpenAI 互換 endpoint / named proxy の接続情報は次の変数で
指定します。

| 変数 | 用途 |
|---|---|
| `HERMES_MODEL_PROVIDER` | `cursor`（既定）または `opencodex`。未設定・空文字・`cursor` は `cursor`、それ以外の値は `opencodex` に正規化 |
| `OPENAI_API_KEY` | `HERMES_MODEL_PROVIDER=opencodex` で OpenAI API 互換 endpoint を使う場合の API key（必要な構成のみ） |
| `OPENAI_BASE_URL` | Opencodex が接続する OpenAI 互換 endpoint |
| `HERMES_CUSTOM_PROVIDERS_JSON` | Opencodex が参照する named OpenAI 互換接続先の JSON 配列（`name`/`base_url` 必須、`key_env`/`api_mode` 任意） |

例:

~~~bash
# OpenAI API 互換 endpoint を Opencodex で使用
HERMES_MODEL=gpt-4.1
HERMES_MODEL_PROVIDER=opencodex
OPENAI_API_KEY=sk-...
OPENAI_BASE_URL=https://api.openai.com/v1

# または named proxy を Opencodex の接続先として登録
HERMES_MODEL_PROVIDER=opencodex
HERMES_CUSTOM_PROVIDERS_JSON='[{"name":"my-proxy","base_url":"http://127.0.0.1:8080/v1","key_env":"MY_PROXY_KEY","api_mode":"chat_completions"}]'
MY_PROXY_KEY=...
~~~

`opencodex` の Codex 接続は Hermes 側の OAuth/`auth.json` を使う想定で、OCI preflight は API key を強制しません。
旧値 `openai-api` / `openai-codex` / `custom` はすべて `opencodex` に正規化されるため、
provider ID としては使用しません。

## インストール

リポジトリを OCI にコピー（または Terraform の repository_url で bootstrap）した後、
次を実行します。

~~~bash
sudo install -d -m 0750 /etc/hermes-secretary
sudo cp hermes-secretary-design/deployment/oci/gateway.env.example \
  /etc/hermes-secretary/gateway.env
sudo chmod 600 /etc/hermes-secretary/gateway.env
sudoedit /etc/hermes-secretary/gateway.env

# Cursor Direct（必須）— 値は /etc/hermes-secrets に置く
sudo install -d -m 0750 -o root -g hermes /etc/hermes-secrets
sudo install -o root -g hermes -m 0600 /dev/null /etc/hermes-secrets/cursor-direct.key
sudo install -o root -g hermes -m 0600 /dev/null /etc/hermes-secrets/cursor-api.key
# 例: openssl rand -hex 32 | sudo tee /etc/hermes-secrets/cursor-direct.key >/dev/null
# gateway.env に HERMES_MODEL, HERMES_MODEL_PROVIDER=cursor または opencodex,
# HERMES_CURSOR_DIRECT_KEY_FILE=/etc/hermes-secrets/cursor-direct.key,
# CURSOR_API_KEY_FILE=/etc/hermes-secrets/cursor-api.key を設定

sudo install -o root -g root -m 0600 google-service-account.json \
  /etc/hermes-secretary/google-service-account.json
sudo chmod 600 /etc/hermes-secretary/google-service-account.json
# install.sh changes this to root:hermes 0640 so the hermes service user can read it.

sudo hermes-secretary-design/deployment/oci/install.sh
sudo hermes-secretary-design/deployment/oci/smoke-test.sh
~~~

install.sh は general / calendar / researcher Profile について、既存の operator ファイルを上書きしません。
`SOUL.md` が無い場合は design リポジトリの `profiles/<name>/SOUL.md` と
`profiles/<name>/system-prompt.md` を空行1行で連結して作成します。
`system-prompt.md` が無い場合は design 側の同名ファイルをコピーします。
design ファイルが無いときだけ `deployment/oci/profiles/` の薄いテンプレートを fallback として使います。

install.sh は secretary plugin の後に常に Cursor Direct plugin を
`${HERMES_HOME}/plugins/model-providers/cursor/` へ配置し、bridge bundle の存在を検証します。
Node が見つからない場合も preflight 前に失敗します。

gateway.env の API_SERVER_KEY は最低16文字の強い値にし、HERMES_API_KEY も同じ値に
すると外部 Profile Router と手動診断の両方で同じ loopback 認証を使えます。API server
は loopback のみで待ち受けるため、OCI の security list で8642を外部公開しません。

初回の接続確認だけなら、Google 認証を用意する前に gateway.env の
CALENDAR_PROVIDER=fake と CALENDAR_REFERENCE_DB=:memory: を設定できます。ただし fake
provider はプロセス再起動でデータが消えるため、本番相当の確認は Google provider で
行ってください。Cursor Direct の設定とシークレットは fake calendar でも必須です。

## Discord からの確認

サービス起動後、calendar チャンネルで Bot を mention して「今日の予定を確認して」と送ります。
Calendar Profile は最初に secretary_current_datetime を使って現在日時・曜日・Timezoneを
確定し、その後 calendar_list_events を呼び出します。作成・更新・削除は候補を特定して
から composite tool を1回だけ呼びます。

general チャンネルでは総合窓口として受け、Calendar 依頼は `invoke_profile` で calendar へ、
deep research 依頼は `invoke_profile` で researcher へ委譲します。researcher は Discord channel
route ではなく child Profile です。深い調査の委譲には gateway.env の
`HERMES_ALLOWED_TARGET_PROFILES` に `researcher` を含めてください。

ログと状態:

~~~bash
sudo systemctl status hermes-secretary-minimal.service
sudo journalctl -u hermes-secretary-minimal.service -f
curl --fail http://127.0.0.1:8642/health
~~~

smoke-test.sh は生成済み `config.yaml` と各 Profile の `model.provider` が
runtime の正規化結果（未設定・空文字・`cursor` は `cursor`、それ以外は `opencodex`）
と一致することを確認し、gateway `/health` の後、
Cursor シークレットファイルの存在（`HERMES_CURSOR_DIRECT_KEY_FILE`、API key / access token の
XOR、refresh は access token 必須）を検証してから、loopback key の Bearer で Cursor Direct
`/health` を最大約30秒リトライします。install.sh も config 生成直後に同様の provider 検証を
行います。シークレット値は出力しません。

## Calendar reference retention

install.sh は次の systemd unit を配置し、timer を常に enable します。
`START_SERVICE=1`（既定）なら gateway 再起動と同時に timer も起動します。

* `hermes-secretary-calendar-retention.service` — oneshot。`CALENDAR_REFERENCE_DB` の SQLite を
  `jobs.retention_runner` で掃除します。
* `hermes-secretary-calendar-retention.timer` — 毎日 1 回（`OnCalendar=daily`、`Persistent=true`）。

確認:

~~~bash
sudo systemctl list-timers hermes-secretary-calendar-retention.timer
sudo systemctl status hermes-secretary-calendar-retention.timer
sudo journalctl -u hermes-secretary-calendar-retention.service
~~~

## Terraform

terraform サブディレクトリは VCN、public subnet、SSHだけの ingress、compute instance
までを作成します。Secrets は Terraform state や user-data に入れません。

~~~bash
cd hermes-secretary-design/deployment/oci/terraform
cp terraform.tfvars.example terraform.tfvars
${EDITOR:-vi} terraform.tfvars
terraform init
terraform plan
terraform apply
~~~

apply 後、output の public_ip に SSH し、Hermes の install、gateway.env、Google JSON、
Cursor シークレットを配置して install.sh を実行します。Terraform provider の OCI 認証は
通常の OCI CLI config または variables で用意してください。repository_url が空なら
bootstrap はホスト準備だけで止まり、Secrets を受け取らない設計です。

## 運用上の注意

* API server 8642 と SSH 22 以外の inbound は開けません。Discord は outbound gateway
  接続を使うため inbound webhook は不要です。
* gateway.env、Google JSON、Cursor シークレット（`/etc/hermes-secrets/`）はバックアップ・
  ログ・Git に入れません。
* Profile を増やすときは HERMES_ALLOWED_TARGET_PROFILES、profile_routes、toolset
  policy と plugin の allowlist を同時に変更し、まず smoke test を再実行します。
* この README と Terraform は OCI 上での実機デプロイを「検証済み」とは言いません。
  Hermes 本体の手動インストール、gateway.env、Google JSON、Cursor シークレット、
  Discord 設定は operator が各環境で確認してください。
