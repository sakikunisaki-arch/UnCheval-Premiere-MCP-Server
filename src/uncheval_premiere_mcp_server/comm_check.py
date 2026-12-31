"""Stand-alone check of the connection, without an MCP client: `python -m uncheval_premiere_mcp_server --check`.

This is the only mode that writes ordinary text to stdout, because no MCP client is attached to it.
"""

from __future__ import annotations

import asyncio
from typing import Any

from uncheval_premiere_mcp_server.bridge import Bridge, BridgeError, ListenError
from uncheval_premiere_mcp_server.settings import HOST, Settings

JAPANESE = "日本語の往復テスト：漢字・ひらがな・🎬"
LARGE = "あ" * 300_000  # About 0.9 MB: as large as a list of many clips.


def _say(text: str) -> None:
    print(text, flush=True)


async def check(settings: Settings, wait_seconds: float = 300.0) -> bool:
    seen = {"opened": 0, "denied": []}

    def watch(event: str, data: dict[str, Any]) -> None:
        if event == "opened":
            seen["opened"] += 1
            _say("  → パネルからの接続が届きました（ws:// は通っています）。トークンを確認します。")
        elif event == "denied":
            seen["denied"].append(data["code"])
            _say(f"  → 接続を断りました。理由: {data['code']}")
        elif event == "disconnected":
            _say(f"  → 切断されました（コード {data['code']} {data['reason']}）")

    bridge = Bridge(settings, reply_timeout=30.0, watcher=watch)
    try:
        await bridge.listen()
    except ListenError as exc:
        _say(f"不合格: 待ち受けを始められません。\n{exc}")
        return False
    try:
        _say("通信テストを始めます。MCP クライアントは不要です。")
        _say(f"  待ち受け先 : ws://{HOST}:{settings.port}")
        _say(f"  ポート     : {settings.port}")
        _say(f"  トークン   : {settings.token}")
        _say("Premiere のパネルにポートとトークンを入れて「保存して接続」を押してください。")
        _say(f"（{wait_seconds:g} 秒待ちます。やめるときは Ctrl+C）")
        try:
            await asyncio.wait_for(bridge.connected.wait(), wait_seconds)
        except TimeoutError:
            _say("不合格: パネルとつながりませんでした。")
            if seen["opened"] == 0:
                _say("  接続は 1 度も届いていません。パネルに出ているエラー内容を、そのまま記録してください。")
                _say("  ポート番号が同じなのに届かないときは、OS か Premiere が ws:// を止めている可能性があります。")
            else:
                _say(f"  接続は届きましたが、認証できませんでした: {', '.join(seen['denied']) or '途中で切断'}")
            return False
        client = bridge.client or {}
        _say(
            f"  Premiere {client.get('premiere_version', '不明')} / UXP {client.get('uxp_version', '不明')} / "
            f"{client.get('os', '不明')}"
        )
        for label, text in (("日本語", JAPANESE), ("大きなデータ", LARGE)):
            answer = await bridge.request("echo", {"text": text})
            if answer.get("text") != text:
                _say(f"不合格: {label}が同じ内容で戻りませんでした。")
                return False
            _say(f"  {label}の往復 : 一致")
        _say("合格: 通信テストに合格しました。")
        return True
    except BridgeError as exc:
        _say(f"不合格: {exc}")
        return False
    finally:
        await bridge.close()
