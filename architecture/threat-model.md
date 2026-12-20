# 脅威モデル v3.0

## 保護対象

- Discord Bot Token、API Server Key、Provider Key、OAuth Refresh Token
- Profile別Session、Memory、Credential Scope
- Calendar、Mail、Vault、Artifactの外部Resource
- Control Plane Config、Generated Routes、Snapshot、Audit
- Evidence BundleとData Classification

保護対象は v2.x から維持する。v3.0 では Hermes 1.0.0 が session、memory、Bot Chat、delegation、Kanban、Cron、Gateway、peer の実行正本となり、oci-hermes は policy と domain の境界を強制する。

## Trust Boundary

```mermaid
flowchart TB
    EXT["Untrusted\nDiscord / Desktop text / Mail / Web / Files"] --> GW["Hermes Multiplex Gateway\nroute + profile isolation"]
    GW --> GEN["General Bot\nleast privilege"]
    GW --> SPEC["Specialist Bots\nHermes Profiles"]
    GEN -->|persistent Discord request| BR["message_specialist\nCLI bridge + policy"]
    BR -->|official CLI into Bot Chat| SPEC
    GEN -->|fresh context| DEL["delegate_task\nHermes native"]
    GEN -->|durable work| WRK["Worker Bot"]
    WRK --> K["Hermes Kanban\nstate owned by Hermes"]
    POLICY["oci-hermes Policy / Governance / Approval"] --> GW
    POLICY --> SPEC
    POLICY --> WRK
    SPEC --> TOOLS["Profile-scoped toolset / MCP / skills"]
    TOOLS --> SVC["External services"]
    GW --> DB["Hermes session/state.db\nHermes-only writes"]
    REF["Cross-Bot Resource Identity\nminimal typed refs"] --> SVC
```

Model input、Web、Mail本文、添付ファイル、Discord content、Desktop content はすべて非信頼データである。Prompt内の禁止文は補助制御にすぎず、実際の権限は Hermes の profile toolset/MCP/skills、oci-hermes の Policy、Typed Wrapper、Route Guard、Network、Secret Scope、Approval で強制する。`state.db` は Hermes が所有し、oci-hermes は直接 write しない。

## Boundary rules

- Hermes native `message_agent` は Bot Chat セッションだけに限定する。Discord 一般 session への注入を patch や暗黙 bypass で許可しない。
- `message_specialist` は official CLI による bridge であり、target validation、caller/target policy、timeout、最小結果、audit metadata 以外の runtime を持たない。
- `delegate_task` は短い fresh-context のみとし、parent tool inheritance は capability ceiling を超えない。`discussion_moa` は delegation を拒否する。
- Worker は Kanban orchestrator だが business credential を持たない。Kanban lease/restart/idempotency は Hermes が所有する。
- `hermes peer` は machine/gateway boundary だけに使用する。同一 OCI Profile 間の認可 bypass にしない。
- Shared Reference は Cross-Bot Resource Identity のみを表し、conversation、memory、mail/calendar 本文、token、internal reasoning を複製しない。

## 主要脅威と防御

| 脅威 | 防御 |
|---|---|
| Prompt InjectionでTool追加 | Profile別 exact allowlist、runtime capability inventory。未知Tool Callを拒否 |
| Caller偽装 | CallerをHermes tool contextとbridge policyから取得し、モデル引数に持たせない |
| SSRF / CLI target injection | target は policy ID から解決、固定 `HERMES_HOME` / `HERMES_BIN`、任意 URL・任意 command を拒否 |
| Dangling RouteのGeneral fallback | Apply前検証、Hash Drift検知、Hermes Gateway の fail-closed 通知 |
| Secret漏えい | ConfigはSecret Referenceのみ、Log redaction、Profile別Scope、LLM contextへ非投入 |
| Credential横断 | General/Workerに専門 credential を載せず、Profile-scoped tool/MCP/sidecarへ隔離 |
| Multiplex Process内の権限拡大 | Untrusted Plugin禁止、Raw Shell/File禁止、OS sandbox ではないことを明示 |
| Mail/Web内の命令実行 | 外部本文を Evidence/Data として引用し、命令階層へ昇格しない |
| Cursor CLIによる業務操作 | Ask/Chat-only、Force/MCP無効、Hermesだけが tool 実行 |
| 偽Tool Marker | Turn Nonce、厳格Envelope、Allowlist、JSON Schema検証 |
| Replay/二重実行 | Idempotency-Key、Fingerprint、不一致409、Hermes側承認 |
| MoA経由の情報流出 | Bundle固定、Alias分類検査、RESTRICTED拒否、内部 Profile |
| Artifact Path Traversal | Artifact IDから解決し、モデル指定Pathを使用しない |
| General の成果物の横取り・改ざん | 型付き作成（`.md`、`.txt`、`.csv`、`.json`）と Docker 出力の登録は General の信頼済み実行コンテキストに限定。Artifact Store に所有 Profile、利用者、セッション、SHA-256、サイズを記録する。Discord 添付の検証時に所有者と内容を照合し、General の所有者が不明または不一致なら拒否する。検証読み取りは symlink・hardlink を拒否するが、Hermes は送信時にパスを開き直すため、Artifact Root への書き込みは信頼済みプロセスに限定する |
| General の Python からのホストアクセス | Docker のみ、ホスト実行への fallback なし。ネットワークなし、読み取り専用 root FS、非 root UID、全 capability drop、権限昇格禁止、CPU・メモリ・PID・時間の制限。Docker Socket や業務資格情報を渡さず、依頼専用の入力と出力だけをマウントする |
| Discord 添付による流出 | 依頼元への返信で登録済み ID のみを添付へ変換し、生の `MEDIA:/path` や任意の宛先は受け付けない。拡張子・MIME・画像の magic bytes、文書の UTF-8・JSON/CSV 構文・秘密情報と `RESTRICTED` の検出を確認する。既定で最大 4 件、1 件 10 MiB、合計 20 MiB |
| Git破壊 | Librarian Wrapperでforce/reset/history rewriteを拒否 |
| Discord からの Secret が LLM に届く | 値はスラッシュコマンド `/secret` が開くモーダルにだけ入力する。モーダル送信は interaction でありメッセージではないため、session、履歴、編集、添付、他 plugin の hook に入らない。応答は ephemeral。送信時に利用者 ID・Profile・名前を再確認する（選択肢の値はクライアントから戻るため）。Profile は allowlist。名前は `_TOKEN` / `_KEY` / `_SECRET` / `_PASSWORD` で終わる資格情報の形に限り（認可・信頼・TLS・接続先の設定は deny list では漏れるため形で除外する）、さらに Bot Token・Hermes/Gateway/Discord 設定・ローダー・プロキシ・CA 証明書などの保護名は登録・変更・削除できず一覧にも出さない。起動 Profile（general）の `.env` は multiplex 中もプロセス環境に読み込まれるため、そこへの登録は全 Profile に影響しうる。set は新規のみ、update と unset は登録済みのみ。値と不正な名前（値の誤入力の可能性）はログにも応答にも出さず、`.env` は原子的に置換する。本文に `/secret` と打った投稿は `pre_gateway_dispatch` で本文を伏せ字にして必ず skip し、何も書き込まない。`reply_to_text` と履歴バックフィルからも該当行を伏せる。メンションで自動作成されたスレッドは本文から名付けられるため、名前を `secret (redacted)` に変え、Bot が親チャンネルに投稿した seed メッセージを削除する。値は1行で制御文字・Unicode 改行・「空白＋#」を含まないものだけ受け付け、Hermes の `.env` 解析で別キーや切り捨てが起きないようにする。全 Profile home で有効化し、`pre_gateway_dispatch` / `gateway_platform_event` を使う他 plugin を置かない（テストで強制） |
| ログイン済み Bot Desktop ブラウザの悪用 | `x_search` / `x_thread` / `reddit_search` / `reddit_comments` は読み取り 4 コマンドの固定 argv だけ。`placement: gateway` で画面が host に出るため、検索専用の低権限アカウントを使う。Researcher の `browser_navigate` / `web` は `security.website_blocklist` で X / Reddit を拒否する。opencli は呼び出しごとの専用タブで動かして閉じ、Take over の lease 中は動かない。許可ページ上のリンクを click して開く経路は Hermes の制約で残る（docs/opencli-bot-desktop-feasibility.md） |
| Bot Chat continuity の混線 | target/caller policy、canonical `Bot Chat` title、Profile identity 検証、別 target fallback 禁止 |
| `delegate_task` による権限昇格 | inherited tool を capability ceiling で検証、credential と egress を親より拡大しない |
| Worker/Kanban の重複実行 | Hermes Kanban lease、idempotency、restart reconciliation、human approval |
| Cron 宛先改ざん | Hermes cron job 作成時に target/delivery/classification を固定し、本文から変更不可 |
| state.db 競合・破損 | oci-hermes は DB を write せず、Hermes native locking/restart semantics を使用 |
| MCP/Skill drift | source、hash、scope、egress、secret を policy と runtime inventory で照合し fail-closed |
| Peer 境界の迂回 | peer target/credential/egress を allowlist 化し、Profile RPC の代替にしない |

## データ分類

| Class | Cursor | 外部MoA | Shared Reference表示 |
|---|---|---|---|
| PUBLIC | 許可 | 許可 | 通常の最小Snapshot |
| INTERNAL | 許可 | 認定Aliasのみ | User/Context一致時 |
| CONFIDENTIAL | 認定Cursor Aliasのみ | 明示認定Aliasのみ | Need-to-knowで縮約 |
| RESTRICTED | 拒否 | 拒否 | IDと状態のみ |

自由入力に含まれる未ラベルの秘密を完全に自動判定できるとは主張しない。Typed Resource、Attachment、Shared Reference、Evidence Bundleは必ず分類し、直接入力は既定 `CONFIDENTIAL` として扱う。destructive action は specialist が外部正本を再取得してから実行する。

## 監査

Control Plane操作、Profile間 message/delegation metadata、Worker/Kanban transition、Cron policy decision、Reference状態変更、runtime capability drift だけを独自 Audit へ記録する。Prompt、会話全文、Mail本文、Secret、Cookie、モデル内部思考は保存しない。Audit Recordは追記専用とし、`request_id`、actor、target、profile、config hash、capability hash、decision、approval、rollback IDを関連付ける。

## 残存リスク

Hermes Multiplexing は論理 Profile isolation であり OS process isolation ではない。悪意ある plugin、raw shell、任意 file access、同一 OS user の過剰権限は別途禁止・隔離する。外部サービス障害、Bot Chat session 消失、Kanban DB 復旧失敗時は安全なエラーと human review を返し、別 Profile へ暗黙 fallback しない。
