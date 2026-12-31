"""The tools as an MCP client sees them, against a panel scripted in Python."""

import asyncio
import functools
import json
import logging
import os
import re
import subprocess
import sys
import tomllib
import unittest
from pathlib import Path
from unittest import mock

from mcp import Client, ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from tests.helpers import TOKEN, free_port, panel, settings
from tests.test_media_info import XMP
from uncheval_premiere_mcp_server import __version__
from uncheval_premiere_mcp_server.bridge import Bridge
from uncheval_premiere_mcp_server.plan import Cut, fingerprint
from uncheval_premiere_mcp_server.server import Tools, create_server

FRAME = 8475667200
CUTS = [
    {"media_id": "m1", "in_frame": 100, "out_frame": 160},
    {
        "media_id": "m1",
        "in_frame": 300,
        "out_frame": 390,
        "disabled": True,
        "marker_name": "無効",
        "marker_comment": "理由",
    },
    {"media_id": "m1", "in_frame": 120, "out_frame": 150},
]
REQUEST = {"request_id": "r-1", "sequence_name": "固定テスト", "cuts": CUTS}


def media_answer(**more):
    entry = {
        "id": "m1",
        "name": "a.mov",
        "bin": "/",
        "path": "/a.mov",
        "offline": False,
        "reported_fps": 29.97,
        "start_ticks": "0",
        "duration_ticks": str(1000 * FRAME),
        "xmp": None,
        "source_marks": None,
    }
    return {"project": {"id": "p1", "name": "テスト"}, "total": 1, "media": [entry | more]}


def sequence_answer(change=None):
    clips = []
    for kind in ("video", "audio"):
        for start, end, source, disabled in ((0, 60, 100, False), (60, 150, 300, True), (150, 180, 120, False)):
            clips.append(
                {
                    "kind": kind,
                    "track": 0,
                    "name": "a.mov",
                    "media_id": "m1",
                    "disabled": disabled,
                    "start": str(start * FRAME),
                    "end": str(end * FRAME),
                    "in": str(source * FRAME),
                    "out": str((source + end - start) * FRAME),
                }
            )
    sequence = {
        "id": "s1",
        "name": "固定テスト",
        "ticks_per_frame": str(FRAME),
        "timecode_mode": "DF",
        "zero_point": "0",
        "end": str(180 * FRAME),
        "video_tracks": 3,
        "audio_tracks": 3,
        "clips": clips,
        "markers": [{"name": "無効", "comment": "理由", "type": "Comment", "start": str(60 * FRAME), "duration": "0"}],
    }
    if change:
        change(sequence)
    return {
        "project": {"id": "p1", "name": "テスト"},
        "sequence": sequence,
        "media": [{"id": "m1", "name": "a.mov", "reported_fps": 29.97, "source_marks": None}],
    }


def with_client(test):
    """Open the client inside the test: it has to be closed by the task that opened it."""

    @functools.wraps(test)
    async def run(self):
        async with Client(create_server(Bridge(self.settings, reply_timeout=1.0, connect_grace=0))) as self.client:
            await test(self)

    return run


class ToolTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        logging.disable(logging.CRITICAL)
        self.settings = settings()
        self.calls: list[str] = []
        self.answers = {
            "find_build": {"record": None},
            "list_media": media_answer(),
            "read_sequence": sequence_answer(),
            "build": {"sequence_id": "s1"},
            "status": {"project": {"id": "p1", "name": "テスト"}, "sequence": None},
        }

    async def asyncTearDown(self) -> None:
        logging.disable(logging.NOTSET)

    async def call(self, name, arguments=None):
        return (await self.client.call_tool(name, arguments or {})).structured_content

    def panel(self):
        return panel(self.settings.port, self.answers, self.calls)

    @with_client
    async def test_status_with_and_without_panel(self) -> None:
        self.assertEqual((await self.call("premiere_get_status"))["connected"], False)
        async with self.panel():
            status = await self.call("premiere_get_status")
        self.assertEqual(
            (status["connected"], status["project_name"], status["active_sequence_name"]), (True, "テスト", None)
        )
        self.assertEqual(status["premiere_version"], "test")

    @with_client
    async def test_the_fixed_test_is_built_and_checked(self) -> None:
        async with self.panel():
            answer = await self.call("premiere_build_sequence", REQUEST)
            read = await self.call("premiere_read_sequence")
        self.assertTrue(answer["ok"] and answer["verified"], answer)
        counts = {k: answer["sequence"][k] for k in ("video_clips", "audio_clips", "disabled_clips", "markers")}
        self.assertEqual(counts, {"video_clips": 3, "audio_clips": 3, "disabled_clips": 2, "markers": 1})
        self.assertNotIn("clips", answer["sequence"])
        self.assertFalse([clip for clip in read["clips"] if "ticks" in clip])
        clips = [c for c in read["clips"] if c["track"] == "V1"]
        self.assertEqual([c["start_frame"] for c in clips], [0, 60, 150])
        self.assertEqual(
            [(c["source_in_frame"], c["source_out_frame"]) for c in clips], [(100, 160), (300, 390), (120, 150)]
        )
        self.assertEqual(answer["sequence"]["total_frames"], 180)

    @with_client
    async def test_a_clip_beside_a_frame_is_shown_with_its_ticks(self) -> None:
        self.answers["read_sequence"] = sequence_answer(lambda s: s["clips"][0].update(start="1"))
        async with self.panel():
            clip = (await self.call("premiere_read_sequence"))["clips"][0]
        self.assertEqual((clip["start_frame"], clip["ticks"]["start"]), (None, "1"))

    @with_client
    async def test_the_schemas_can_be_read_without_following_references(self) -> None:
        for tool in (await self.client.list_tools()).tools:
            self.assertNotIn("$ref", json.dumps(tool.input_schema), tool.name)
            self.assertNotIn("$defs", tool.input_schema)

    @with_client
    async def test_differences_found_by_reading_back_are_a_failure(self) -> None:
        def clip(index, **fields):
            return lambda sequence: sequence["clips"][index].update(fields)

        changes = {
            "audio not disabled": clip(4, disabled=False),
            "one tick off": clip(2, start=str(150 * FRAME + 1)),
            "source section": clip(0, **{"in": "0"}),
            "other source": clip(1, media_id="m2"),
            "clip missing": lambda s: s["clips"].pop(1),
            "audio missing": lambda s: s["clips"].pop(4),
            "left-over clip": lambda s: s["clips"].append(
                s["clips"][3] | {"start": str(180 * FRAME), "end": str(190 * FRAME)}
            ),
            "marker comment": lambda s: s["markers"][0].update(comment="違う"),
            "length": lambda s: s.update(end=str(181 * FRAME)),
            "order in Premiere's own list": lambda s: s["clips"].insert(0, s["clips"].pop(1)),
        }
        async with self.panel():
            for index, (label, change) in enumerate(changes.items()):
                with self.subTest(label):
                    self.answers["read_sequence"] = sequence_answer(change)
                    answer = await self.call("premiere_build_sequence", REQUEST | {"request_id": f"d-{index}"})
                    self.assertFalse(answer["ok"])
                    self.assertTrue(answer["changed"] and answer["differences"], answer)
                    if label.startswith("order"):  # Every clip is in its place, so nothing else is said to be wrong.
                        wanted = ["V1: Premiere does not keep the clips in the order of time"]
                        self.assertEqual(answer["differences"], wanted)

    @with_client
    async def test_invalid_input_never_reaches_premiere(self) -> None:
        async with self.panel():
            answer = await self.call("premiere_build_sequence", REQUEST | {"cuts": [CUTS[0] | {"out_frame": 100}]})
            self.assertEqual((answer["ok"], answer["changed"]), (False, False))
            for broken in ({"request_id": None}, {"cuts": [CUTS[0] | {"in_frame": 1.5}]}):
                self.assertTrue((await self.client.call_tool("premiere_build_sequence", REQUEST | broken)).is_error)
            missing = {key: value for key, value in REQUEST.items() if key != "request_id"}
            self.assertTrue((await self.client.call_tool("premiere_build_sequence", missing)).is_error)
        self.assertEqual(self.calls, [])

    @with_client
    async def test_the_same_request_is_not_built_twice(self) -> None:
        async with self.panel():
            first = await self.call("premiere_build_sequence", REQUEST)
            again = await self.call("premiere_build_sequence", REQUEST)
            other = await self.call("premiere_build_sequence", REQUEST | {"sequence_name": "別名"})
        self.assertEqual(again, first | {"replayed": True})
        self.assertEqual(other["code"], "request_id_conflict")
        self.assertEqual(self.calls.count("build"), 1)

    @with_client
    async def test_two_simultaneous_requests_with_one_id_build_once(self) -> None:
        async with self.panel():
            answers = await asyncio.gather(*(self.call("premiere_build_sequence", REQUEST) for _ in range(3)))
        self.assertTrue(all(answer["ok"] for answer in answers))
        self.assertEqual(self.calls.count("build"), 1)

    @with_client
    async def test_disconnect_while_building(self) -> None:
        sent = {}

        async def vanish(client, params):
            sent.update(params)
            await client.close()

        self.answers["build"] = vanish
        async with self.panel():
            answer = await self.call("premiere_build_sequence", REQUEST)
        self.assertEqual((answer["ok"], answer["uncertain"], answer["code"]), (False, True, "connection_lost"))
        self.assertNotIn("changed", answer)
        # Still gone: the earlier attempt may have changed something, so this must not claim that nothing happened.
        self.assertTrue((await self.call("premiere_build_sequence", REQUEST))["uncertain"])

        record = {
            "request_id": "r-1",
            "fingerprint": sent["fingerprint"],
            "sequence_name": "固定テスト",
            "sequence_id": "s1",
        }
        for state, code in (
            ("running", "still_running"),
            ("interrupted", "previously_interrupted"),
            ("failed", "previously_failed"),
        ):
            self.answers["find_build"] = {"record": record | {"state": state}}
            async with self.panel():
                self.assertEqual((await self.call("premiere_build_sequence", REQUEST))["code"], code)
        self.answers["find_build"] = {"record": record | {"state": "done"}}
        async with self.panel():
            answer = await self.call("premiere_build_sequence", REQUEST)
        self.assertTrue(answer["ok"] and answer["replayed"] and answer["verified"])
        self.assertEqual(self.calls.count("build"), 1)

    @with_client
    async def test_an_id_is_free_again_when_nothing_was_changed(self) -> None:
        self.answers["build"] = {"error": {"code": "sequence_exists", "message": "ある", "details": {"changed": False}}}
        async with self.panel():
            answer = await self.call("premiere_build_sequence", REQUEST)
            self.assertEqual((answer["ok"], answer["changed"], answer["code"]), (False, False, "sequence_exists"))
            self.answers["build"] = {"sequence_id": "s1"}
            self.assertTrue((await self.call("premiere_build_sequence", REQUEST))["ok"])

    @with_client
    async def test_a_partial_failure_says_what_is_left(self) -> None:
        contents = sequence_answer()["sequence"]
        remains = {
            "sequence": {"id": "s1", "name": "固定テスト"},
            "completed_cuts": [0],
            "step": "カット 2: イン点",
            "contents": contents,
        }
        self.answers["build"] = {
            "error": {"code": "not_applied", "message": "違う", "details": {"changed": True, "remains": remains}}
        }
        async with self.panel():
            answer = await self.call("premiere_build_sequence", REQUEST)
            self.assertEqual(answer["remains"]["sequence"]["name"], "固定テスト")
            self.assertEqual(answer["remains"]["completed_cuts"], [0])
            self.assertEqual(len(answer["remains"]["contents"]["clips"]), 6)
            self.assertTrue((await self.call("premiere_build_sequence", REQUEST))["replayed"])
        self.assertEqual(self.calls.count("build"), 1)

    @with_client
    async def test_an_uncertain_creation_is_not_built_again(self) -> None:
        error = {"code": "creation_unknown", "message": "不明", "details": {"uncertain": True}}
        self.answers["build"] = {"error": error}
        self.answers["read_sequence"] = {"error": {"code": "sequence_not_found", "message": "ない", "details": {}}}
        async with self.panel():
            first = await self.call("premiere_build_sequence", REQUEST)
            # Even when the panel has lost its record, this server still knows that something may be there.
            again = await self.call("premiere_build_sequence", REQUEST)
        self.assertEqual(self.calls.count("build"), 1)
        self.assertEqual((first["ok"], first["uncertain"], first["code"]), (False, True, "creation_unknown"))
        self.assertIn("hint", first)
        self.assertEqual((again["ok"], again["uncertain"], again["replayed"]), (False, True, True))
        for answer in (first, again):
            self.assertNotIn("changed", answer)

    def assert_not_built_again(self, answer) -> None:
        self.assertEqual(self.calls.count("build"), 1)
        self.assertEqual(
            (answer["ok"], answer.get("uncertain"), answer.get("code")), (False, True, "previously_uncertain"), answer
        )
        self.assertNotIn("changed", answer)

    @with_client
    async def test_a_lost_connection_and_a_lost_record_do_not_build_again(self) -> None:
        async def vanish(socket, _params):
            await socket.close()

        self.answers["build"] = vanish
        async with self.panel():
            self.assertEqual((await self.call("premiere_build_sequence", REQUEST))["code"], "connection_lost")
        self.answers["build"] = {"sequence_id": "s1"}
        async with self.panel():  # The panel is back, but knows nothing about the request.
            self.assert_not_built_again(await self.call("premiere_build_sequence", REQUEST))

    @with_client
    async def test_a_timeout_and_a_lost_record_do_not_build_again(self) -> None:
        async def silence(_socket, _params):
            return None

        self.answers["build"] = silence
        async with self.panel():
            with mock.patch("uncheval_premiere_mcp_server.server.BUILD_REPLY_TIMEOUT", 0.1):
                self.assertEqual((await self.call("premiere_build_sequence", REQUEST))["code"], "reply_timeout")
            self.answers["build"] = {"sequence_id": "s1"}
            self.assert_not_built_again(await self.call("premiere_build_sequence", REQUEST))

    async def start_build(self, tools: Tools) -> asyncio.Task:
        return asyncio.create_task(tools.premiere_build_sequence("r-1", "固定テスト", [Cut(**cut) for cut in CUTS]))

    async def test_a_cancelled_call_and_a_lost_record_do_not_build_again(self) -> None:
        begun = asyncio.Event()

        async def begin(_socket, _params):
            begun.set()

        self.answers["build"] = begin
        bridge = Bridge(self.settings, reply_timeout=1.0, connect_grace=0)
        tools = Tools(bridge)
        try:
            await bridge.listen()
            async with self.panel():
                task = await self.start_build(tools)
                await asyncio.wait_for(begun.wait(), 5)
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
                self.answers["build"] = {"sequence_id": "s1"}
                self.assert_not_built_again(await (await self.start_build(tools)))
        finally:
            await bridge.close()

    async def test_an_id_stays_free_when_the_build_was_never_sent(self) -> None:
        """Another request is in front of the build. The call is cancelled, or the panel leaves, before its turn."""
        for reason in ("cancelled", "panel gone"):
            with self.subTest(reason):
                self.calls.clear()
                bridge = Bridge(self.settings, reply_timeout=5.0, connect_grace=0)
                tools = Tools(bridge)
                in_front, go_on = asyncio.Event(), asyncio.Event()
                others = []

                async def media(_socket, _params, bridge=bridge, others=others):
                    others.append(asyncio.create_task(bridge.request("status")))
                    await asyncio.sleep(0)  # It waits for its turn now, and so the build has to wait for it.
                    return media_answer()

                async def status(socket, _params, in_front=in_front, go_on=go_on, reason=reason):
                    in_front.set()
                    await go_on.wait()
                    if reason == "panel gone":
                        await socket.close()
                        return None
                    return {"project": None, "sequence": None}

                self.answers |= {"list_media": media, "status": status}
                try:
                    await bridge.listen()
                    async with self.panel():
                        task = await self.start_build(tools)
                        await asyncio.wait_for(in_front.wait(), 5)
                        await asyncio.sleep(0.05)
                        if reason == "cancelled":
                            task.cancel()
                            with self.assertRaises(asyncio.CancelledError):
                                await task
                            go_on.set()
                        else:
                            go_on.set()
                            answer = await task
                            self.assertEqual((answer["ok"], answer["changed"]), (False, False), answer)
                        await asyncio.gather(*others, return_exceptions=True)
                    self.assertEqual(self.calls.count("build"), 0)
                    self.answers |= {"list_media": media_answer(), "status": {"project": None, "sequence": None}}
                    async with self.panel():
                        self.assertTrue((await (await self.start_build(tools)))["ok"])
                    self.assertEqual(self.calls.count("build"), 1)
                finally:
                    await bridge.close()

    @with_client
    async def test_a_build_that_could_not_be_read_back_is_not_built_again(self) -> None:
        self.answers["read_sequence"] = {"error": {"code": "unexpected", "message": "読めない", "details": {}}}
        async with self.panel():
            self.assertTrue((await self.call("premiere_build_sequence", REQUEST))["uncertain"])
            self.answers["read_sequence"] = sequence_answer()
            again = await self.call("premiere_build_sequence", REQUEST)  # The panel has no record any more.
        self.assertEqual(self.calls.count("build"), 1)
        self.assertTrue(again["ok"] and again["replayed"] and again["verified"], again)

    @with_client
    async def test_a_record_without_a_sequence_is_uncertain_and_looked_up_by_name(self) -> None:
        asked = []

        async def read(_socket, params):
            asked.append(params)
            return sequence_answer()

        cuts = [Cut(**cut) for cut in CUTS]
        record = {"fingerprint": fingerprint("固定テスト", cuts, None), "sequence_name": "固定テスト"}
        self.answers["read_sequence"] = read
        async with self.panel():
            for index, state in enumerate(("uncertain", "interrupted", "failed")):
                with self.subTest(state):
                    self.answers["find_build"] = {"record": record | {"state": state}}
                    answer = await self.call("premiere_build_sequence", REQUEST | {"request_id": f"u-{index}"})
                    self.assertEqual((answer["ok"], answer["uncertain"]), (False, True))
                    self.assertEqual(answer["code"], f"previously_{state}")
                    self.assertNotIn("changed", answer)
                    self.assertEqual(answer["remains"]["contents"]["total_frames"], 180)
                    self.assertTrue(answer["remains"]["found_by_name"])
        self.assertEqual(asked, [{"name": "固定テスト", "id": None}] * 3)
        self.assertNotIn("build", self.calls)

    @with_client
    async def test_missing_audio_is_a_failure_when_the_source_has_audio(self) -> None:
        def silent(sequence):
            sequence["clips"] = [clip for clip in sequence["clips"] if clip["kind"] == "video"]

        self.answers["read_sequence"] = sequence_answer(silent)
        self.answers["list_media"] = media_answer(xmp=XMP)
        async with self.panel():
            answer = await self.call("premiere_build_sequence", REQUEST)
        self.assertEqual((answer["ok"], answer["verified"]), (False, False))
        self.assertEqual(len([line for line in answer["differences"] if "has audio" in line]), 3, answer)

    @with_client
    async def test_no_audio_and_no_knowledge_about_it_is_said_to_be_unconfirmed(self) -> None:
        def silent(sequence):
            sequence["clips"] = [clip for clip in sequence["clips"] if clip["kind"] == "video"]

        without = re.sub(r'xmpDM:audio\w+="[^"]*"', "", XMP)
        async with self.panel():
            for index, xmp in enumerate((None, without)):
                self.answers["read_sequence"] = sequence_answer(silent)
                self.answers["list_media"] = media_answer(xmp=xmp)
                request = REQUEST | {"request_id": f"a-{index}"}
                answer = await self.call("premiere_build_sequence", request)
                self.assertTrue(answer["ok"], answer)
                self.assertIn("音声は未確認", answer["unconfirmed"][0])
                self.assertIn("a.mov", answer["unconfirmed"][0])
                again = await self.call("premiere_build_sequence", request)
                self.assertEqual(again["unconfirmed"], answer["unconfirmed"])
            self.answers["read_sequence"] = sequence_answer()
            self.assertNotIn("unconfirmed", await self.call("premiere_build_sequence", REQUEST))


class VersionTests(unittest.TestCase):
    def test_all_parts_have_the_same_version(self) -> None:
        root = Path(__file__).parents[1]
        lock = tomllib.loads((root / "uv.lock").read_text(encoding="utf-8"))
        found = {
            "manifest.json": json.loads((root / "plugin/manifest.json").read_text(encoding="utf-8"))["version"],
            "pyproject.toml": tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"][
                "version"
            ],
            "uv.lock": next(p["version"] for p in lock["package"] if p["name"] == "uncheval-premiere-mcp-server"),
        }
        self.assertEqual(found, dict.fromkeys(found, __version__))


class StdioTests(unittest.IsolatedAsyncioTestCase):
    def environment(self, port: int) -> dict[str, str]:
        return os.environ | {
            "PREMIERE_MCP_PORT": str(port),
            "PREMIERE_MCP_TOKEN": TOKEN,
            "PREMIERE_MCP_LOG_LEVEL": "DEBUG",
        }

    async def test_a_real_client_can_use_the_server(self) -> None:
        port = free_port()
        command = StdioServerParameters(
            command=sys.executable, args=["-m", "uncheval_premiere_mcp_server"], env=self.environment(port)
        )
        with open(os.devnull, "w") as quiet:
            async with stdio_client(command, errlog=quiet) as streams, ClientSession(*streams) as session:
                await session.initialize()
                names = {tool.name for tool in (await session.list_tools()).tools}
                self.assertEqual(
                    names,
                    {"premiere_get_status", "premiere_list_media", "premiere_build_sequence", "premiere_read_sequence"},
                )
                async with panel(port, {"status": {"project": None, "sequence": None}}):
                    self.assertTrue(
                        (await session.call_tool("premiere_get_status", {})).structured_content["connected"]
                    )

    def test_stdout_carries_only_mcp(self) -> None:
        start = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "test", "version": "0"},
            },
        }
        done = subprocess.run(
            [sys.executable, "-m", "uncheval_premiere_mcp_server"],
            input=json.dumps(start) + "\n",
            capture_output=True,
            text=True,
            timeout=30,
            env=self.environment(free_port()),
            check=False,
        )
        lines = done.stdout.splitlines()
        self.assertTrue(lines)
        for line in lines:
            self.assertEqual(json.loads(line)["jsonrpc"], "2.0")
        self.assertIn("listening", done.stderr)  # The log is written, but elsewhere.
        self.assertNotIn(TOKEN, done.stdout + done.stderr)

    def test_a_weak_token_stops_the_server_with_nothing_on_stdout(self) -> None:
        done = subprocess.run(
            [sys.executable, "-m", "uncheval_premiere_mcp_server"],
            input="",
            capture_output=True,
            text=True,
            timeout=30,
            env=self.environment(free_port()) | {"PREMIERE_MCP_TOKEN": "weak"},
            check=False,
        )
        self.assertNotEqual(done.returncode, 0)
        self.assertEqual(done.stdout, "")
        self.assertIn("PREMIERE_MCP_TOKEN", done.stderr)


if __name__ == "__main__":
    unittest.main()
