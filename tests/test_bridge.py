import asyncio
import json
import logging
import os
import socket
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed

from tests.helpers import TOKEN, hello, panel, settings
from uncheval_premiere_mcp_server.bridge import (
    Bridge,
    ConnectionLost,
    ListenError,
    NotConnected,
    PanelError,
    ReplyTimeout,
)
from uncheval_premiere_mcp_server.settings import SettingsError, load_settings


class BridgeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        logging.disable(logging.CRITICAL)
        self.settings = settings()
        self.bridge = Bridge(self.settings, auth_timeout=0.2, reply_timeout=0.3, takeover_timeout=0.2, connect_grace=0)
        await self.bridge.listen()

    async def asyncTearDown(self) -> None:
        await self.bridge.close()
        logging.disable(logging.NOTSET)

    async def refused(self, first_message: str | bytes | None) -> tuple[str, int]:
        async with connect(f"ws://127.0.0.1:{self.settings.port}") as client:
            if first_message is not None:
                await client.send(first_message)
            answer = json.loads(await client.recv())
            self.assertEqual(answer["type"], "denied")
            with self.assertRaises(ConnectionClosed):
                await client.recv()
            self.assertIsNone(self.bridge.client)
            return answer["code"], client.close_code

    async def test_only_loopback_is_bound(self) -> None:
        addresses = {s.getsockname()[0] for s in self.bridge._server.sockets}
        self.assertEqual(addresses, {"127.0.0.1"})

    async def test_connections_without_the_right_token_are_refused(self) -> None:
        for message, code in (
            (hello("wrong-token-0123456789"), "bad_token"),
            (hello(""), "bad_token"),
            (hello(TOKEN + "x"), "bad_token"),
            (hello("日本語" * 8), "bad_token"),
            (hello("\ud800" * 20), "bad_token"),
            (hello(None), "bad_hello"),
            (hello(123), "bad_hello"),
            (json.dumps({"type": "response", "id": "1", "ok": True, "result": {}}), "bad_hello"),
            ("not json", "bad_hello"),
            ("[" * 100000, "bad_hello"),
            (b"\x00", "bad_hello"),
            (None, "auth_timeout"),
            (hello(protocol=2), "bad_protocol"),
        ):
            with self.subTest(code=code, message=str(message)[:60]):
                self.assertEqual(await self.refused(message), (code, 4401))

    async def test_right_token_is_accepted_and_requests_are_answered(self) -> None:
        async with panel(self.settings.port, {"echo": {"text": "日本語"}}):
            self.assertEqual(self.bridge.client, {"premiere_version": "test"})
            self.assertEqual(await self.bridge.request("echo"), {"text": "日本語"})

    async def test_second_panel_is_refused_while_the_first_is_alive(self) -> None:
        async with panel(self.settings.port, {"echo": {"text": "1"}}):
            async with connect(f"ws://127.0.0.1:{self.settings.port}") as second:
                await second.send(hello())
                self.assertEqual(json.loads(await second.recv())["code"], "busy")
            self.assertEqual(await self.bridge.request("echo"), {"text": "1"})

    async def test_a_dead_connection_makes_room(self) -> None:
        async with connect(f"ws://127.0.0.1:{self.settings.port}") as silent:
            await silent.send(hello())
            await silent.recv()  # It never answers the ping that follows.
            async with panel(self.settings.port, {"echo": {"text": "new"}}):
                self.assertEqual(await self.bridge.request("echo"), {"text": "new"})

    async def test_not_connected(self) -> None:
        with self.assertRaises(NotConnected) as caught:
            await self.bridge.request("status")
        self.assertFalse(caught.exception.uncertain)

    async def test_a_request_right_after_the_start_waits_for_the_panel(self) -> None:
        early = settings()
        bridge = Bridge(early, connect_grace=5)
        await bridge.listen()
        request = asyncio.create_task(bridge.request("echo"))
        await asyncio.sleep(0.1)
        async with panel(early.port, {"echo": {"text": "in time"}}):
            self.assertEqual(await request, {"text": "in time"})
        await bridge.close()

    async def test_disconnect_during_a_request_is_uncertain(self) -> None:
        async def vanish(client, _params):
            await client.close()

        async with panel(self.settings.port, {"build": vanish}):
            with self.assertRaises(ConnectionLost) as caught:
                await self.bridge.request("build")
        self.assertTrue(caught.exception.uncertain)
        async with panel(self.settings.port, {"echo": {"text": "again"}}):
            self.assertEqual(await self.bridge.request("echo"), {"text": "again"})

    async def test_silence_is_uncertain_and_progress_extends_the_wait(self) -> None:
        async def silent(_client, _params):
            return None

        async def slow(client, _params):
            for step in range(4):
                await asyncio.sleep(0.15)
                message = {"type": "progress", "id": next(iter(self.bridge._panel.waiting)), "step": str(step)}
                await client.send(json.dumps(message))
            return {"done": True}

        async with panel(self.settings.port, {"silent": silent, "slow": slow}):
            self.assertEqual(await self.bridge.request("slow"), {"done": True})
            with self.assertRaises(ReplyTimeout) as caught:
                await self.bridge.request("silent")
        self.assertTrue(caught.exception.uncertain)

    async def test_panel_errors_keep_their_code(self) -> None:
        error = {"code": "sequence_exists", "message": "ある", "details": {"changed": False}}
        async with panel(self.settings.port, {"build": {"error": error}}):
            with self.assertRaises(PanelError) as caught:
                await self.bridge.request("build")
        self.assertEqual((caught.exception.code, caught.exception.details), ("sequence_exists", {"changed": False}))

    async def test_taken_port_is_reported_and_tried_again(self) -> None:
        with socket.socket() as other:
            other.bind(("127.0.0.1", 0))
            other.listen()
            blocked = Bridge(type(self.settings)(other.getsockname()[1], TOKEN), connect_grace=0)
            with self.assertRaises(ListenError):
                await blocked.request("status")
        with self.assertRaises(NotConnected):
            await blocked.request("status")
        await blocked.close()

    async def test_the_token_is_never_logged(self) -> None:
        logging.disable(logging.NOTSET)
        with self.assertLogs("uncheval_premiere_mcp_server", "DEBUG") as logs:
            await self.refused(hello(TOKEN + "-wrong"))
            async with panel(self.settings.port, {}):
                pass
        self.assertNotIn(TOKEN, "\n".join(logs.output) + repr(self.settings))


class SettingsTests(unittest.TestCase):
    def load(self, **environment: str):
        with tempfile.TemporaryDirectory() as home, patch.dict(os.environ, environment, clear=True):
            with patch.object(Path, "home", return_value=Path(home)):
                first = load_settings()
                path = Path(home) / ".uncheval-premiere-mcp" / "token"
                mode = stat.S_IMODE(path.stat().st_mode) if path.exists() else None
                return first, load_settings(), mode

    def test_a_token_is_made_once_and_only_the_owner_can_read_it(self) -> None:
        first, second, mode = self.load()
        self.assertEqual(first, second)
        self.assertGreaterEqual(len(first.token), 40)
        if os.name == "posix":
            self.assertEqual(mode, 0o600)
        self.assertNotEqual(first.token, self.load()[0].token)

    def test_weak_or_wrong_settings_stop_the_server(self) -> None:
        for environment in (
            {"PREMIERE_MCP_TOKEN": ""},
            {"PREMIERE_MCP_TOKEN": "short"},
            {"PREMIERE_MCP_TOKEN": "あ" * 20},
            {"PREMIERE_MCP_TOKEN": "with space 0123456789"},
            {"PREMIERE_MCP_PORT": "80"},
            {"PREMIERE_MCP_PORT": "x"},
            {"PREMIERE_MCP_PORT": "99999"},
            {"PREMIERE_MCP_PORT": "-5000"},
        ):
            with self.subTest(environment=environment), self.assertRaises(SettingsError):
                self.load(**environment)


if __name__ == "__main__":
    unittest.main()
