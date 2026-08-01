# OCI minimal deployment

このディレクトリは、Hermes Gateway、Discord、Calendar Profile、共有日時ツール、
最小 Profile Router だけを OCI Linux に載せるための実行資産です。Calendar の5操作は
リポジトリの tools/Calendar-agent をそのまま使い、Hermes plugin は薄い境界として動きます。

## 構成

* Discord Gateway は指定 Guild/Channel を calendar Profile にルーティングします。
* loopback の Hermes API server を 127.0.0.1:8642 で有効化します。
* invoke_profile は HERMES_ALLOWED_TARGET_PROFILES にある Profile だけを呼び出します。
* calendar plugin は CalendarToolset → CalendarService → GoogleCalendarProvider と
  SQLite ReferenceRepository を使います。初回 smoke では CALENDAR_PROVIDER=fake に切り替えられます。
* secretary_current_datetime は全 Profile で利用でき、相対日付の基準を明示します。

## 前提

1. OCI Ubuntu ARM64 インスタンス（A1 Flex 推奨）と固定 public IP。
2. Hermes を /opt/hermes/venv にインストール済みで、/opt/hermes/venv/bin/hermes が
   実行可能であること。モデルの provider credential は Hermes の通常設定で用意します。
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

gateway.env の API_SERVER_KEY は最低16文字の強い値にし、HERMES_API_KEY も同じ値に
すると外部 Profile Router と手動診断の両方で同じ loopback 認証を使えます。API server
は loopback のみで待ち受けるため、OCI の security list で8642を外部公開しません。

初回の接続確認だけなら、Google 認証を用意する前に gateway.env の
CALENDAR_PROVIDER=fake と CALENDAR_REFERENCE_DB=:memory: を設定できます。ただし fake
provider はプロセス再起動でデータが消えるため、本番相当の確認は Google provider で
行ってください。

## Discord からの確認

サービス起動後、対象チャンネルで Bot を mention して「今日の予定を確認して」と送ります。
Calendar Profile は最初に secretary_current_datetime を使って現在日時・曜日・Timezoneを
確定し、その後 calendar_list_events を呼び出します。作成・更新・削除は候補を特定して
から composite tool を1回だけ呼びます。

ログと状態:

~~~bash
sudo systemctl status hermes-secretary-minimal.service
sudo journalctl -u hermes-secretary-minimal.service -f
curl --fail http://127.0.0.1:8642/health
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
