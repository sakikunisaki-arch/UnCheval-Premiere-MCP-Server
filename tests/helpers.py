"""Shared by the tests: a free port, and a panel that a test can script."""

from __future__ import annotations

import asyncio
import json
import socket
from contextlib import asynccontextmanager
from typing import Any

from websockets.asyncio.client import connect

from uncheval_premiere_mcp_server.settings import Settings

TOKEN = "test-token-0123456789"


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def settings() -> Settings:
    return Settings(free_port(), TOKEN)


def hello(token: Any = TOKEN, **more: Any) -> str:
    return json.dumps({"type": "hello", "protocol": 1, "token": token, "client": {"premiere_version": "test"}} | more)


@asynccontextmanager
async def panel(port: int, answers: dict[str, Any], calls: list[str] | None = None):
    """An authenticated panel. An answer is a result, an {"error": …}, or an async function(socket, params)."""

    async def serve(socket: Any) -> None:
        async for raw in socket:
            message = json.loads(raw)
            if message["type"] == "ping":
                await socket.send(json.dumps({"type": "pong"}))
                continue
            if calls is not None:
                calls.append(message["method"])
            answer = answers[message["method"]]
            if callable(answer):
                answer = await answer(socket, message["params"])
                if answer is None:
                    continue
            body = {"ok": False, "error": answer["error"]} if "error" in answer else {"ok": True, "result": answer}
            await socket.send(json.dumps({"type": "response", "id": message["id"]} | body))

    async with connect(f"ws://127.0.0.1:{port}", max_size=None) as socket:
        await socket.send(hello())
        assert json.loads(await socket.recv())["type"] == "welcome"
        task = asyncio.create_task(serve(socket))
        try:
            yield socket
        finally:
            task.cancel()
