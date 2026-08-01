# OCI minimal deployment

このディレクトリは、Hermes Gateway、Discord、Calendar Profile、共有日時ツール、
最小 Profile Router だけを OCI Linux に載せるための実行資産です。Calendar の5操作は
リポジトリの tools/Calendar-agent をそのまま使い、Hermes plugin は薄い境界として動きます。

## 構成

* Discord Gateway は指定 Guild の general / calendar チャンネルを Profile にルーティングします。
  gateway.env の `DISCORD_GENERAL_CHANNEL_ID` と `DISCORD_CALENDAR_CHANNEL_ID` を設定し、
  それぞれ general / calendar Profile へ接続します。
* loopback の Hermes API server を 127.0.0.1:8642 で有効化します。
* invoke_profile は HERMES_ALLOWED_TARGET_PROFILES にある Profile だけを呼び出します。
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

1. OCI Ubuntu ARM64 インスタンス（A1 Flex 推奨）と固定 public IP。
2. Hermes を /opt/hermes/venv に手動でインストール済みで、/opt/hermes/venv/bin/hermes が
   実行可能であること（install.sh は Hermes 本体を入れません）。モデルの provider credential は
   Hermes の通常設定で用意します。
3. Discord Bot に対象 Guild の View Channel、Send Messages、Read Message History、
   Create Public Threads（auto_thread を使う場合）の権限。
4. Google Calendar API を有効化し、サービスアカウントに対象 Calendar を共有。
   サービスアカウント JSON はリポジトリ外の root-only ファイルに置きます。

## インストール

リポジトリを OCI にコピー（または Terraform の repository_url で bootstrap）した後、
次を実行します。

~~~bash
sudo install -d -m 0750 /etc/hermes-secretary
sudo cp hermes-secretary-design/deployment/oci/gateway.env.example \
  /etc/hermes-secretary/gateway.env
sudo chmod 600 /etc/hermes-secretary/gateway.env
sudoedit /etc/hermes-secretary/gateway.env

sudo install -o root -g root -m 0600 google-service-account.json \
  /etc/hermes-secretary/google-service-account.json
sudo chmod 600 /etc/hermes-secretary/google-service-account.json
# install.sh changes this to root:hermes 0640 so the hermes service user can read it.

sudo hermes-secretary-design/deployment/oci/install.sh
sudo hermes-secretary-design/deployment/oci/smoke-test.sh
~~~

install.sh は general / calendar Profile について、既存の operator ファイルを上書きしません。
`SOUL.md` が無い場合は design リポジトリの `profiles/<name>/SOUL.md` と
`profiles/<name>/system-prompt.md` を空行1行で連結して作成します。
`system-prompt.md` が無い場合は design 側の同名ファイルをコピーします。
design ファイルが無いときだけ `deployment/oci/profiles/` の薄いテンプレートを fallback として使います。

gateway.env の API_SERVER_KEY は最低16文字の強い値にし、HERMES_API_KEY も同じ値に
すると外部 Profile Router と手動診断の両方で同じ loopback 認証を使えます。API server
は loopback のみで待ち受けるため、OCI の security list で8642を外部公開しません。

初回の接続確認だけなら、Google 認証を用意する前に gateway.env の
CALENDAR_PROVIDER=fake と CALENDAR_REFERENCE_DB=:memory: を設定できます。ただし fake
provider はプロセス再起動でデータが消えるため、本番相当の確認は Google provider で
行ってください。

## Discord からの確認

サービス起動後、calendar チャンネルで Bot を mention して「今日の予定を確認して」と送ります。
Calendar Profile は最初に secretary_current_datetime を使って現在日時・曜日・Timezoneを
確定し、その後 calendar_list_events を呼び出します。作成・更新・削除は候補を特定して
から composite tool を1回だけ呼びます。

general チャンネルでは総合窓口として受け、Calendar 依頼は `invoke_profile` で calendar へ
委譲します。両方の Channel ID を gateway.env に入れ、Bot がそのチャンネルを読めることを
確認してください。

ログと状態:

~~~bash
sudo systemctl status hermes-secretary-minimal.service
sudo journalctl -u hermes-secretary-minimal.service -f
curl --fail http://127.0.0.1:8642/health
~~~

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

terraform サブディレクトリは VCN、public subnet、SSHだけの ingress、A1 Flex instance
までを作成します。Secrets は Terraform state や user-data に入れません。

~~~bash
cd hermes-secretary-design/deployment/oci/terraform
cp terraform.tfvars.example terraform.tfvars
${EDITOR:-vi} terraform.tfvars
terraform init
terraform plan
terraform apply
~~~

apply 後、output の public_ip に SSH し、Hermes の install、gateway.env、Google JSON を
配置して install.sh を実行します。Terraform provider の OCI 認証は通常の OCI CLI
config または variables で用意してください。repository_url が空なら bootstrap は
ホスト準備だけで止まり、Secrets を受け取らない設計です。

## 運用上の注意

* API server 8642 と SSH 22 以外の inbound は開けません。Discord は outbound gateway
  接続を使うため inbound webhook は不要です。
* gateway.env と Google JSON はバックアップ・ログ・Git に入れません。
* Profile を増やすときは HERMES_ALLOWED_TARGET_PROFILES、profile_routes、toolset
  policy と plugin の allowlist を同時に変更し、まず smoke test を再実行します。
* この README と Terraform は OCI 上での実機デプロイを「検証済み」とは言いません。
  Hermes 本体の手動インストール、gateway.env、Google JSON、Discord 設定は operator が
  各環境で確認してください。
