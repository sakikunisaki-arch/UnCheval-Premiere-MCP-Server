"""Turn what the panel reads from Premiere into answers, and compare it with a plan."""

from __future__ import annotations

import unicodedata
from fractions import Fraction
from typing import Any

from uncheval_premiere_mcp_server.plan import Plan, marker_of
from uncheval_premiere_mcp_server.timebase import (
    DROP_FRAME_RATES,
    TICKS_PER_SECOND,
    describe_rate,
    frames_to_ticks,
    frames_to_timecode,
    rate_from_reported,
    rate_from_ticks_per_frame,
    ticks_per_frame,
    ticks_to_frames,
)
from uncheval_premiere_mcp_server.xmp import read_xmp

UNAVAILABLE = "取得不可"
NOT_SET = "未設定"
# What Premiere 26.5.4 returns for a source without In/Out points. Seen on a real host; Adobe does not document it.
NOT_SET_TICKS = -400_000 * TICKS_PER_SECOND
AUDIO_SLACK = TICKS_PER_SECOND // 32000  # One audio sample; the panel uses the same limit.


def _or_unavailable(value: Any) -> Any:
    return UNAVAILABLE if value is None or value == "" else value


def _start_timecode(entry: dict[str, Any], rate: Fraction | None, mode: str | None, xmp: dict[str, Any]) -> str | None:
    if entry.get("start_ticks") is None or rate is None or mode is None:
        return xmp.get("start_timecode")
    frames = ticks_to_frames(int(entry["start_ticks"]), rate)
    if frames is None or frames < 0:
        return xmp.get("start_timecode")
    return frames_to_timecode(frames, rate, mode == "DF")


def describe_media(entry: dict[str, Any]) -> dict[str, Any]:
    xmp = read_xmp(entry.get("xmp"))
    rate = rate_from_reported(entry.get("reported_fps"))
    mode = xmp.get("timecode_mode")
    if rate is not None and rate not in DROP_FRAME_RATES:
        mode = "NDF"  # Drop frame is defined only for 29.97 and 59.94.
    duration = None
    if rate is not None and entry.get("duration_ticks") is not None:
        duration = int(entry["duration_ticks"]) // ticks_per_frame(rate)
    size = f"{xmp['width']}x{xmp['height']}" if "width" in xmp else None
    return {
        "media_id": entry["id"],
        "name": entry["name"],
        "bin": entry.get("bin", "/"),
        "path": _or_unavailable(entry.get("path")),
        "offline": _or_unavailable(entry.get("offline")),
        "fps": _or_unavailable(describe_rate(rate) if rate else None),
        "timecode_mode": _or_unavailable(mode),
        "resolution": _or_unavailable(size),
        "start_timecode": _or_unavailable(_start_timecode(entry, rate, mode, xmp)),
        "duration_frames": _or_unavailable(duration),
        "audio": {
            "sample_rate": _or_unavailable(xmp.get("audio_sample_rate")),
            "channels": _or_unavailable(xmp.get("audio_channels")),
        },
        "source_in_out": describe_marks(entry.get("source_marks"), rate),
    }


def describe_marks(marks: dict[str, Any] | None, rate: Fraction | None) -> dict[str, Any]:
    """The In/Out points of the source itself in frames, or in ticks where they do not fall on a frame."""

    def one(ticks: int) -> dict[str, Any] | int | str:
        if ticks == NOT_SET_TICKS:
            return NOT_SET
        frame = ticks_to_frames(ticks, rate) if rate else None
        return {"ticks": str(ticks)} if frame is None else frame

    answer: dict[str, Any] = {}
    for kind in ("video", "audio"):
        mark = (marks or {}).get(kind)
        if not mark:
            answer[kind] = UNAVAILABLE
        elif {int(mark["in"]), int(mark["out"])} == {NOT_SET_TICKS}:
            answer[kind] = NOT_SET
        else:
            answer[kind] = {"in_frame": one(int(mark["in"])), "out_frame": one(int(mark["out"]))}
    return answer


def describe_sequence(answer: dict[str, Any]) -> dict[str, Any]:
    sequence = answer["sequence"]
    rate = rate_from_ticks_per_frame(int(sequence["ticks_per_frame"]))
    if rate is None:
        raise ValueError("Premiere reported a sequence without a frame rate.")
    media = {entry["id"]: entry for entry in answer.get("media", [])}
    mode = sequence.get("timecode_mode")

    def frame(ticks: str, of: Fraction | None = rate, slack: int = 0) -> int | None:
        if of is None:
            return None
        nearest = (int(ticks) + ticks_per_frame(of) // 2) // ticks_per_frame(of)
        return nearest if abs(int(ticks) - frames_to_ticks(nearest, of)) <= slack else None

    clips = []
    for clip in sequence["clips"]:
        source = media.get(clip["media_id"])
        source_rate = rate_from_reported(source.get("reported_fps")) if source else None
        slack = AUDIO_SLACK if clip["kind"] == "audio" else 0
        described = {
            "track": f"{'V' if clip['kind'] == 'video' else 'A'}{clip['track'] + 1}",
            "name": clip["name"],
            "media_id": clip["media_id"],
            "start_frame": frame(clip["start"], slack=slack),
            "end_frame": frame(clip["end"], slack=slack),
            "source_in_frame": frame(clip["in"], source_rate, slack),
            "source_out_frame": frame(clip["out"], source_rate, slack),
            "disabled": clip["disabled"],
        }
        if None in described.values():  # Not on a frame: only the ticks tell where it is.
            described["ticks"] = {key: clip[key] for key in ("start", "end", "in", "out")}
        clips.append(described)
    zero = ticks_to_frames(int(sequence["zero_point"]), rate)
    return {
        "project": answer["project"],
        "sequence_id": sequence["id"],
        "sequence_name": sequence["name"],
        "fps": describe_rate(rate),
        "timecode_mode": _or_unavailable(mode),
        "start_timecode": _or_unavailable(
            frames_to_timecode(zero, rate, mode == "DF") if zero is not None and zero >= 0 and mode else None
        ),
        "total_frames": frame(sequence["end"], slack=AUDIO_SLACK),
        "video_tracks": sequence["video_tracks"],
        "audio_tracks": sequence["audio_tracks"],
        "clips": clips,
        "markers": [
            {
                "frame": frame(marker["start"]),
                "name": marker["name"],
                "comment": marker["comment"],
                "type": marker["type"],
                "duration_frames": frame(marker["duration"]),
            }
            for marker in sequence["markers"]
        ],
        "media": [
            {
                "media_id": entry["id"],
                "name": entry["name"],
                "source_in_out": describe_marks(
                    entry.get("source_marks"), rate_from_reported(entry.get("reported_fps"))
                ),
            }
            for entry in answer.get("media", [])
        ],
    }


def summarize(described: dict[str, Any]) -> dict[str, Any]:
    """The same without the clips one by one. A long list would fill the context of a local model."""
    kept = ("sequence_id", "sequence_name", "fps", "timecode_mode", "total_frames")
    return {key: described[key] for key in kept} | {
        "video_clips": sum(clip["track"].startswith("V") for clip in described["clips"]),
        "audio_clips": sum(clip["track"].startswith("A") for clip in described["clips"]),
        "disabled_clips": sum(clip["disabled"] for clip in described["clips"]),
        "markers": len(described["markers"]),
    }


def differences(plan: Plan, answer: dict[str, Any]) -> list[str]:
    """Compare Premiere's own ticks with the plan. An empty list means that everything is as asked."""
    sequence = answer["sequence"]
    found: list[str] = []
    expected_ticks = ticks_per_frame(plan.rate)
    if int(sequence["ticks_per_frame"]) != expected_ticks:
        return [f"frame rate: expected {expected_ticks} ticks per frame, found {sequence['ticks_per_frame']}"]
    total = frames_to_ticks(plan.total_frames, plan.rate)
    if abs(int(sequence["end"]) - total) > AUDIO_SLACK:
        found.append(
            f"total length: expected {total} ticks ({plan.total_frames} frames), found {sequence['end']} ticks"
        )

    # Premiere keeps the clips of a track in a list. If its order is not that of time, Premiere itself goes wrong with
    # the sequence (its end, at least), although every clip is in the right place.
    places: dict[str, list[int]] = {}
    for clip in sequence["clips"]:
        track = f"{'V' if clip['kind'] == 'video' else 'A'}{clip['track'] + 1}"
        places.setdefault(track, []).append(int(clip["start"]))
    mixed = [track for track, starts in places.items() if starts != sorted(starts)]
    if mixed:
        found.append(f"{', '.join(mixed)}: Premiere does not keep the clips in the order of time")

    video = sorted((c for c in sequence["clips"] if c["kind"] == "video"), key=lambda c: (int(c["start"]), c["track"]))
    audio = [c for c in sequence["clips"] if c["kind"] == "audio"]
    if len(video) != len(plan.cuts):
        found.append(f"video clips: expected {len(plan.cuts)}, found {len(video)}")
    matched: set[int] = set()
    audio_per_media: dict[str, int] = {}
    for placed in plan.cuts:
        label = f"cut {placed.index + 1}"
        want = {
            "start": frames_to_ticks(placed.start_frame, plan.rate),
            "end": frames_to_ticks(placed.end_frame, plan.rate),
            "in": frames_to_ticks(placed.cut.in_frame, plan.rate),
            "out": frames_to_ticks(placed.cut.out_frame, plan.rate),
        }
        if placed.index < len(video):
            found += _clip_differences(f"{label} video", video[placed.index], want, placed.cut, 0)
        mine = [(i, c) for i, c in enumerate(audio) if abs(int(c["start"]) - want["start"]) <= AUDIO_SLACK]
        for i, clip in mine:
            matched.add(i)
            found += _clip_differences(f"{label} audio A{clip['track'] + 1}", clip, want, placed.cut, AUDIO_SLACK)
        # How many audio clips a source brings is not known beforehand, but it cannot vary between its cuts, and it
        # cannot be none if the file says that it has audio.
        first = audio_per_media.setdefault(placed.cut.media_id, len(mine))
        if not mine and placed.cut.media_id in plan.with_audio:
            found.append(f"{label}: the source has audio, but no audio clip was placed")
        elif first != len(mine):
            found.append(f"{label}: expected {first} audio clips like the first cut of this source, found {len(mine)}")
    if len(matched) != len(audio):
        found.append(f"audio clips that belong to no cut: {len(audio) - len(matched)}")

    want_markers = sorted(
        (frames_to_ticks(p.start_frame, plan.rate), _text(m["name"]), _text(m["comment"]))
        for p in plan.cuts
        if (m := marker_of(p.cut))
    )
    have_markers = sorted((int(m["start"]), _text(m["name"]), _text(m["comment"])) for m in sequence["markers"])
    if want_markers != have_markers:
        found.append(f"markers: expected {want_markers}, found {have_markers}")
    return found


def unconfirmed(plan: Plan, answer: dict[str, Any]) -> list[str]:
    """What the comparison could not tell: a source without audio clips, and no word on whether it has audio."""
    heard = {clip["media_id"] for clip in answer["sequence"]["clips"] if clip["kind"] == "audio"}
    return [
        f"音声は未確認: 素材「{name}」は音声の有無が{UNAVAILABLE}で、音声クリップは 0 本でした。"
        for media_id, name in plan.media_names.items()
        if media_id not in heard and media_id not in plan.with_audio
    ]


def _text(value: str) -> str:
    return unicodedata.normalize("NFC", value)


def _clip_differences(label: str, clip: dict[str, Any], want: dict[str, int], cut: Any, slack: int) -> list[str]:
    found = [
        f"{label}: {key} expected {ticks} ticks, found {clip[key]}"
        for key, ticks in want.items()
        if abs(int(clip[key]) - ticks) > slack
    ]
    if clip["disabled"] != cut.disabled:
        found.append(f"{label}: disabled expected {cut.disabled}, found {clip['disabled']}")
    if clip["media_id"] != cut.media_id:
        found.append(f"{label}: a different source was placed")
    return found
