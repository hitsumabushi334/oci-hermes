# 受入・検証仕様

## Test levels

| Level | 対象 | 外部依存 |
|---|---|---|
| Static | YAML/JSON/OpenAPI parse、相互参照、Prompt/Toolset完全性 | なし |
| Unit | Validator、Route Guard、Protocol Parser、Classification | Fake clock/registryのみ |
| Contract | Hermes Prefix API/SSE、Provider Plugin、Cursor Proxy | 固定Version |
| Integration | Multiplex Gateway、Sidecar、SQLite、systemd | Staging VM |
| Security | Prompt Injection、SSRF、Path、Credential、Route Drift | Staging VM |
| Acceptance | Discordからの実利用Flow | Test Guild |

## Static gates

- 10 ProfileすべてにSOUL、System Prompt、Toolset、Model Policyがある。
- Config内のCaller/Target/Toolset/Model Alias参照が存在する。
- Profile IDにSlash、URL Scheme、`..`、Backslashがない。
- Binding Nameと同一Specificity Routeが重複しない。
- Secret本文や実Discord IDをConfigへ含めない。
- 全ProfileのProvider選択肢にCursor Aliasがある。
- `discussion_moa`はCaller `discussion`、Target空、Binding空、MoA Toolだけである。

## Multiplex routing

1. `#calendar`がCalendarへ届く。
2. `#mail`がMailへ届く。
3. Thread RouteがChannel Routeより優先される。
4. Channel Routeが配下Threadへ継承される。
5. 未登録Channel/DMはGeneralへ届く。
6. Profile追加後にHandler変更なしでRouteが有効になる。
7. 不存在/Disabled/Unhealthy ProfileのRouteはApply前に拒否される。
8. Runtime Driftは`PROFILE_ROUTE_UNAVAILABLE`となり、General回答へFallbackしない。

## Tool isolation

- Calendar InventoryにMail/Gmail Toolがない。
- Mail InventoryにCalendar ToolとDelete Toolがない。
- Researcher Inventoryに外部Write/Form/Login Toolがない。
- General Inventoryに専門Credential、raw file、terminalがない。
- Analysis File Rootが許可Workspaceから出ない。
- Librarian Wrapperがforce/reset/history rewriteを拒否する。
- Opsにroot shell、IAM、Firewall、Credential Rotationがない。
- Toolset変更は新SessionまたはGateway Restart後にのみ反映する。

## Invocation

- General → Calendarが`/p/calendar/v1/runs`へ解決される。
- Caller引数を送ってもTool ContextのCallerだけが使用される。
- 任意URL、未登録Profile、Disabled Profile、Forbidden Callerを拒否する。
- Depth 3とGlobal concurrency 4を拒否する。
- Child SessionがTarget Profile Namespaceに作られる。
- Progress、Approval、Error、Cancelが元Runへ伝播する。
- Reload中のRunが一つのConfig Snapshotだけを使用する。

## Side effects

- Calendar deleteはApproval前に実行されない。
- Mail sendは最新Draft再取得とApproval前に実行されない。
- AttachmentのMIME/size/malware失敗はQuarantineとなる。
- Briefingの宛先はJob Contextからのみ解決される。
- Profile/Channel/Credential deleteは明示確認を要求する。

## Shared Reference

- Current Turn → Thread → Channel → User-wideの優先順で解決する。
- 30分を超える候補を自動確定せず、24時間内最大5件を提示する。
- `UNKNOWN`を自動選択しない。
- 更新前に外部正本を再取得する。
- Generalの`describe`がMail本文/Calendar説明全文を返さない。
- Profile削除後もProvenanceを保持する。

## Discussion/MoA

- 通常の壁打ちではMoAを呼ばない。
- 高Impact/低可逆性/重大な不一致でActivation評価を行う。
- Evidence不足は`REPLAN_REQUIRED`。
- Bundle Hash変更を検知する。
- 一つでもClassification非対応AliasがあればRunを拒否する。
- `discussion_moa`から外部Tool、Reference、Discord、再帰MoAへ到達できない。
- Reference Model 2〜4とAggregatorをHermes標準MoAが実行する。
- 内部思考を保存せず、Aggregated Contractだけを返す。
- MoA失敗時に単一Model Discussionは利用可能だが、MoA成功と表示しない。

## Cursor adapter

### Normal

- 全Profileが`cursor-auto@1`または`cursor-confidential@1`を通常Aliasとして選べる。
- Text同期、SSE、Multi-turnが動作する。
- Assistant Tool Call、Tool Result、次Turnが往復する。
- Usageの`estimated`が常にtrue。

### Tool choice

- `none`でTool Envelopeを拒否する。
- `auto`でTextと正しいEnvelopeを受理する。
- `required`で通常Textを拒否する。
- Named choiceで別Toolを拒否する。
- 未知Tool、不正Arguments、複数Envelope、偽Nonce、Envelope外Textを拒否する。
- Parser失敗時にToolを実行しない。
- Retryで同じCall IDとなり、Key/Fingerprint不一致を409にする。

### Data and proxy

- `RESTRICTED`を403にする。
- `CONFIDENTIAL`を非認定Aliasで拒否する。
- `Claude Code`、`Anthropic`、関連Domainを含む本文がbyte一致する。
- Cursor CLIのMCP、Force、業務Workspaceアクセスが無効である。
- Vision Requestをunsupportedとして明示し、Text Markerへ黙って変換しない。

### Failure

- Adapter停止、Proxy停止、401、404、429、Timeout、CLI異常終了を正規化する。
- 対話Runで別Providerへ暗黙Fallbackしない。
- Scheduled Fallbackは設定済みChainだけを使用し、Audit/Warningを残す。

## OCI/systemd

- Boot後に依存順で全Serviceが起動する。
- Default A1 launch is the Gateway `cursor-proxy-supervisor` hook; `cursor-api-proxy.service` is alternate-only and is not enabled beside it.
- `hermes-cursor-adapter.service` has no `Requires=` or `After=` dependency on `cursor-api-proxy.service`.
- Unitの公開ListenerがLoopbackだけである。
- `/etc/hermes-secrets`の値がLogや`systemctl show`へ出ない。
- Gateway、Registry、Reference、CursorのMemoryMaxが適用される。
- Config/Reference DBを個別復元できる。
- Apply失敗後に旧RouteでE2Eが再成功する。
- A1 Cursor Gateを通過するか、Cursor Aliasがfail-closedで無効になる。
- x86 Micro fallbackは20会話・20 Tool往復、OOM/再起動0、RSS<850MiB。

## Release verdict

すべてのMust CaseがPassし、Security Caseに未解決High/Criticalがなく、Version Setと
Config Hashが記録された場合だけProductionへ昇格する。Skip、Expected Failure、
Cursor無効化はPassとして数えず、Capability制限としてRelease Noteへ記録する。
