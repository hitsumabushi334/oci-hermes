# OCI minimal deployment

このディレクトリは、Hermes Gateway、Discord、Calendar Profile、Researcher Profile、
共有日時ツール、最小 Profile Router、**Cursor Direct / OpenCodex loopback model providers** を
OCI Linux に載せるための実行資産です。Calendar の5操作はリポジトリの tools/Calendar-agent を
そのまま使い、Hermes plugin は薄い境界として動きます。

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

## モデルとプロバイダー

推論の Source of Truth (SoT) は `config/models.yml` です。Profile の継承と
ルーティングは `config/profiles.yml`、Profile ごとの toolset は
`config/toolsets.yml` が管理します。`profile_model_defaults` を全 Profile が継承し、
`profile_model_overrides` が必要な Profile だけを上書きします。通常の OCI deploy では
`HERMES_MODEL` は不要であり、モデル変更は `models.yml` の
`model_aliases.*.upstream_model` を編集して行います。生成された config にはシークレットや
vendor token は書き込まれません。

登録済み provider は `opencodex` と `cursor` だけです。各 Profile の effective policy は
alias → provider registry を通じて解決され、未知・無効化された provider、未登録 alias、
classification 不許可は preflight で fail-closed になります。`HERMES_MODEL_PROVIDER`、
`HERMES_MODEL`、`OPENAI_BASE_URL`、`HERMES_CUSTOM_PROVIDERS_JSON` は旧来の Legacy
override であり、通常の SoT ではありません。設定する場合も preflight の registry 解決後に
明示的な Legacy override として検証されます。provider の typo や空値は拒否されます。

### OpenCodex loopback（独立した health）

OpenCodex は upstream 認証を所有するローカル gateway で、system-level unit が
`127.0.0.1:10100` に bind します。Hermes の provider plugin は
`HERMES_OPENCODEX_KEY`（必要な場合はローカル loopback key）だけを使い、vendor の
credential を扱いません。起動確認は次で行います。

```bash
curl --fail http://127.0.0.1:10100/healthz
```

OpenCodex `:10100` の health は Cursor Direct `:8764` と独立しています。OpenCodex が停止
しても Cursor-only profile の readiness は停止せず、Cursor bridge が停止しても
OpenCodex-only profile の readiness は停止しません。両方を使う場合は、それぞれを個別に
確認してください。

### Cursor Direct（必須）

Cursor Direct は OCI minimal の必須 provider boundary です。install / preflight /
smoke-test は推論の既定 provider に関係なく、loopback bridge と credential file を確認します。
`gateway.env` には値そのものではなく **パスのみ**を書き、実体は `/etc/hermes-secrets/` に
置きます（install.sh が `0750 root:hermes` でディレクトリを用意し、既存ファイルは
`root:hermes 0640` に揃えます）。

| 変数 | 用途 |
|---|---|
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


OpenCodex provider plugin も同様に `${HERMES_HOME}/plugins/model-providers/opencodex/` へ配置し、system unit `deployment/systemd/opencodex.service` で `127.0.0.1:10100` を起動します。 health は `GET /healthz` で Cursor Direct と独立です。

## Legacy model environment（通常 deploy では使わない）

互換性のため旧環境変数を受け付けますが、`config/models.yml` の代わりにはなりません。
`HERMES_MODEL_PROVIDER` は `cursor` / `opencodex`、または明示的 Legacy map の
`openai-api` / `openai-codex` / `custom` だけを受け付け、それ以外は fail-closed です。
`HERMES_CUSTOM_PROVIDERS_JSON` は設定時に JSON と key env を preflight で検証しますが、
通常 path の生成 YAML に `custom_providers` は書き込みません。

旧設定の例（新規 deploy では `models.yml` を編集してください）:

```bash
# Legacy override: registry resolution の後にのみ適用される
HERMES_MODEL=legacy-model
HERMES_MODEL_PROVIDER=opencodex
OPENAI_BASE_URL=http://127.0.0.1:8080/v1
HERMES_CUSTOM_PROVIDERS_JSON='[{"name":"local","base_url":"http://127.0.0.1:8080/v1"}]'
```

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
# gateway.env に HERMES_CURSOR_DIRECT_KEY_FILE=/etc/hermes-secrets/cursor-direct.key,
# CURSOR_API_KEY_FILE=/etc/hermes-secrets/cursor-api.key を設定
# モデル/provider は config/models.yml を編集する（HERMES_MODEL は不要）。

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

smoke-test.sh は `config/models.yml` と `config/profiles.yml` から解決した effective policy に
基づき、gateway `config.yaml` と **canonical 全 Profile** の `model.provider` /
`model.default` / `model.base_url` を確認します。`HERMES_MODEL_PROVIDER` 未設定時の既定は
registry（通常 `opencodex`）であり、空文字を `cursor` へ正規化しません。
Legacy provider override が設定されている場合も、許可された provider または明示的 Legacy map
以外は fail-closed です。gateway `/health` の後、provider health は独立判定します。

* OpenCodex を使う Profile がある場合: `GET http://127.0.0.1:10100/healthz` が失敗すると
  それらの Profile は ready 扱いしません。
* Cursor Direct: OCI minimal では常に必須。シークレット検証後に `:8764/health` を最大約30秒
  リトライし、OpenCodex 障害だけでは Cursor 検査をスキップしません。

install.sh も config 生成直後に registry provider を検証します。シークレット値は出力しません。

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
