# x86 Micro Cursor Proxy fallback

## Scope

A1上でCursor CLIがPhase 0を通過しない場合だけ、`cursor-api-proxy`とCursor CLIを
同一VCNのPrivate Subnetにある`VM.Standard.E2.1.Micro`へ分離する。Hermes Gateway、
Cursor Adapter、Control Plane、Shared ReferenceはA1に残す。

```text
A1 hermes-cursor-adapter :8764
  -> A1 stunnel client 127.0.0.1:8766
  -> private VCN mTLS
  -> x86 stunnel server <private-ip>:8766
  -> x86 cursor-api-proxy 127.0.0.1:8765
  -> Cursor Agent CLI
```

Proxyを直接VCNへListenさせない。NSGはA1 Private IPからx86のTunnel Portだけを許可し、
Internet Gateway、Public IP、0.0.0.0/0 Ingressを設定しない。

この構成ではA1の`cursor-proxy-supervisor` Hookと
`cursor-api-proxy.service`を有効化しない。Adapterは8766のmTLS Tunnelだけを
使用し、A1上のLoopback Proxy launch pathと併用しない。

## A1 changes

1. `stunnel-a1-client.conf.example`を実値へRenderする。
2. Tunnel CA、Client Certificate、Keyを`0640 root:<tunnel-group>`で配置する。
3. `hermes-cursor-adapter.service.d/override.conf`を配置し、AdapterをA1上の
   Local Proxyではなくx86 Tunnel経路へ固定する（Proxy依存は追加しない）。
4. `cursor-adapter-x86.env.example`を
   `/etc/hermes-secretary/cursor-adapter-x86.env`へ配置する。
5. `systemctl daemon-reload`後、Tunnel Health、Adapter Healthの順に確認する。

## x86 changes

1. Cursor Proxy/CLIだけをPinned ArtifactからInstallする。
2. `stunnel-x86-server.conf.example`を実値へRenderする。
3. `cursor-api-proxy.service.d/override.conf`を配置する。
4. 2〜4GBのEncrypted Swapを作り、再起動後にも暗号化Keyが永続化されない構成を
   検証する。
5. Proxyは`127.0.0.1:8765`、Ask Mode、chat-only workspace、MCP無効で起動する。

## Promotion gate

- 同時実行1
- 通常会話20回
- Tool Call/Result往復20回
- OOM 0
- Service restart 0
- Peak RSS 850MiB未満
- 本文・Prompt Log 0件
- mTLS不正Clientの接続成功0件

一つでも満たさない場合、Control Planeから
`models.yml.providers.cursor.enabled=false`を通常のAtomic Applyで反映し、外部x86_64
実行先が用意されるまでCursor Aliasを公開しない。
