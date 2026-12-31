"""UnCheval-Premiere-MCP-Server: Adobe Premiere over MCP (stdio). Stage 1: place a cut list and read it back."""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Annotated, Any

from mcp.server.mcpserver import MCPServer
from pydantic import WithJsonSchema

from uncheval_premiere_mcp_server import __version__
from uncheval_premiere_mcp_server.bridge import Bridge, BridgeError, ListenError, NotConnected, PanelError
from uncheval_premiere_mcp_server.plan import Cut, Plan, PlanError, check_request, cuts_schema, fingerprint, make_plan
from uncheval_premiere_mcp_server.readback import (
    describe_media,
    describe_sequence,
    differences,
    summarize,
    unconfirmed,
)
from uncheval_premiere_mcp_server.settings import HOST, Settings, SettingsError, load_settings

# Never write logs to stdout because MCP stdio transport uses stdout exclusively for JSON-RPC.
logging.basicConfig(
    level=os.environ.get("PREMIERE_MCP_LOG_LEVEL", "WARNING").upper(),
    stream=sys.stderr,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)

MAX_DIFFERENCES = 30
BUILD_REPLY_TIMEOUT = 180.0  # Restarts at every step the panel reports.

SERVER_INSTRUCTIONS = (
    "You are controlling a live Adobe Premiere through a UXP panel. "
    "Workflow: (1) premiere_get_status. (2) premiere_list_media for media_id, fps and length. "
    "(3) premiere_build_sequence puts cuts on a NEW sequence, one after the other; it never changes existing ones. "
    "Sections are [in_frame, out_frame) in source frames counted from 0. Make up a new request_id for each new build. "
    "(4) premiere_read_sequence shows what is really there. "
    "If 'uncertain' is true, do not start a new build: read the sequence first, or send the same request_id again, "
    "which never builds twice. If ok is false, tell the user the 'error' and what 'remains' in the project. "
    "If 'unconfirmed' is there, tell the user what could not be checked. "
    "If the code is 'too_many_clips', nothing was made: split the cuts into several sequences of at most "
    "'cuts_that_fit' cuts, and ask the user before doing so. "
    "A value of '取得不可' means that Premiere does not provide it; do not guess it. '未設定' means not set."
)


@dataclass
class _Known:
    """A build that was sent to the panel. It is never sent again, unless the panel says that nothing was changed."""

    fingerprint: str
    record: dict[str, Any]  # What is known here, in case the panel loses its own record of the build.
    answer: dict[str, Any] | None = None  # None: the outcome is not known here; the panel has to be asked.


def _error(exc: Exception, **more: Any) -> dict[str, Any]:
    answer: dict[str, Any] = {"ok": False, "error": str(exc), "error_type": type(exc).__name__}
    if isinstance(exc, BridgeError):
        answer["code"] = exc.code
        if exc.uncertain:
            answer["uncertain"] = True
    if isinstance(exc, PanelError) and exc.details:
        answer["details"] = exc.details
    return answer | more


class Tools:
    """The four tools. Each returns `ok`; a failure is an answer, not an exception."""

    def __init__(self, bridge: Bridge) -> None:
        self.bridge = bridge
        self._builds: dict[str, _Known] = {}
        self._building = asyncio.Lock()

    async def premiere_get_status(self) -> dict[str, Any]:
        """Get the connection to Premiere, its version, the open project and the active sequence."""
        try:
            state = await self.bridge.request("status")
        except NotConnected as exc:
            return {"ok": True, "connected": False, "port": self.bridge.settings.port, "hint": str(exc)}
        except BridgeError as exc:
            return _error(exc, connected=False)
        client = self.bridge.client or {}
        project, sequence = state.get("project"), state.get("sequence")
        return {
            "ok": True,
            "connected": True,
            "premiere_version": client.get("premiere_version"),
            "uxp_version": client.get("uxp_version"),
            "plugin_version": client.get("plugin_version"),
            "os": client.get("os"),
            "project_name": project["name"] if project else None,
            "project_id": project["id"] if project else None,
            "active_sequence_name": sequence["name"] if sequence else None,
            "active_sequence_id": sequence["id"] if sequence else None,
        }

    async def premiere_list_media(self, offset: int = 0, limit: int = 100) -> dict[str, Any]:
        """List the media in the open project: ID, name, path, fps, DF/NDF, resolution, start timecode, length, audio.

        '取得不可' marks a value that Premiere does not provide for that file.

        Args:
            offset: Number of items to skip.
            limit: Maximum number of items to return (1 to 200).
        """
        try:
            answer = await self.bridge.request(
                "list_media", {"offset": max(0, offset), "limit": max(1, min(limit, 200))}
            )
        except BridgeError as exc:
            return _error(exc)
        return {
            "ok": True,
            "project_name": answer["project"]["name"],
            "project_id": answer["project"]["id"],
            "total": answer["total"],
            "media": [describe_media(entry) for entry in answer["media"]],
        }

    async def premiere_read_sequence(
        self, sequence_name: str | None = None, sequence_id: str | None = None
    ) -> dict[str, Any]:
        """Read every video and audio clip (position, source section, disabled) and every marker of a sequence.

        Args:
            sequence_name: Name of the sequence. Omit both to read the active sequence.
            sequence_id: ID of the sequence, when several have the same name.
        """
        try:
            return {"ok": True, **describe_sequence(await self._read(sequence_name, sequence_id))}
        except (BridgeError, ValueError) as exc:
            # Reading changes nothing, so a lost connection leaves no doubt here.
            return {key: value for key, value in _error(exc).items() if key != "uncertain"}

    async def premiere_build_sequence(
        self,
        request_id: str,
        sequence_name: str,
        cuts: Annotated[list[Cut], WithJsonSchema(cuts_schema())],
        project_id: str | None = None,
    ) -> dict[str, Any]:
        """Create a NEW sequence, place the cuts on it one after the other, and check the result by reading it back.

        Existing sequences and the In/Out points of the source are never changed. If the name is taken, nothing is
        created. Sending the same request_id again returns the first outcome and never builds twice. Many cuts from late
        in long sources can be too much for Premiere. They are refused with the code 'too_many_clips' before anything is
        made, and 'cuts_that_fit' says how many of the first cuts would do.

        Args:
            request_id: An ID you make up for this build, for example 'cutplan-0001'. Use a new one for new content.
            sequence_name: Name of the new sequence.
            cuts: The cuts in order. in_frame and out_frame are source frames from 0; out_frame is not included.
            project_id: project_id from premiere_list_media. If given, a different open project is refused.
        """
        try:
            check_request(request_id, sequence_name, cuts)
        except PlanError as exc:
            return _error(exc, changed=False)
        content = fingerprint(sequence_name, cuts, project_id)
        async with self._building:
            known = self._builds.get(request_id)
            if known and known.fingerprint != content:
                return self._conflict(request_id)
            if known and known.answer:
                return known.answer | {"replayed": True}
            tried_before = known is not None
            try:
                record = (await self.bridge.request("find_build", {"request_id": request_id})).get("record")
                if not record and known:
                    record = known.record | {"fingerprint": content, "sequence_name": sequence_name}
                if record:
                    tried_before = True
                    return await self._resume(request_id, content, sequence_name, cuts, project_id, record)
                ids = sorted({cut.media_id for cut in cuts})
                media = (await self.bridge.request("list_media", {"ids": ids}))["media"]
                plan = make_plan(request_id, sequence_name, cuts, project_id, media)
            except (BridgeError, PlanError) as exc:
                # Only questions were asked so far, but an earlier attempt may have changed something.
                answer = _error(exc)
                answer.pop("uncertain", None)
                return answer | ({"uncertain": True} if tried_before else {"changed": False})
            return await self._build(plan)

    # ------------------------------------------------------------------ building

    async def _build(self, plan: Plan) -> dict[str, Any]:
        # Kept from right before the sending, so that it is there however this ends: also if the connection breaks, no
        # answer comes, or the call is cancelled. Until the sending nothing can have changed, and the ID stays free.
        known = _Known(plan.fingerprint, _uncertain_record("The build was sent, but its outcome did not arrive."))

        def remember() -> None:
            self._builds[plan.request_id] = known

        try:
            result = await self.bridge.request(
                "build", plan.to_wire(), reply_timeout=BUILD_REPLY_TIMEOUT, before_send=remember
            )
        except PanelError as exc:
            if exc.details.get("changed") is False:
                del self._builds[plan.request_id]  # Nothing was created, so the ID is free again.
                return _error(exc, changed=False)
            if "remains" not in exc.details:
                known.record = _uncertain_record(str(exc))
                return _error(exc, uncertain=True, hint=_uncertain_hint(plan.name))
            answer = _error(exc, changed=True, remains=_describe_remains(exc.details))
            answer.pop("details", None)
            known.answer = answer
            return answer
        except BridgeError as exc:
            if plan.request_id not in self._builds:  # Not connected any more before the request was sent.
                return _error(exc, changed=False)
            known.record = _uncertain_record(str(exc))
            return _error(exc, hint=_uncertain_hint(plan.name))
        known.record = {"state": "done", "sequence_id": result["sequence_id"]}
        return await self._verify(plan, result["sequence_id"], result)

    async def _verify(self, plan: Plan, sequence_id: str, result: dict[str, Any]) -> dict[str, Any]:
        """`result` is what the panel said when it had finished."""
        try:
            answer = await self._read(None, sequence_id)
        except BridgeError as exc:
            return _error(exc, uncertain=True, hint="The cuts were placed, but could not be read back for the check.")
        found = differences(plan, answer)
        outcome: dict[str, Any] = {
            "ok": not found,
            "request_id": plan.request_id,
            "changed": True,
            "verified": not found,
            "sequence": summarize(describe_sequence(answer)),
        }
        if found:
            outcome |= {
                "error": "The sequence differs from the cut list.",
                "differences": found[:MAX_DIFFERENCES],
                "difference_count": len(found),
            }
        if "estimated_clips" in result:
            outcome["work"] = {key: result.get(key) for key in ("estimated_clips", "limit", "batches")}
        doubts = unconfirmed(plan, answer)
        if doubts:
            outcome["unconfirmed"] = doubts
        record = {"state": "done", "sequence_id": sequence_id}
        self._builds[plan.request_id] = _Known(plan.fingerprint, record, outcome)
        return outcome

    async def _resume(
        self, request_id: str, content: str, name: str, cuts: list[Cut], project_id: str | None, record: dict[str, Any]
    ) -> dict[str, Any]:
        """This request_id has been worked on before. Find out what became of it; never build again."""
        if record.get("fingerprint") != content:
            return self._conflict(request_id)
        state, sequence_id = record.get("state"), record.get("sequence_id")
        if state == "running":
            return {
                "ok": False,
                "uncertain": True,
                "replayed": True,
                "code": "still_running",
                "error": "Premiere is still working on this request. Wait, then send the same request_id again.",
            }
        contents, problem = None, None
        try:
            # Without an ID nobody saw the sequence being made. One of that name may still come from this request.
            contents = await self._read(None if sequence_id else name, sequence_id)
        except PanelError as exc:
            problem = str(exc)
        if state == "done" and contents:
            media = (await self.bridge.request("list_media", {"ids": sorted({cut.media_id for cut in cuts})}))["media"]
            plan = make_plan(request_id, name, cuts, project_id, media)
            return (await self._verify(plan, sequence_id, record.get("outcome") or {})) | {"replayed": True}
        reason = (record.get("outcome") or {}).get("message", "no reason stored")
        errors = {
            "done": "This request was completed before, but its sequence cannot be read in the open project.",
            "failed": f"This request failed before: {reason}",
            "uncertain": f"It is not known whether this request created its sequence: {reason}",
            "interrupted": "This request was interrupted, because the panel was closed or reloaded.",
        }
        answer: dict[str, Any] = {
            "ok": False,
            "replayed": True,
            **({"changed": True} if sequence_id else {"uncertain": True}),
            "code": f"previously_{state}",
            "error": errors.get(str(state), "The outcome of this request is not known."),
            "remains": {
                "sequence_id": sequence_id,
                "sequence_name": record.get("sequence_name"),
                "contents": describe_sequence(contents) if contents else None,
            },
            "hint": "It was not built again. Check the sequence in Premiere, delete it if it is not wanted, "
            "and use a new request_id.",
        }
        if contents and not sequence_id:
            answer["remains"] |= {"sequence_id": contents["sequence"]["id"], "found_by_name": True}
            answer["hint"] += " Only the name of this sequence matches; somebody else may have made it."
        if problem:
            answer["remains"]["contents_error"] = problem
        return answer

    def _conflict(self, request_id: str) -> dict[str, Any]:
        return {
            "ok": False,
            "changed": False,
            "code": "request_id_conflict",
            "error": f"request_id '{request_id}' was already used for a different cut list. Use a new one.",
        }

    async def _read(self, name: str | None, sequence_id: str | None) -> dict[str, Any]:
        return await self.bridge.request("read_sequence", {"name": name, "id": sequence_id})


def _uncertain_record(message: str) -> dict[str, Any]:
    return {"state": "uncertain", "outcome": {"message": message}}


def _uncertain_hint(name: str) -> str:
    return (
        f"The sequence '{name}' may be there, complete or in part. Read it with premiere_read_sequence while the panel "
        "is connected, then decide. Sending the same request_id again is safe: it returns the outcome and does not "
        "build twice."
    )


def _describe_remains(details: dict[str, Any]) -> dict[str, Any]:
    remains = dict(details["remains"])
    contents = remains.get("contents")
    if contents:
        described = describe_sequence({"project": None, "sequence": contents, "media": []})
        remains["contents"] = {key: described[key] for key in ("total_frames", "clips", "markers")}
    return remains


def create_server(bridge: Bridge) -> MCPServer:
    tools = Tools(bridge)

    @asynccontextmanager
    async def lifespan(_server: MCPServer) -> AsyncIterator[None]:
        try:
            await bridge.listen()
        except ListenError as exc:
            logger.error("%s", exc)  # The tools try again and report it to the client.
        try:
            yield
        finally:
            await bridge.close()

    server = MCPServer(
        "UnCheval-Premiere-MCP-Server",
        title="UnCheval-Premiere-MCP-Server",
        version=__version__,
        instructions=SERVER_INSTRUCTIONS,
        log_level="WARNING",
        lifespan=lifespan,
    )
    functions: tuple[Callable[..., Any], ...] = (
        tools.premiere_get_status,
        tools.premiere_list_media,
        tools.premiere_build_sequence,
        tools.premiere_read_sequence,
    )
    for function in functions:
        server.tool()(function)
    return server


def _load() -> Settings:
    try:
        return load_settings()
    except (SettingsError, OSError) as exc:
        raise SystemExit(f"Cannot start: {exc}") from exc  # Python writes this to stderr.


def main() -> None:
    """Start the MCP server over stdio, or run one of the helpers for setting up the panel."""
    parser = argparse.ArgumentParser(prog="uncheval-premiere-mcp-server")
    helpers = parser.add_mutually_exclusive_group()
    helpers.add_argument("--check", action="store_true", help="test the connection to the panel without an MCP client")
    helpers.add_argument("--show-token", action="store_true", help="print the port and token to enter in the panel")
    options = parser.parse_args()
    if options.check or options.show_token:
        sys.stdout.reconfigure(errors="replace")  # A Windows console may lack a character.
    settings = _load()
    if options.show_token:
        print(f"ポート   : {settings.port}\nトークン : {settings.token}\n待ち受け : ws://{HOST}:{settings.port}")
        return
    if options.check:
        from uncheval_premiere_mcp_server.comm_check import check

        try:
            raise SystemExit(0 if asyncio.run(check(settings)) else 1)
        except KeyboardInterrupt:
            raise SystemExit(130) from None
    create_server(Bridge(settings)).run(transport="stdio")


if __name__ == "__main__":
    main()
