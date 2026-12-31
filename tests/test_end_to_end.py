"""The real panel code (in Node, with a stand-in for Premiere) connected to the real server.

This shows that both halves fit together. It says nothing about a real Premiere.
"""

import asyncio
import contextlib
import io
import logging
import os
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

from mcp import Client

from tests.helpers import TOKEN, settings
from uncheval_premiere_mcp_server import __version__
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

    async def start_panel(
        self, cut_at: int = 0, token: str = TOKEN, scene: str = "", switch_at: int = 0, version: str = ""
    ) -> None:
        self.panel = await asyncio.create_subprocess_exec(
            NODE,
            str(RUNNER),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            env=os.environ
            | {"PANEL_PORT": str(self.settings.port), "PANEL_TOKEN": token}
            | {"PANEL_CUT_AT": str(cut_at), "PANEL_SCENE": scene, "PANEL_SWITCH_AT": str(switch_at)}
            | {"PANEL_VERSION": version},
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

    async def test_two_sources_with_different_audio(self) -> None:
        cuts = [
            {"media_id": f"source-{source}", "in_frame": start, "out_frame": end}
            for source, start, end in ((1, 100, 160), (2, 300, 390), (1, 120, 150), (2, 10, 30))
        ]
        bridge = Bridge(self.settings)
        async with Client(create_server(bridge)) as client:
            await self.start_panel(scene="two-sources")
            await asyncio.wait_for(bridge.connected.wait(), 20)
            built = (await client.call_tool("premiere_build_sequence", REQUEST | {"cuts": cuts})).structured_content
            self.assertTrue(built["ok"], built)
            self.assertEqual((built["sequence"]["video_clips"], built["sequence"]["audio_clips"]), (4, 6))
            read = (await client.call_tool("premiere_read_sequence", {})).structured_content
        for track, starts in (("V1", [0, 60, 150, 180]), ("A1", [0, 60, 150, 180]), ("A2", [0, 150])):
            self.assertEqual([c["start_frame"] for c in read["clips"] if c["track"] == track], starts, track)

    async def test_damage_to_a_finished_cut_is_found_at_the_end(self) -> None:
        """The panel does not look at finished cuts again, so this has to come out in the last comparison."""
        bridge = Bridge(self.settings)
        async with Client(create_server(bridge)) as client:
            await self.start_panel(scene="damaged")
            await asyncio.wait_for(bridge.connected.wait(), 20)
            answer = (await client.call_tool("premiere_build_sequence", REQUEST)).structured_content
        self.assertEqual((answer["ok"], answer.get("verified"), answer["changed"]), (False, False, True), answer)
        self.assertTrue(any(line.startswith("cut 1 ") for line in answer["differences"]), answer["differences"])

    async def test_a_creation_nobody_can_confirm_is_not_repeated(self) -> None:
        bridge = Bridge(self.settings)
        async with Client(create_server(bridge)) as client:
            await self.start_panel(scene="creation-unknown")
            await asyncio.wait_for(bridge.connected.wait(), 20)
            answers = [
                (await client.call_tool("premiere_build_sequence", REQUEST)).structured_content for _ in range(2)
            ]
        async with Client(create_server(Bridge(self.settings))) as client:  # A server that knows nothing about it.
            answers.append((await client.call_tool("premiere_build_sequence", REQUEST)).structured_content)
        for answer in answers:
            self.assertEqual((answer["ok"], answer.get("uncertain"), "changed" in answer), (False, True, False), answer)
        self.assertEqual(await self.sequences_created(), 1)

    async def run_script(self, folder: str, *arguments: str, typed: str = "") -> tuple[int | None, str]:
        """The script for the real host. A copy is run, because it writes its files into its own project."""
        script = Path(folder) / "tests" / "verify_premiere.py"
        script.parent.mkdir(exist_ok=True)
        shutil.copy(Path(__file__).parent / "verify_premiere.py", script)
        environment = {"PREMIERE_MCP_PORT": str(self.settings.port), "PREMIERE_MCP_TOKEN": TOKEN}
        environment["VERIFY_WATCH_SECONDS"] = "0.2"
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            str(script),
            *arguments,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            env=os.environ | environment | {"PYTHONIOENCODING": "utf-8"},
        )
        output, _ = await asyncio.wait_for(process.communicate(typed.encode()), 60)
        return process.returncode, output.decode()

    async def test_the_script_for_the_real_check(self) -> None:
        """Only that the script itself works."""
        await self.start_panel(scene="existing")
        with tempfile.TemporaryDirectory() as folder:
            for step, checks in (("build", 13), ("reopen", 10)):
                code, output = await self.run_script(folder, step)
                self.assertEqual((code, output.count("[合格]"), output.count("[不合格]")), (0, checks, 0), output)
                self.assertIn("すべて合格", output)
                self.assertIn(f"パネルの版: {__version__} / サーバーの版: {__version__}", output)

    async def test_the_script_does_not_say_that_all_is_well_when_something_is_open(self) -> None:
        for arguments, scene, typed, mark in (
            (("two",), "silent-source", "1\n2\n", "[未確認]"),
            (("cutoff",), "slow-silent", "", "[未確認]"),
            (("build",), "", "", "[未検証]"),  # No sequence was open, so it cannot be seen whether one changes.
        ):
            with self.subTest(arguments[0]), tempfile.TemporaryDirectory() as folder:
                await self.start_panel(scene=scene)
                code, output = await self.run_script(folder, *arguments, typed=typed)
                await self.stop_panel()
                self.assertEqual((code, output.count(mark), output.count("[不合格]")), (1, 1, 0), output)
                self.assertNotIn("すべて合格", output)

    async def test_the_script_calls_a_check_that_never_began_untested(self) -> None:
        for step in ("cutoff", "switch"):
            with self.subTest(step), tempfile.TemporaryDirectory() as folder:
                await self.start_panel(scene="refused")
                code, output = await self.run_script(folder, step)
                self.assertEqual(await self.sequences_created(), 0)
                self.assertEqual((code, output.count("[未検証]"), output.count("[不合格]")), (1, 1, 0), output)
                self.assertIn("list failed", output)
                self.assertNotIn("すべて合格", output)

    async def test_the_script_stops_when_the_panel_has_another_version(self) -> None:
        await self.start_panel(version="0.0.9")
        with tempfile.TemporaryDirectory() as folder:
            code, output = await self.run_script(folder, "build")
        self.assertEqual(await self.sequences_created(), 0, output)
        self.assertEqual((code, output.count("合格]")), (1, 0), output)
        self.assertIn(f"パネルの版: 0.0.9 / サーバーの版: {__version__}", output)
        self.assertIn("中止", output)

    async def test_the_script_notices_when_premiere_goes_away_after_the_build(self) -> None:
        await self.start_panel(scene="dies")
        with tempfile.TemporaryDirectory() as folder:
            code, output = await self.run_script(folder, "many", "5")
        self.assertEqual((code, output.count("[合格]"), output.count("[不合格]")), (1, 2, 1), output)
        self.assertIn("[不合格] 終わった後も Premiere が動いている", output)
        self.assertNotIn("すべて合格", output)

    async def test_the_script_notices_when_a_build_that_was_cut_off_is_forgotten(self) -> None:
        await self.start_panel(scene="forgets")
        with tempfile.TemporaryDirectory() as folder:
            code, output = await self.run_script(folder, "cutoff")
        self.assertEqual(await self.sequences_created(), 1, output)
        self.assertEqual(code, 1, output)
        self.assertIn("[不合格] 同じ request_id の再送で、最初の結果が返る", output)
        self.assertIn("[不合格] サーバーを起動し直した後の再送でも、最初の結果が返る", output)
        self.assertNotIn("すべて合格", output)

    async def test_the_script_for_the_other_real_checks(self) -> None:
        for arguments, panel, typed, checks in (
            (("two",), {"scene": "two-sources"}, "2\n1\n", 5),
            (("many", "50"), {}, "", 3),
            (("many", "50", "--whole"), {}, "", 3),
            (("many", "50", "--whole"), {"scene": "marked"}, "", 3),
            (("cutoff",), {"scene": "slow"}, "", 5),
            (("switch",), {"switch_at": 30}, "", 4),
        ):
            with self.subTest(arguments, panel=panel), tempfile.TemporaryDirectory() as folder:
                await self.start_panel(**panel)
                code, output = await self.run_script(folder, *arguments, typed=typed)
                self.assertEqual(await self.sequences_created(), 1, output)
                self.assertEqual((code, output.count("[合格]"), output.count("[不合格]")), (0, checks, 0), output)
                if arguments[0] == "many":
                    batches = re.search(r"見積もり: \d+ 個（上限 10000 個） / 分割数: (\d+)", output)
                    self.assertIsNotNone(batches, output)
                    # The whole of the long source does not fit into one batch.
                    self.assertEqual(int(batches[1]) > 1, "--whole" in arguments and not panel, output)

    async def test_the_script_shows_the_estimate_of_a_build_that_was_refused(self) -> None:
        await self.start_panel()
        with tempfile.TemporaryDirectory() as folder:
            code, output = await self.run_script(folder, "many", "500", "--whole")
        self.assertEqual(await self.sequences_created(), 0, output)
        self.assertEqual((code, output.count("[未検証]"), output.count("合格]")), (1, 1, 0), output)
        self.assertRegex(output, r"見積もり: \d{5,} 個（上限 10000 個） / 分割数: \d+")

    async def test_too_many_clips_are_refused_before_anything_is_made(self) -> None:
        cuts = [{"media_id": "source-1", "in_frame": n * 399, "out_frame": n * 399 + 15} for n in range(500)]
        bridge = Bridge(self.settings)
        async with Client(create_server(bridge)) as client:
            await self.start_panel()
            await asyncio.wait_for(bridge.connected.wait(), 20)

            async def build(some: list[dict]) -> dict:
                request = REQUEST | {"cuts": some}
                return (await client.call_tool("premiere_build_sequence", request)).structured_content

            refused = await build(cuts)
            self.assertEqual(
                (refused["ok"], refused["changed"], refused["code"]), (False, False, "too_many_clips"), refused
            )
            self.assertNotIn("uncertain", refused)
            built = await build(cuts[: refused["details"]["cuts_that_fit"]])  # The request_id is free again.
            self.assertTrue(built["ok"], built)
            self.assertEqual((built["work"]["limit"], built["work"]["batches"] > 1), (10000, True), built)
            self.assertLessEqual(built["work"]["estimated_clips"], 10000)
        self.assertEqual(await self.sequences_created(), 1)  # Only the second one; counting stops the panel.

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
