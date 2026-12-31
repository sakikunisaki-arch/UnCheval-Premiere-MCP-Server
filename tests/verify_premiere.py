"""The fixed test on a real Premiere, through the real MCP server. Not part of the automated tests.

    uv run python tests/verify_premiere.py build     create the sequence and check it
    uv run python tests/verify_premiere.py reopen    check it again after saving, closing and opening the project

Everything read is kept in verify_build.json and verify_reopen.json (project and file names included).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]
FPS = "30000/1001"
CUTS = [
    {"in_frame": 100, "out_frame": 160},
    {
        "in_frame": 300,
        "out_frame": 390,
        "disabled": True,
        "marker_name": "無効カット",
        "marker_comment": "言い直しのため除外",
    },
    {"in_frame": 120, "out_frame": 150},
]
# Written down by hand and not calculated by the code under test: start, end, source in, source out, disabled.
EXPECTED = [(0, 60, 100, 160, False), (60, 150, 300, 390, True), (150, 180, 120, 150, False)]
EXPECTED_MARKERS = [(60, "無効カット", "言い直しのため除外")]
CLIP_FIELDS = ("start_frame", "end_frame", "source_in_frame", "source_out_frame", "disabled")


class Stop(Exception):
    """The check cannot go on."""


class Report:
    def __init__(self) -> None:
        self.failed = 0

    def check(self, label: str, good: bool, found: Any = "") -> None:
        self.failed += not good
        print(f"  [{'合格' if good else '不合格'}] {label}" + ("" if good else f"\n           実際: {found}"))


def rows(sequence: dict[str, Any], track: str) -> list[tuple[Any, ...]]:
    return [tuple(clip[key] for key in CLIP_FIELDS) for clip in sequence["clips"] if clip["track"] == track]


def comparable(sequence: dict[str, Any]) -> dict[str, Any]:
    """What has to be the same after reopening. IDs may be given out anew, so they are left out."""
    clips = [{key: value for key, value in clip.items() if key != "media_id"} for clip in sequence["clips"]]
    return {"clips": clips, "markers": sequence["markers"], "total_frames": sequence["total_frames"]}


def check_sequence(report: Report, sequence: dict[str, Any]) -> None:
    tracks = sorted({clip["track"] for clip in sequence["clips"]})
    report.check("映像クリップの位置・素材区間・無効状態（V1）", rows(sequence, "V1") == EXPECTED, rows(sequence, "V1"))
    report.check("映像は V1 だけにある", [t for t in tracks if t.startswith("V")] == ["V1"], tracks)
    audio = [track for track in tracks if track.startswith("A")]
    report.check("音声クリップがある", bool(audio), tracks)
    for track in audio:
        found = rows(sequence, track)
        report.check(f"音声クリップの位置・素材区間・無効状態（{track}）", found == EXPECTED, found)
    report.check("総尺 180 フレーム", sequence["total_frames"] == 180, sequence["total_frames"])
    markers = [(marker["frame"], marker["name"], marker["comment"]) for marker in sequence["markers"]]
    report.check("②の先頭に日本語のマーカー", markers == EXPECTED_MARKERS, markers)
    report.check("フレームレート 29.97", sequence["fps"] == FPS, sequence["fps"])
    report.check("タイムコード表示がドロップフレーム", sequence["timecode_mode"] == "DF", sequence["timecode_mode"])


async def call(session: ClientSession, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
    result = await session.call_tool(name, arguments or {})
    if result.is_error or not isinstance(result.structured_content, dict):
        raise Stop(f"{name} がエラーを返しました: {result.content}")
    return result.structured_content


async def connected(session: ClientSession) -> dict[str, Any]:
    status: dict[str, Any] = {}
    ends = time.monotonic() + 120
    waiting = False
    while time.monotonic() < ends:
        status = await call(session, "premiere_get_status")
        if status.get("connected"):
            print(f"Premiere {status['premiere_version']} / {status['os']} / プロジェクト: {status['project_name']}\n")
            if not status["project_name"]:
                raise Stop("Premiere でプロジェクトを開いてから、もう一度実行してください。")
            return status
        if not waiting:
            waiting = True
            print("Premiere のパネルがつながるのを待っています（最大 2 分）…")
        await asyncio.sleep(1)
    raise Stop(f"パネルとつながりませんでした。{status.get('error') or status.get('hint')}")


async def all_media(session: ClientSession) -> list[dict[str, Any]]:
    media: list[dict[str, Any]] = []
    while True:
        page = await call(session, "premiere_list_media", {"offset": len(media), "limit": 100})
        if not page["ok"]:
            raise Stop(f"素材の一覧を取れません: {page['error']}")
        media += page["media"]
        if not page["media"] or len(media) >= page["total"]:
            return media


def choose(media: list[dict[str, Any]]) -> dict[str, Any]:
    usable = [
        entry
        for entry in media
        if entry["fps"] == FPS and isinstance(entry["duration_frames"], int) and entry["duration_frames"] >= 390
    ]
    if not usable:
        raise Stop("29.97fps で 390 フレーム（約 13 秒）以上の素材が、プロジェクトにありません。")
    if len(usable) == 1:
        return usable[0]
    for number, entry in enumerate(usable, 1):
        print(f"  {number}: {entry['name']}  ({entry['duration_frames']} フレーム, {entry['timecode_mode']})")
    answer = input("テストに使う素材の番号を入れて Enter を押してください: ").strip()
    if not (answer.isascii() and answer.isdigit() and 1 <= int(answer) <= len(usable)):
        raise Stop("番号が正しくありません。")
    return usable[int(answer) - 1]


def save(name: str, content: dict[str, Any]) -> None:
    (ROOT / name).write_text(json.dumps(content, ensure_ascii=False, indent=2), encoding="utf-8")


def show_failed_build(answer: dict[str, Any]) -> None:
    print(f"  [不合格] 配置\n           理由: {answer['error']}")
    for difference in answer.get("differences", []):
        print(f"           {difference}")
    remains = answer.get("remains")
    if remains:
        sequence = remains.get("sequence") or {}
        print(f"           止まった所: {remains.get('step')} / 残ったシーケンス: {sequence.get('name') or 'なし'}")
    if answer.get("uncertain"):
        print("           途中で切れたため、シーケンスが残っているかもしれません。Premiere で確かめてください。")
    print("\n詳しい内容は verify_build.json にあります。別の方法では作り直していません。")


async def build(session: ClientSession) -> int:
    report = Report()
    status = await connected(session)
    source = choose(await all_media(session))
    print("使う素材（「取得不可」は Premiere から取れなかった項目で、不合格ではありません）")
    for label, key in (
        ("名前", "name"),
        ("fps", "fps"),
        ("DF/NDF", "timecode_mode"),
        ("解像度", "resolution"),
        ("開始TC", "start_timecode"),
        ("尺", "duration_frames"),
        ("音声", "audio"),
    ):
        print(f"  {label}: {source[key]}")

    before = None
    if status["active_sequence_id"]:
        before = await call(session, "premiere_read_sequence", {"sequence_id": status["active_sequence_id"]})
    name = f"UnCheval固定テスト_{datetime.now():%Y%m%d_%H%M%S}"
    request = {
        "request_id": f"verify-{uuid.uuid4().hex}",
        "sequence_name": name,
        "cuts": [cut | {"media_id": source["media_id"]} for cut in CUTS],
    }
    print(f"\nシーケンス「{name}」を作っています。終わるまで Premiere を操作しないでください…")
    answer = await call(session, "premiere_build_sequence", request)
    state = {"status": status, "source": source, "request": request, "answer": answer}
    save("verify_build.json", state)
    if not answer["ok"]:
        show_failed_build(answer)
        return 1

    print("\n読み戻した結果")
    read = await call(session, "premiere_read_sequence", {"sequence_id": answer["sequence"]["sequence_id"]})
    if not read["ok"]:
        raise Stop(f"読み戻せません: {read['error']}")
    save("verify_build.json", state | {"read": read})
    check_sequence(report, read)
    again = await call(session, "premiere_build_sequence", request)
    report.check(
        "同じ request_id の再送で二重に作らない", bool(again.get("replayed") and again["ok"]), again.get("error")
    )
    twin = await call(session, "premiere_build_sequence", request | {"request_id": f"verify-{uuid.uuid4().hex}"})
    report.check("同名のシーケンスがあれば作らない", twin.get("code") == "sequence_exists", twin.get("error") or twin)
    after = next((entry for entry in await all_media(session) if entry["media_id"] == source["media_id"]), {})
    marks = after.get("source_in_out")
    report.check("元素材の In/Out 点が処理の前と同じ", marks == source["source_in_out"], marks)
    if before and before["ok"]:
        now = await call(session, "premiere_read_sequence", {"sequence_id": status["active_sequence_id"]})
        report.check(
            f"前から開いていたシーケンス「{before['sequence_name']}」が変わっていない",
            now["ok"] and comparable(now) == comparable(before),
            now.get("error", "内容が違います"),
        )
    else:
        print("  [未検証] 既存シーケンスが変わらないこと（シーケンスを 1 本開いてから実行すると確認できます）")
    return finish(report, "次は手順書の「保存して開き直した後の照合」に進んでください。")


async def reopen(session: ClientSession) -> int:
    path = ROOT / "verify_build.json"
    state = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    if "read" not in state:
        raise Stop("先に build を実行してください。シーケンスができていないと、照合できません。")
    report = Report()
    status = await connected(session)
    if status["premiere_version"] != state["status"]["premiere_version"]:
        print(f"注意: build のときの版は {state['status']['premiere_version']} でした。\n")
    name = state["request"]["sequence_name"]
    read = await call(session, "premiere_read_sequence", {"sequence_name": name})
    save("verify_reopen.json", {"status": status, "read": read})
    if not read["ok"]:
        raise Stop(f"シーケンス「{name}」を読めません: {read['error']}")
    print(f"開き直した後の「{name}」")
    check_sequence(report, read)
    report.check("保存前に読み戻した内容と同じ", comparable(read) == comparable(state["read"]), "内容が違います")
    marks = [entry["source_in_out"] for entry in read["media"]]
    report.check("元素材の In/Out 点が最初と同じ", marks == [state["source"]["source_in_out"]], marks)
    return finish(report, "次は手順書の「目で見る確認」に進んでください。")


def finish(report: Report, next_step: str) -> int:
    if report.failed:
        print(f"\n不合格の項目が {report.failed} 件あります。この画面の内容を、そのまま記録してください。")
        return 1
    print(f"\nこの段階の項目は、すべて合格です。{next_step}")
    return 0


async def main(step: str) -> int:
    server = StdioServerParameters(
        command=sys.executable, args=["-m", "uncheval_premiere_mcp_server"], env=dict(os.environ)
    )
    async with stdio_client(server) as streams, ClientSession(*streams) as session:
        await session.initialize()
        try:
            return await (build if step == "build" else reopen)(session)
        except Stop as exc:
            print(f"\n中止: {exc}")
            return 1


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(errors="replace")  # A Windows console may lack a character of a file name.
    parser = argparse.ArgumentParser(description="Premiere の実機で固定テストを行います。")
    parser.add_argument("step", choices=("build", "reopen"))
    raise SystemExit(asyncio.run(main(parser.parse_args().step)))
