"""WebSocket side of the server: one authenticated Premiere panel at a time, on 127.0.0.1 only.

UXP can only open connections, so this side listens and the panel calls in. Messages are JSON text:

    panel  -> server  {"type": "hello", "protocol": 1, "token": "...", "client": {...}}
    server -> panel   {"type": "welcome", "protocol": 1, "server_version": "..."}
                      {"type": "denied", "code": "...", "message": "..."}   and the socket is closed
    server -> panel   {"type": "request", "id": "...", "method": "...", "params": {...}}
    panel  -> server  {"type": "progress", "id": "...", "step": "..."}      0 or more; restarts the timeout
                      {"type": "response", "id": "...", "ok": true, "result": {...}}
                      {"type": "response", "id": "...", "ok": false, "error": {"code", "message", "details"}}
    server -> panel   {"type": "ping"}    panel -> server  {"type": "pong"}
"""

from __future__ import annotations

import asyncio
import contextlib
import hmac
import json
import logging
import uuid
from collections.abc import Callable
from typing import Any

from websockets.asyncio.server import Server, ServerConnection, serve
from websockets.exceptions import ConnectionClosed

from uncheval_premiere_mcp_server import __version__
from uncheval_premiere_mcp_server.settings import HOST, Settings

logger = logging.getLogger(__name__)

PROTOCOL = 1
MAX_MESSAGE_BYTES = 16 * 1024 * 1024
CLOSE_DENIED = 4401
CLOSE_BUSY = 4409

Watcher = Callable[[str, dict[str, Any]], None]


class BridgeError(Exception):
    """Something went wrong between this server and the panel. `uncertain`: Premiere may have changed."""

    code = "bridge_error"
    uncertain = False


class ListenError(BridgeError):
    code = "cannot_listen"


class NotConnected(BridgeError):
    code = "not_connected"


class ConnectionLost(BridgeError):
    code = "connection_lost"
    uncertain = True


class ReplyTimeout(BridgeError):
    code = "reply_timeout"
    uncertain = True


class PanelError(BridgeError):
    """The panel answered, and the answer is an error."""

    def __init__(self, code: str, message: str, details: dict[str, Any]) -> None:
        super().__init__(message)
        self.code = code
        self.details = details


class _Panel:
    def __init__(self, socket: ServerConnection, client: dict[str, Any]) -> None:
        self.socket = socket
        self.client = client
        self.waiting: dict[str, asyncio.Queue[dict[str, Any] | None]] = {}
        self.pong = asyncio.Event()

    async def send(self, message: dict[str, Any]) -> None:
        await self.socket.send(json.dumps(message, ensure_ascii=False))


class Bridge:
    def __init__(
        self,
        settings: Settings,
        *,
        auth_timeout: float = 5.0,
        reply_timeout: float = 120.0,
        takeover_timeout: float = 2.0,
        connect_grace: float = 12.0,
        watcher: Watcher | None = None,
    ) -> None:
        self.settings = settings
        self.auth_timeout = auth_timeout
        self.reply_timeout = reply_timeout
        self.takeover_timeout = takeover_timeout
        # The panel tries again every 10 seconds at most, so a request that comes right after the start waits for it.
        self.connect_grace = connect_grace
        self._grace_ends = 0.0
        self._watcher = watcher
        self._server: Server | None = None
        self._panel: _Panel | None = None
        self._admission = asyncio.Lock()
        self._one_at_a_time = asyncio.Lock()
        self.connected = asyncio.Event()

    # ------------------------------------------------------------------ listening

    @property
    def listening(self) -> bool:
        return self._server is not None

    @property
    def client(self) -> dict[str, Any] | None:
        return self._panel.client if self._panel else None

    async def listen(self) -> None:
        """Start listening. Safe to call again, for example after another process has freed the port."""
        if self._server is not None:
            return
        try:
            self._server = await serve(
                self._handle,
                HOST,
                self.settings.port,
                compression=None,
                max_size=MAX_MESSAGE_BYTES,
                # Adobe does not say whether UXP answers protocol pings, and Premiere can block the panel's
                # script for a long time. A keepalive would cut a healthy connection in the middle of a build.
                ping_interval=None,
                close_timeout=2,
                server_header=None,
            )
        except OSError as exc:
            raise ListenError(
                f"Cannot listen on {HOST}:{self.settings.port} ({exc.strerror or exc}). Another copy of this server "
                "is probably running. Close it, or set another PREMIERE_MCP_PORT and enter the same port in the panel."
            ) from exc
        self._start_grace()
        self._tell("listening", port=self.settings.port)

    def _start_grace(self) -> None:
        self._grace_ends = asyncio.get_running_loop().time() + self.connect_grace

    async def _wait_for_panel(self) -> None:
        left = self._grace_ends - asyncio.get_running_loop().time()
        if self._panel is None and left > 0:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self.connected.wait(), left)

    async def close(self) -> None:
        server, self._server = self._server, None
        if server is not None:
            server.close()
            await server.wait_closed()

    def _tell(self, event: str, **data: Any) -> None:
        logger.info("%s %s", event, data)
        if self._watcher:
            self._watcher(event, data)

    # ------------------------------------------------------------------ one connection

    async def _handle(self, socket: ServerConnection) -> None:
        self._tell("opened")
        try:
            panel = await self._admit(socket)
        except ConnectionClosed:
            self._tell("closed_before_auth")
            return
        if panel is None:
            return
        try:
            async for raw in socket:
                self._receive(panel, raw)
        except ConnectionClosed:
            pass
        finally:
            self._drop(panel)
            self._tell("disconnected", code=socket.close_code, reason=socket.close_reason or "")

    async def _deny(self, socket: ServerConnection, close_code: int, code: str, message: str) -> None:
        self._tell("denied", code=code)
        # Say it in a message as well: the panel must be able to show the reason even if UXP hides close codes.
        await socket.send(json.dumps({"type": "denied", "code": code, "message": message}, ensure_ascii=False))
        await socket.close(close_code, code)

    async def _admit(self, socket: ServerConnection) -> _Panel | None:
        try:
            raw = await asyncio.wait_for(socket.recv(), self.auth_timeout)
        except TimeoutError:
            await self._deny(socket, CLOSE_DENIED, "auth_timeout", "トークンが送られてきませんでした。")
            return None
        hello = _parse(raw)
        token = hello.get("token") if hello else None
        if hello is None or hello.get("type") != "hello" or not isinstance(token, str):
            await self._deny(socket, CLOSE_DENIED, "bad_hello", "最初のメッセージの形が正しくありません。")
            return None
        # compare_digest on bytes: it refuses non-ASCII str, and takes the same time wherever the values differ.
        if not hmac.compare_digest(token.encode("utf-8", "surrogatepass"), self.settings.token.encode()):
            await self._deny(
                socket, CLOSE_DENIED, "bad_token", "トークンが違います。サーバー側のトークンを入れ直してください。"
            )
            return None
        if hello.get("protocol") != PROTOCOL:
            await self._deny(
                socket, CLOSE_DENIED, "bad_protocol", "パネルとサーバーの版が合いません。両方を同じ版にしてください。"
            )
            return None
        async with self._admission:
            if self._panel is not None and await self._still_alive(self._panel):
                await self._deny(socket, CLOSE_BUSY, "busy", "別の Premiere のパネルがすでに接続しています。")
                return None
            client = hello.get("client")
            panel = _Panel(socket, client if isinstance(client, dict) else {})
            await panel.send({"type": "welcome", "protocol": PROTOCOL, "server_version": __version__})
            self._panel = panel
            self.connected.set()
        self._tell("connected", client=panel.client)
        return panel

    async def _still_alive(self, panel: _Panel) -> bool:
        """A panel that is working on a request may be unable to answer, so it counts as alive."""
        if panel.waiting:
            return True
        panel.pong.clear()
        try:
            await panel.send({"type": "ping"})
            await asyncio.wait_for(panel.pong.wait(), self.takeover_timeout)
            return True
        except (ConnectionClosed, TimeoutError):
            self._drop(panel)
            panel.socket.transport.abort()
            return False

    def _drop(self, panel: _Panel) -> None:
        for queue in panel.waiting.values():
            queue.put_nowait(None)
        if self._panel is panel:
            self._panel = None
            self.connected.clear()
            self._start_grace()

    def _receive(self, panel: _Panel, raw: str | bytes) -> None:
        message = _parse(raw)
        if message is None:
            logger.warning("Ignored a message from the panel that is not a JSON object.")
            return
        if message.get("type") == "pong":
            panel.pong.set()
            return
        queue = panel.waiting.get(str(message.get("id")))
        if queue is None or message.get("type") not in ("progress", "response"):
            logger.warning("Ignored an unexpected message from the panel: type=%r", message.get("type"))
            return
        queue.put_nowait(message)

    # ------------------------------------------------------------------ requests

    async def request(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        reply_timeout: float | None = None,
        before_send: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        """Ask the panel for something. Requests run one after the other.

        before_send is called when the request is about to leave. If it was not called, the panel never got it.
        """
        await self.listen()
        async with self._one_at_a_time:
            await self._wait_for_panel()
            panel = self._panel
            if panel is None:
                raise NotConnected(
                    f"The Premiere panel is not connected (waiting on {HOST}:{self.settings.port}). Open Premiere, "
                    "then Window > UXP Plugins > UnCheval Premiere MCP, and check the port and token."
                )
            request_id = uuid.uuid4().hex
            queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
            panel.waiting[request_id] = queue
            try:
                if before_send:
                    before_send()
                try:
                    await panel.send({"type": "request", "id": request_id, "method": method, "params": params or {}})
                except ConnectionClosed as exc:
                    raise ConnectionLost(f"The panel disconnected while '{method}' was being sent.") from exc
                return await self._reply(queue, method, reply_timeout or self.reply_timeout)
            finally:
                panel.waiting.pop(request_id, None)

    async def _reply(self, queue: asyncio.Queue[dict[str, Any] | None], method: str, timeout: float) -> dict[str, Any]:
        last_step = "none"
        while True:
            try:
                message = await asyncio.wait_for(queue.get(), timeout)
            except TimeoutError as exc:
                raise ReplyTimeout(
                    f"No answer to '{method}' for {timeout:g} seconds (last step: {last_step})."
                ) from exc
            if message is None:
                raise ConnectionLost(f"The panel disconnected during '{method}' (last step: {last_step}).")
            if message["type"] == "progress":
                last_step = str(message.get("step", ""))
                self._tell("progress", method=method, step=last_step)
                continue
            if message.get("ok") is True and isinstance(message.get("result"), dict):
                return message["result"]
            error = message.get("error") if isinstance(message.get("error"), dict) else {}
            details = error.get("details")
            raise PanelError(
                str(error.get("code", "panel_error")),
                str(error.get("message", "The panel reported an error without a message.")),
                details if isinstance(details, dict) else {},
            )


def _parse(raw: str | bytes) -> dict[str, Any] | None:
    if not isinstance(raw, str):
        return None
    try:
        value = json.loads(raw)
    except (ValueError, RecursionError):
        return None
    return value if isinstance(value, dict) else None
