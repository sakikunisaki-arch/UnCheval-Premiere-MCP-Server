# UnCheval-Premiere-MCP-Server

[English](README.md) | 日本語

編集アプリ UnCheval が作ったカット案を Adobe Premiere の**新しいシーケンス**に並べ、読み戻して照合するための、ローカル MCP サーバーと UXP プラグインです。

対応する Premiere は v26.5 以降で、v25 系は対象外です。**実機で確認済みなのは、macOS / Premiere 26.5.4 だけです。**通信（`.ccx` で入れたパネルを含む）、3 カットを並べる固定テスト、Claude Code からの操作（読み取り、配置、読み戻し）は合格しています。固定テストのシーケンスは、保存して開き直した後も変わりませんでした。**0.1.1 と 0.1.2 では、100 カットの配置で Premiere が異常終了しました。**今の 0.1.3 で配置のしかたを作り直し、固定テスト、50 カット、100 カットが合格しました。ただし、100 カットは 2 回試しただけなので、異常終了がなくなったとは言い切れません。配置の前には、必ずプロジェクトを保存してください。ほかの AI アプリ、Windows、v26.5.4 以外の版は未検証です。状況は[結果表](docs/実機確認結果.md)にあります。

独立したプロジェクトであり、Adobe による製作・承認・サポートを受けたものではありません。Adobe Premiere は Adobe の商標です。

## しくみ

```text
MCP クライアント ──stdio── MCP サーバー (Python) ──ws://127.0.0.1── UXP パネル (Premiere の中)
```

UXP は接続を待ち受けられないので、パネルの側からサーバーにつなぎます。サーバーは `127.0.0.1` だけで待ち受け、共有トークンの合わない相手を断ります。

## 準備（Mac）

1. [uv](https://docs.astral.sh/uv/getting-started/installation/) を入れ、このフォルダーで次を実行します。

   ```bash
   uv sync --python 3.12
   ```

2. Premiere にパネルを入れます。試すだけなら[手順書](docs/実機確認手順書.md)の手順 2〜3、ずっと使うなら手順 9 を見てください。
3. 次を実行し、表示されたポートとトークンをパネルに入れて「保存して接続」を押します。「合格」と出れば準備は終わりです。

   ```bash
   uv run python -m uncheval_premiere_mcp_server --check
   ```

Windows でも同じ作りですが、まだ実機で確かめていません。入手から登録までの手順は[手順書](docs/実機確認手順書.md)の手順 13 にあります。

## ツール

| ツール | 内容 |
| :--- | :--- |
| `premiere_get_status` | 接続、版、プロジェクト名、アクティブシーケンス名 |
| `premiere_list_media` | 素材の ID・名前・パス・fps・DF/NDF・解像度・開始TC・尺・音声。取れない項目は「取得不可」、付いていない In/Out 点は「未設定」 |
| `premiere_build_sequence` | 新しいシーケンスにカットを並べ、読み戻して照合する。答えは件数と長さだけで、クリップの一覧は `premiere_read_sequence` で読む |
| `premiere_read_sequence` | 映像・音声の全クリップとマーカーを読む |

### `premiere_build_sequence` の決まり

- カットの区間は素材の先頭を 0 とするフレーム番号で、`in_frame` を含み `out_frame` を含みません。前から順に、すき間なく並びます。
- 同じ名前のシーケンスがあれば作りません。既存のシーケンスと、元素材の In/Out 点は変えません。
- `request_id` は必須です。同じ ID をもう一度送ると、最初の結果を返します。二重には作りません。
- **この重複防止の記録は、直近 50 件までです。**パネルに保存し、51 件目を作ると一番古い記録が消えます。サーバーも、動いている間に送った ID を覚えていますが、終了すると忘れます。どちらの記録もない ID は新しい依頼として扱います（同じ名前のシーケンスが残っていれば、作らずにエラーにします）。
- 途中で切れたときや、シーケンスができたかどうかを確認できないときは、`uncertain: true` を返します。シーケンスを読み戻すか、同じ `request_id` を送り直して、結果を確かめてください。
- 途中で失敗すると、残ったシーケンスと終わったカットを `remains` で返します。作りかけのものは自動では消しません。
- 素材に音声の情報があるのに、音声クリップが 1 本も入らなければ不合格にします。音声の情報がなく、1 本も入らなかったときは、`unconfirmed` に「音声は未確認」と書きます。
- この版では、1 つのシーケンスに使う素材はすべて同じフレームレートに限ります。

このサーバーには、姉妹サーバーの `RESOLVE_MCP_ALLOW_WRITE` のような書き込みの許可設定はありません。書き込みは、新しいシーケンスを作ることだけです。

## AI アプリに登録する

`/path/to` は、このフォルダーのある場所に書き換えます。**同時に使えるのは 1 つのアプリだけです**（ポートを 1 つだけ使うため）。

**Claude Code**（使いたいフォルダーで実行します。そのフォルダーで開いたときだけ使えます）

```bash
claude mcp add --transport stdio uncheval-premiere -- /path/to/UnCheval-Premiere-MCP-Server/.venv/bin/python -m uncheval_premiere_mcp_server
```

**LM Studio**：`mcp.json` を開き（Program または Integrations / MCP の「Edit mcp.json」）、[configs/mac_mcp.json](configs/mac_mcp.json) の内容を `mcpServers` に加えます。ツールの呼び出しに対応したモデルを使ってください。

**Antigravity**：`~/.gemini/config/mcp_config.json` の `mcpServers` に、同じ内容を加えます。

Windows 用の例は `configs/lmstudio_mcp.json` と `configs/antigravity_mcp.json` にあります。

### 頼み方の例

```text
Premiere の状態を確認して、素材の一覧を見せてください。
```

```text
素材「interview.mov」の 100〜160 フレームと 300〜390 フレームを、新しいシーケンス「案1」に並べてください。
2 つ目は無効にして、「言い直し」というマーカーを付けてください。
```

### 環境変数

| 環境変数 | 内容 |
| :--- | :--- |
| `PREMIERE_MCP_PORT` | 待ち受けるポート。初期値は `47653` |
| `PREMIERE_MCP_TOKEN` | 共有トークン（空白のない半角 16 文字以上）。指定しなければ、初回に自動で作り `~/.uncheval-premiere-mcp/token` に保存します |
| `PREMIERE_MCP_LOG_LEVEL` | 記録の細かさ。記録は stderr に出ます |

パネルに入れるポートとトークンは、いつでも次で確かめられます。

```bash
uv run python -m uncheval_premiere_mcp_server --show-token
```

## 困ったとき

| 出たもの | すること |
| :--- | :--- |
| `not_connected` | Premiere でパネルを開き、「再接続」を押す。ポートとトークンも確かめる |
| `cannot_listen` | ほかの AI アプリか通信テストが、このサーバーを使っている。そちらを閉じる |
| パネルに「トークンが違います」 | `--show-token` で表示されたトークンを入れ直す |
| `sequence_exists` | 別のシーケンス名にする。既存のものは上書きしない |
| `uncertain: true` | 新しく作り直さず、シーケンスを読み戻すか、同じ `request_id` で送り直す |
| `not_applied` | Premiere が操作を受け付けなかった。`remains` に、残ったものが書いてある |
| `creation_unknown`、`previously_uncertain` | シーケンスができたかどうか分からない。Premiere で同じ名前のシーケンスを探し、要らなければ消してから、新しい `request_id` で頼む |
| `audio_missing` | 入るはずの音声が入らなかった。素材の音声と、`remains` のシーケンスを確かめる |
| `unconfirmed` に「音声は未確認」 | 素材に音声があるかどうかを読めず、音声クリップは 0 本だった。素材に音声があるかを、耳か Premiere の表示で確かめる |

## 自動テスト

全部で 123 件あります（Python 70 件、パネル 53 件）。Premiere は要りません。先に「準備」の `uv sync` を済ませてください。通しのテストとパネルのテストには Node.js 22 以降を使います。

Python の 70 件：

```bash
uv run python -m unittest discover -s tests
```

パネルの 53 件：

```bash
node --test "tests/plugin/*.test.js"
```

## 資料

- [実機確認の手順書](docs/実機確認手順書.md)
- [結果表](docs/実機確認結果.md)
- [使っている API と根拠、分かっている不具合の報告](docs/API確認.md)

## ライセンス

[MIT](LICENSE)
