# opencli on the Bot Desktop: feasibility

## 結論

Researcher に X と Reddit の検索を持たせる方法として、opencli（`@jackwener/opencli` 2.0.2）を Bot Desktop のブラウザへ CDP で接続する構成は成立する。ただし条件が一つある。`bot_desktop.placement` を `gateway` にして、画面とブラウザを gateway host で動かすこと。ログインは自動化せず、Hermes Desktop の Take over で人が行う。

`secretary_social_search` は読み取り専用の 4 tool として実装した。それぞれ opencli の 1 コマンドだけを固定 argv で呼ぶ。

| tool | opencli コマンド | 用途 |
|---|---|---|
| `x_search` | `twitter search` | X の投稿検索 |
| `x_thread` | `twitter thread` | 投稿と返信スレッドの取得 |
| `reddit_search` | `reddit search` | Reddit の投稿検索 |
| `reddit_comments` | `reddit read` | 投稿とコメントの取得。書き込みの `reddit comment` は使わない |

インストールは `deployment/oci/install.sh` の `INSTALL_OPENCLI` で自動化した。

## 確認した事実

これらは opencli 2.0.2 と Hermes 0.22.4 のソースを読んで確かめた。実機の OCI 上ではまだ動かしていない。

- opencli は `OPENCLI_CDP_ENDPOINT` が設定されると Browser Bridge 拡張を使わず、CDP 直結モードで動く（`src/runtime.ts`）。`http://127.0.0.1:<port>` を渡すと `/json` からページの target を一つ選び、その WebSocket に接続する（`src/browser/cdp.ts`）。
- 終了時は WebSocket を閉じるだけで、ブラウザは終了しない（`CDPBridge.close`）。ログイン済みの Bot Desktop のブラウザは残る。
- 既存のタブを一つ選んで移動する。選ぶタブは、url か title に `OPENCLI_CDP_TARGET` を含むものが優先される（`selectCDPTarget`）。そこで plugin は呼び出しごとに DevTools の `/json/new` で `about:blank#opencli-<uuid>` のタブを開き、その文字列を `OPENCLI_CDP_TARGET` に渡し、終了後に `/json/close` で閉じる。Researcher の `browser` tool が使うタブは移動させず、X や Reddit を表示したタブも残さない。
- `twitter search` と `reddit search` はどちらも `Strategy.COOKIE` で、ブラウザのログイン cookie を使う。
- npm パッケージの依存に puppeteer や playwright はなく、ブラウザのダウンロードは起きない。`postinstall` はシェル補完の配置と adapter override の整理だけなので、`--ignore-scripts` で省いてよい。Node は 20.18.1 以上が必要。
- Hermes の Bot Desktop ブラウザは `--remote-debugging-port=0` で起動し、user-data-dir に `DevToolsActivePort` を書く。`tools.bot_desktop.browser.running_instance_cdp_port(str(profile_dir()))` がポートを返す。この関数は host 上のファイル、pid、`127.0.0.1` を見る。
- `placement: auto` で terminal backend が docker の場合、画面とブラウザは sandbox コンテナの中で動く（`tools/bot_desktop/placement.py`）。その場合、host 側の opencli からは DevTools ポートに届かない。そのため `gateway` を明示した。

## 未検証の点

- OCI の Ampere（arm64）で、Hermes が配る Chromium と opencli の X / Reddit adapter が動くか。
- X のサイト変更で opencli の adapter が壊れる頻度。版は `versions.lock.yml` で固定し、更新は canary で確かめる。

## セキュリティ上のトレードオフ

1. **画面が sandbox の外に出る。** `placement: gateway` は Hermes が「境界を越える形」と呼ぶ明示 opt-in である。Researcher の `browser` tool も host のネットワークから動くことになる。Hermes はクラウドのメタデータ（`169.254.169.254` など）を常に拒否する。一方、ローカルの Chromium からは private address を拒否しない（`tools/browser_tool.py` の `_url_policy_error`）。同じ host の内部サービスに届き得る。
2. **ログイン済みのブラウザを Researcher の `browser` tool も操作できる（3 の対策で狭めた。完全には塞げない）。** 4 つの tool 自体は読み取りしか呼ばない。しかし、X や Reddit の投稿に埋め込まれた指示で、Researcher が `browser` tool からログイン済みのセッションに投稿や DM をさせられる経路が残る。要件 v3 の「Researcher は form/login と credential を持たない」とも衝突する。
3. **対策。** Researcher の Hermes 設定では、`security.website_blocklist` で x.com、twitter.com、reddit.com、redd.it を拒否する（`config/toolsets.yml` の `secretary_social_search.website_blocklist`）。`browser_navigate` と `web` tool はこれらのサイトを開けない。opencli は CDP で直接つなぐため影響を受けない。ただし Hermes 0.22.4 の website policy は明示的な navigate でしか確かめない。snapshot、click、type は表示中のページを確かめない（`tools/browser_tool.py`）。そのため opencli は専用のタブで動かし、終了後に閉じる（「確認した事実」を参照）。それでも、許可されたページ上の X / Reddit へのリンクを `browser_click` で開く経路は残る。これは Hermes の website policy の限界で、この構成では塞げない。Hermes 0.22.4 の website policy は、どこかの home の「無効」キャッシュがあると home を確かめずに許可するため、全 Profile と root でブロックリストを有効にしている。加えて、検索専用の低権限アカウントを使い、本人のアカウントではログインしない。
4. **出力の上限。** opencli の出力は 1,000,000 文字を超えると拒否する。ただし `subprocess.run` が読み終えてからの判定なので、メモリ使用量の厳密な上限ではない。

## 運用手順

1. `INSTALL_OPENCLI=auto`（既定）で `install.sh` を実行する。Bot Desktop が有効なら `/opt/opencli` に opencli が入る。
2. Hermes Desktop から Researcher の画面を起動し、Take over で X と Reddit に検索用アカウントでログインし、Hand back する。
3. Researcher に検索を頼むと `x_search` / `x_thread` / `reddit_search` / `reddit_comments` が使われる。画面かブラウザが止まっていれば、tool は起動を促すエラーを返す。
