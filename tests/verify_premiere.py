"""The fixed test on a real Premiere, through the real MCP server. Not part of the automated tests.

    uv run python tests/verify_premiere.py build     create the sequence and check it
    uv run python tests/verify_premiere.py reopen    check it again after saving, closing and opening the project
    uv run python tests/verify_premiere.py two       cuts from two sources, for example with different audio
    uv run python tests/verify_premiere.py many 50   how long 50 (or 100) cuts take
    uv run python tests/verify_premiere.py many 50 --whole    the same with cuts from the whole length of the source
    uv run python tests/verify_premiere.py cutoff    this program cuts the connection while the cuts are being placed
    uv run python tests/verify_premiere.py switch    another project is opened while the cuts are being placed

Everything read is kept in verify_<step>.json (project and file names included).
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

from mcp import Client, ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from uncheval_premiere_mcp_server import __version__
from uncheval_premiere_mcp_server.bridge import Bridge
from uncheval_premiere_mcp_server.server import create_server
from uncheval_premiere_mcp_server.settings import load_settings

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
# The same for two sources: the number of the source, start, end, source in, source out, disabled.
TWO = [
    (0, 0, 60, 100, 160, False),
    (1, 60, 150, 300, 390, True),
    (0, 150, 180, 120, 150, False),
    (1, 180, 200, 10, 30, False),
]
LONG = 15  # Frames of each cut in the tests with many cuts.
WATCH = float(os.environ.get("VERIFY_WATCH_SECONDS", "30"))  # How long to look on after a build.
CUT_OFF_AFTER = 50  # The connection is cut when this one of 100 cuts is put down.
CLIP_FIELDS = ("start_frame", "end_frame", "source_in_frame", "source_out_frame", "disabled")


class Stop(Exception):
    """The check cannot go on."""


class Report:
    def __init__(self) -> None:
        self.failed = 0
        self.open = 0  # Neither passed nor failed.

    def check(self, label: str, good: bool, found: Any = "") -> None:
        self.failed += not good
        print(f"  [{'合格' if good else '不合格'}] {label}" + ("" if good else f"\n           実際: {found}"))

    def leave_open(self, mark: str, text: str) -> None:
        self.open += 1
        print(f"  [{mark}] {text}")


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


async def call(session: ClientSession | Client, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
    result = await session.call_tool(name, arguments or {})
    if result.is_error or not isinstance(result.structured_content, dict):
        raise Stop(f"{name} がエラーを返しました: {result.content}")
    return result.structured_content


async def connected(session: ClientSession | Client) -> dict[str, Any]:
    status: dict[str, Any] = {}
    ends = time.monotonic() + 120
    waiting = False
    while time.monotonic() < ends:
        status = await call(session, "premiere_get_status")
        if status.get("connected"):
            print(f"Premiere {status['premiere_version']} / {status['os']} / プロジェクト: {status['project_name']}")
            print(f"パネルの版: {status['plugin_version']} / サーバーの版: {__version__}\n")
            if status["plugin_version"] != __version__:
                raise Stop(
                    "パネルとサーバーの版が違うため、正しく確かめられません。何も作っていません。"
                    "手順書の「パネルを新しくする」のとおりに入れ直してから、もう一度実行してください。"
                )
            if not status["project_name"]:
                raise Stop("Premiere でプロジェクトを開いてから、もう一度実行してください。")
            return status
        if not waiting:
            waiting = True
            print("Premiere のパネルがつながるのを待っています（最大 2 分）…")
        await asyncio.sleep(1)
    raise Stop(f"パネルとつながりませんでした。{status.get('error') or status.get('hint')}")


async def all_media(session: ClientSession | Client) -> list[dict[str, Any]]:
    media: list[dict[str, Any]] = []
    while True:
        page = await call(session, "premiere_list_media", {"offset": len(media), "limit": 100})
        if not page["ok"]:
            raise Stop(f"素材の一覧を取れません: {page['error']}")
        media += page["media"]
        if not page["media"] or len(media) >= page["total"]:
            return media


def usable_media(media: list[dict[str, Any]]) -> list[dict[str, Any]]:
    usable = [
        entry
        for entry in media
        if entry["fps"] == FPS and isinstance(entry["duration_frames"], int) and entry["duration_frames"] >= 390
    ]
    if not usable:
        raise Stop("29.97fps で 390 フレーム（約 13 秒）以上の素材が、プロジェクトにありません。")
    return usable


def show_choices(usable: list[dict[str, Any]]) -> None:
    for number, entry in enumerate(usable, 1):
        print(
            f"  {number}: {entry['name']}  ({entry['duration_frames']} フレーム, {entry['timecode_mode']}, "
            f"音声 {entry['audio']['channels']})"
        )


def choose(media: list[dict[str, Any]]) -> dict[str, Any]:
    usable = usable_media(media)
    if len(usable) == 1:
        return usable[0]
    show_choices(usable)
    return ask(usable, "テストに使う素材の番号")


def ask(usable: list[dict[str, Any]], what: str) -> dict[str, Any]:
    answer = input(f"{what}を入れて Enter を押してください: ").strip()
    if not (answer.isascii() and answer.isdigit() and 1 <= int(answer) <= len(usable)):
        raise Stop("番号が正しくありません。")
    return usable[int(answer) - 1]


def save(name: str, content: dict[str, Any]) -> None:
    (ROOT / name).write_text(json.dumps(content, ensure_ascii=False, indent=2), encoding="utf-8")


def show_failed_build(answer: dict[str, Any], step: str = "build") -> None:
    print(f"  [不合格] 配置\n           理由: {answer['error']}")
    for difference in answer.get("differences", []):
        print(f"           {difference}")
    remains = answer.get("remains")
    if remains:
        sequence = remains.get("sequence") or {}
        print(f"           止まった所: {remains.get('step')} / 残ったシーケンス: {sequence.get('name') or 'なし'}")
    if answer.get("uncertain"):
        print("           途中で切れたため、シーケンスが残っているかもしれません。Premiere で確かめてください。")
    print(f"\n詳しい内容は verify_{step}.json にあります。別の方法では作り直していません。")


async def watch(session: ClientSession | Client, report: Report) -> None:
    """Premiere has crashed about a second after a build that was fine. A result alone does not show that."""
    print(f"  終わった後の様子を {WATCH:g} 秒見ています。Premiere を操作しないでください…")
    ends = time.monotonic() + WATCH
    while True:
        status = await call(session, "premiere_get_status")
        if not status.get("connected") or time.monotonic() >= ends:
            break
        await asyncio.sleep(min(2.0, WATCH))
    report.check(
        "終わった後も Premiere が動いている",
        bool(status.get("connected")),
        "パネルとの接続が切れました。Premiere が落ちていないか確かめてください。",
    )


def show_unconfirmed(report: Report, answer: dict[str, Any]) -> None:
    for note in answer.get("unconfirmed", []):
        report.leave_open("未確認", note)


def never_began(answer: dict[str, Any]) -> bool:
    """Nothing was created, so there was nothing that could be cut off or switched away from."""
    if answer.get("changed") is not False:
        return False
    print(f"  [未検証] 配置が始まる前に止まりました。何も作っていません。\n           理由: {answer['error']}")
    print("           理由を確かめてから、もう一度実行してください。")
    return True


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
    show_unconfirmed(report, answer)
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
        report.leave_open(
            "未検証", "既存シーケンスが変わらないこと（シーケンスを 1 本開いてから実行すると確認できます）"
        )
    await watch(session, report)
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


def new_request(label: str, cuts: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "request_id": f"verify-{uuid.uuid4().hex}",
        "sequence_name": f"UnCheval{label}_{datetime.now():%Y%m%d_%H%M%S}",
        "cuts": cuts,
    }


def many_cuts(source: dict[str, Any], count: int, whole: bool = False) -> list[dict[str, Any]]:
    """Short cuts from all over the first 390 frames, or the whole source; every tenth one is disabled."""
    if whole:  # Evenly spread from the first frame to the last one, but not in the order of time.
        last = source["duration_frames"] - LONG
        starts = [(index * 37 % count) * last // max(count - 1, 1) for index in range(count)]
    else:
        starts = [(index * 37) % 360 for index in range(count)]
    return [
        {"media_id": source["media_id"], "in_frame": start, "out_frame": start + LONG, "disabled": index % 10 == 9}
        for index, start in enumerate(starts)
    ]


async def two(session: ClientSession) -> int:
    report = Report()
    await connected(session)
    usable = usable_media(await all_media(session))
    if len(usable) < 2:
        raise Stop("29.97fps で 390 フレーム以上の素材を、プロジェクトに 2 つ入れてください。")
    show_choices(usable)
    sources = [ask(usable, f"{number} 本目の素材の番号") for number in (1, 2)]
    if sources[0]["media_id"] == sources[1]["media_id"]:
        raise Stop("違う素材を 2 つ選んでください。")
    request = new_request(
        "2素材テスト",
        [
            {"media_id": sources[which]["media_id"], "in_frame": start, "out_frame": end, "disabled": disabled}
            for which, _, _, start, end, disabled in TWO
        ],
    )
    print(f"\nシーケンス「{request['sequence_name']}」を作っています。終わるまで Premiere を操作しないでください…")
    answer = await call(session, "premiere_build_sequence", request)
    save("verify_two.json", {"sources": sources, "request": request, "answer": answer})
    if not answer["ok"]:
        show_failed_build(answer, "two")
        return 1
    read = await call(session, "premiere_read_sequence", {"sequence_id": answer["sequence"]["sequence_id"]})
    if not read["ok"]:
        raise Stop(f"読み戻せません: {read['error']}")
    save("verify_two.json", {"sources": sources, "request": request, "answer": answer, "read": read})
    ids = [source["media_id"] for source in sources]

    def found(track: str) -> list[tuple[Any, ...]]:
        clips = [clip for clip in read["clips"] if clip["track"] == track]
        return [(ids.index(c["media_id"]), *(c[key] for key in CLIP_FIELDS)) for c in clips if c["media_id"] in ids]

    print("\n読み戻した結果")
    report.check("映像 4 カットの素材・位置・区間・無効状態（V1）", found("V1") == TWO, found("V1"))
    report.check("総尺 200 フレーム", read["total_frames"] == 200, read["total_frames"])
    tracks = sorted({clip["track"] for clip in read["clips"] if clip["track"].startswith("A")})
    for which in range(len(sources)):
        mine = [track for track in tracks if any(row[0] == which for row in found(track))]
        if not mine:  # The build would have failed if the file said that it has audio. See show_unconfirmed.
            continue
        rows_wanted = [row for row in TWO if row[0] == which]
        good = all([row for row in found(track) if row[0] == which] == rows_wanted for track in mine)
        report.check(f"{which + 1} 本目の音声の位置・区間・無効状態（{len(mine)} 本）", good, [found(t) for t in mine])
    show_unconfirmed(report, answer)
    await watch(session, report)
    return finish(report, "Premiere で開き、2 つの素材の音がそれぞれ正しく鳴るかも確かめてください。")


def show_work(answer: dict[str, Any]) -> None:
    """What the panel worked out before it made anything; a refused build has it in the details."""
    work = answer.get("work") or answer.get("details") or {}
    if "estimated_clips" in work:
        print(
            f"  受け取るクリップの見積もり: {work['estimated_clips']} 個（上限 {work['limit']} 個）"
            f" / 分割数: {work['batches']}"
        )


async def many(session: ClientSession, count: int, whole: bool) -> int:
    report = Report()
    await connected(session)
    source = choose(await all_media(session))
    request = new_request(f"{count}カット{'全体' if whole else ''}テスト", many_cuts(source, count, whole))
    place = f"素材全体（{source['duration_frames']} フレーム）" if whole else "素材の先頭 390 フレーム"
    print(f"{place}から取った {count} カットを並べています。終わるまで Premiere を操作しないでください…")
    began = time.monotonic()
    answer = await call(session, "premiere_build_sequence", request)
    seconds = time.monotonic() - began
    step = f"many_{count}{'_whole' if whole else ''}"
    save(f"verify_{step}.json", {"seconds": seconds, "request": request, "answer": answer})
    show_work(answer)
    if never_began(answer):
        return 1
    if not answer["ok"]:
        show_failed_build(answer, step)
        print(f"止まるまでの時間: {seconds:.1f} 秒")
        return 1
    done = answer["sequence"]
    report.check(f"映像 {count} カット", done["video_clips"] == count, done["video_clips"])
    report.check(f"総尺 {count * LONG} フレーム", done["total_frames"] == count * LONG, done["total_frames"])
    show_unconfirmed(report, answer)
    print(f"  所要時間（配置と照合）: {seconds:.1f} 秒（1 カットあたり {seconds / count:.2f} 秒）")
    await watch(session, report)
    return finish(report, "所要時間を結果表に書いてください。")


async def cutoff() -> int:
    """A build takes less than a second, too short to press a button in time. So here the server runs inside this
    program, which breaks the connection itself at a chosen cut. The panel and Premiere do not know that it is a test.
    """
    report = Report()
    cut_off: list[str] = []

    def watcher(event: str, data: dict[str, Any]) -> None:
        if event == "progress" and not cut_off and str(data["step"]).startswith(f"カット {CUT_OFF_AFTER}:"):
            cut_off.append(data["step"])
            bridge._panel.socket.transport.abort()  # Like a broken line: no goodbye to the panel.

    bridge = Bridge(load_settings(), watcher=watcher)
    async with Client(create_server(bridge)) as session:
        try:
            await connected(session)
            request = new_request("切断テスト", many_cuts(choose(await all_media(session)), 100))
        except Stop as exc:
            print(f"\n中止: {exc}")
            return 1
        print("100 カットを並べ、途中で接続を切ります。終わるまで Premiere を操作しないでください…")
        lost = await call(session, "premiere_build_sequence", request)
        if never_began(lost):
            return 1
        if lost["ok"] or not cut_off:
            save("verify_cutoff.json", {"request": request, "lost": lost})
            print(
                f"  [未検証] 接続を切る前に終わりました。もう一度実行してください。\n           {lost.get('error', '')}"
            )
            return 1
        print(f"  接続を切った所: {cut_off[0]}")
        report.check("切れたときに「不明」と返す", bool(lost.get("uncertain")) and "changed" not in lost, lost)
        print("  つながり直して、配置が終わるのを待っています…")
        again = await resend(session, request)
        report.check("同じ request_id の再送で、最初の結果が返る", bool(again["ok"] and again.get("replayed")), again)

    async with Client(create_server(Bridge(load_settings()))) as session:  # A server that knows nothing about it.
        fresh = await resend(session, request)
        save(
            "verify_cutoff.json", {"cut_off": cut_off, "request": request, "lost": lost, "again": again, "fresh": fresh}
        )
        same = fresh.get("sequence", {}).get("sequence_id") == again.get("sequence", {}).get("sequence_id")
        report.check(
            "サーバーを起動し直した後の再送でも、最初の結果が返る",
            bool(fresh["ok"] and fresh.get("replayed") and same),
            fresh,
        )
        read = await call(session, "premiere_read_sequence", {"sequence_name": request["sequence_name"]})
        report.check("同じ名前のシーケンスが 1 本だけある", read["ok"], read.get("error"))
        await watch(session, report)
    show_unconfirmed(report, again)
    return finish(report, "Premiere で、作られたシーケンスが 1 本だけであることも見てください。")


async def resend(session: Client, request: dict[str, Any]) -> dict[str, Any]:
    """The same request again, until the panel is back and Premiere has finished."""
    ends = time.monotonic() + 120
    while True:
        answer = await call(session, "premiere_build_sequence", request)
        waiting = answer.get("code") in ("still_running", "not_connected", "connection_lost")
        if not waiting or time.monotonic() >= ends:
            return answer
        await asyncio.sleep(0.5)


async def switch(session: ClientSession) -> int:
    report = Report()
    status = await connected(session)
    request = new_request("切り替えテスト", many_cuts(choose(await all_media(session)), 100))
    print("100 カットを並べ始めました。\n★ いますぐ、Premiere でもう 1 つのプロジェクトに切り替えてください。")
    answer = await call(session, "premiere_build_sequence", request)
    save("verify_switch.json", {"status": status, "request": request, "answer": answer})
    if answer["ok"]:
        print("  [未検証] 切り替わる前に、配置が終わりました。もう一度実行し、早めに切り替えてください。")
        return 1
    if never_began(answer):
        return 1
    report.check("切り替わったことを理由に止まる", answer.get("code") == "project_changed", answer["error"])
    remains = answer.get("remains") or {}
    name = (remains.get("sequence") or {}).get("name")
    report.check("残ったシーケンスの名前を返す", name == request["sequence_name"], remains)
    print(f"  終わっていたカット: {len(remains.get('completed_cuts') or [])} / 100")
    other = await call(session, "premiere_read_sequence", {"sequence_name": request["sequence_name"]})
    report.check(
        "切り替えた先のプロジェクトには作っていない", other.get("code") == "sequence_not_found", other.get("error")
    )
    await watch(session, report)
    return finish(report, "元のプロジェクトに戻り、作りかけのシーケンスを確かめてから、手で消してください。")


def finish(report: Report, next_step: str) -> int:
    if report.failed:
        print(f"\n不合格の項目が {report.failed} 件あります。この画面の内容を、そのまま記録してください。")
        return 1
    if report.open:
        print(f"\n不合格はありませんが、確かめられていない項目が {report.open} 件あります。")
        print("その項目は、合格にしないでください。")
        print(next_step)
        return 1
    print(f"\nこの段階の項目は、すべて合格です。{next_step}")
    return 0


async def main(step: str, count: int, whole: bool) -> int:
    if step == "cutoff":
        return await cutoff()
    server = StdioServerParameters(
        command=sys.executable, args=["-m", "uncheval_premiere_mcp_server"], env=dict(os.environ)
    )
    async with stdio_client(server) as streams, ClientSession(*streams) as session:
        await session.initialize()
        try:
            if step == "many":
                return await many(session, count, whole)
            steps = {"build": build, "reopen": reopen, "two": two, "switch": switch}
            return await steps[step](session)
        except Stop as exc:
            print(f"\n中止: {exc}")
            return 1


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(errors="replace")  # A Windows console may lack a character of a file name.
    parser = argparse.ArgumentParser(description="Premiere の実機で固定テストを行います。")
    parser.add_argument("step", choices=("build", "reopen", "two", "many", "cutoff", "switch"))
    parser.add_argument("count", nargs="?", type=int, default=50, choices=range(1, 501), metavar="カット数")
    parser.add_argument("--whole", action="store_true", help="many で、素材の先頭だけでなく全体からカットを取る")
    options = parser.parse_args()
    if options.whole and options.step != "many":
        parser.error("--whole は many と一緒に使います。")
    raise SystemExit(asyncio.run(main(options.step, options.count, options.whole)))
