# Cursor split-host fallback retirement

Cursor Provider は Hermes plugin 内の同梱 Node runtime から Cursor AgentService へ直接接続する。
旧 split-host 経路は有効化しない。A1 で runtime が起動できない場合は
`models.yml.providers.cursor.enabled=false` として fail-closed にし、資格情報や会話を別 host
へ自動転送しない。

`deployment/systemd/x86-fallback/` に残る stunnel 設定例は他の private service 向けの参照資料で
あり、Cursor Direct Bridge の起動・依存・受入経路には含めない。Cursor の production gate は
A1 上の loopback health、Composer 2.5 streaming、Hermes tool round-trip、空応答検出を実機で
通過することとする。
