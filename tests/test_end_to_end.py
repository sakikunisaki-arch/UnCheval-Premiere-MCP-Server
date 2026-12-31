"""The real panel code (in Node, with a stand-in for Premiere) connected to the real server.

This shows that both halves fit together. It says nothing about a real Premiere.
"""

import asyncio
import contextlib
import io
import logging
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

from mcp import Client

from tests.helpers import TOKEN, settings
from uncheval_premiere_mcp_server.bridge import Bridge
from uncheval_premiere_mcp_server.comm_check import check
from uncheval_premiere_mcp_server.server import create_server

NODE = shutil.which("node")
RUNNER = Path(__file__).parent / "plugin" / "run_panel.js"
CUTS = [
    {"media_id": "source-1", "in_frame": 100, "out_frame": 160},
    {
        "media_id": "source-1",
        "in_frame": 300,
        "out_frame": 390,
        "disabled": True,
        "marker_name": "無効カット",
        "marker_comment": "言い直しのため除外",
    },
    {"media_id": "source-1", "in_frame": 120, "out_frame": 150},
]
REQUEST = {"request_id": "fixed-1", "sequence_name": "固定テスト", "cuts": CUTS}


@unittest.skipUnless(NODE, "Node.js is not installed")
class EndToEndTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        logging.disable(logging.CRITICAL)
        self.settings = settings()

    async def asyncTearDown(self) -> None:
        await self.stop_panel()
        logging.disable(logging.NOTSET)

    async def start_panel(self, cut_at: int = 0, token: str = TOKEN) -> None:
        self.panel = await asyncio.create_subprocess_exec(
            NODE,
            str(RUNNER),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            env=os.environ | {"PANEL_PORT": str(self.settings.port), "PANEL_TOKEN": token, "PANEL_CUT_AT": str(cut_at)},
        )

    async def stop_panel(self) -> str:
        if self.panel.returncode is None:
            self.panel.terminate()
        output, _ = await self.panel.communicate()
        return output.decode()

    async def sequences_created(self) -> int:
        return (await self.stop_panel()).count("created")

    async def test_communication_check(self) -> None:
        await self.start_panel()
        text = io.StringIO()
        with contextlib.redirect_stdout(text):
            self.assertTrue(await check(self.settings, 20))
        self.assertIn("合格: 通信テストに合格しました。", text.getvalue())

    async def test_communication_check_with_a_wrong_token(self) -> None:
        await self.start_panel(token="wrong-token-0123456789")
        text = io.StringIO()
        with contextlib.redirect_stdout(text):
            self.assertFalse(await check(self.settings, 3))
        self.assertIn("bad_token", text.getvalue())

    async def test_build_and_read_back(self) -> None:
        bridge = Bridge(self.settings)
        async with Client(create_server(bridge)) as client:
            await self.start_panel()
            await asyncio.wait_for(bridge.connected.wait(), 20)
            media = (await client.call_tool("premiere_list_media", {})).structured_content
            self.assertEqual(media["media"][0]["media_id"], "source-1")
            built = (
                await client.call_tool("premiere_build_sequence", REQUEST | {"project_id": media["project_id"]})
            ).structured_content
            self.assertTrue(built["ok"], built)
            read = (
                await client.call_tool("premiere_read_sequence", {"sequence_name": "固定テスト"})
            ).structured_content
            for track in ("V1", "A1"):
                self.assertEqual(
                    [
                        (c["start_frame"], c["end_frame"], c["source_in_frame"], c["source_out_frame"], c["disabled"])
                        for c in read["clips"]
                        if c["track"] == track
                    ],
                    [(0, 60, 100, 160, False), (60, 150, 300, 390, True), (150, 180, 120, 150, False)],
                )
            self.assertEqual(read["total_frames"], 180)
            self.assertEqual(
                [(m["frame"], m["name"], m["comment"]) for m in read["markers"]],
                [(60, "無効カット", "言い直しのため除外")],
            )
            taken = (
                await client.call_tool("premiere_build_sequence", REQUEST | {"request_id": "fixed-2"})
            ).structured_content
            self.assertEqual((taken["ok"], taken["code"], taken["changed"]), (False, "sequence_exists", False))
        self.assertEqual(await self.sequences_created(), 1)

    async def test_the_script_for_the_real_check(self) -> None:
        """Only that the script itself works. A copy is run, because it writes its files into its own project."""
        await self.start_panel()
        with tempfile.TemporaryDirectory() as folder:
            script = Path(folder) / "tests" / "verify_premiere.py"
            script.parent.mkdir()
            shutil.copy(Path(__file__).parent / "verify_premiere.py", script)
            environment = {"PREMIERE_MCP_PORT": str(self.settings.port), "PREMIERE_MCP_TOKEN": TOKEN}
            for step, checks in (("build", 11), ("reopen", 10)):
                process = await asyncio.create_subprocess_exec(
                    sys.executable,
                    str(script),
                    step,
                    stdin=asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.DEVNULL,
                    env=os.environ | environment | {"PYTHONIOENCODING": "utf-8"},
                )
                output = (await asyncio.wait_for(process.communicate(), 60))[0].decode()
                self.assertEqual(process.returncode, 0, output)
                self.assertEqual((output.count("[合格]"), output.count("[不合格]")), (checks, 0), output)

    async def test_connection_lost_in_the_middle_of_a_build(self) -> None:
        bridge = Bridge(self.settings)
        async with Client(create_server(bridge)) as client:
            await self.start_panel(cut_at=5)
            await asyncio.wait_for(bridge.connected.wait(), 20)
            lost = (await client.call_tool("premiere_build_sequence", REQUEST)).structured_content
            self.assertEqual((lost["ok"], lost["uncertain"]), (False, True))
            await asyncio.wait_for(bridge.connected.wait(), 20)  # The panel comes back by itself.
            read = (
                await client.call_tool("premiere_read_sequence", {"sequence_name": "固定テスト"})
            ).structured_content
            self.assertTrue(read["ok"])
            for _ in range(50):
                again = (await client.call_tool("premiere_build_sequence", REQUEST)).structured_content
                if again.get("code") != "still_running":
                    break
                await asyncio.sleep(0.05)
            self.assertTrue(again["ok"] and again["replayed"], again)
        self.assertEqual(await self.sequences_created(), 1)


if __name__ == "__main__":
    unittest.main()
