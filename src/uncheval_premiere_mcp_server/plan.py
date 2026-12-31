"""Check a cut list and turn it into exact positions, before anything is sent to Premiere."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from fractions import Fraction
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr

from uncheval_premiere_mcp_server.timebase import describe_rate, frames_to_ticks, rate_from_reported, ticks_per_frame
from uncheval_premiere_mcp_server.xmp import read_xmp

MAX_CUTS = 500


def cuts_schema() -> dict[str, Any]:
    """The JSON schema of a cut list, written out. Not every MCP client can follow a "$ref"."""
    return {"type": "array", "minItems": 1, "maxItems": MAX_CUTS, "items": Cut.model_json_schema()}


class PlanError(ValueError):
    """The request cannot be carried out as written. Premiere has not been touched."""


class Cut(BaseModel):
    """One cut. The section is [in_frame, out_frame): out_frame itself is not included."""

    model_config = ConfigDict(extra="forbid")

    media_id: StrictStr = Field(min_length=1, description="ID from premiere_list_media.")
    in_frame: StrictInt = Field(ge=0, description="First frame, counted from the start of the source (0-based).")
    out_frame: StrictInt = Field(gt=0, description="Frame after the last one.")
    disabled: StrictBool = Field(default=False, description="Place the cut but disable its video and audio.")
    marker_name: StrictStr | None = Field(default=None, description="Name of a sequence marker at the cut's start.")
    marker_comment: StrictStr | None = Field(default=None, description="Comment of that marker.")


@dataclass(frozen=True)
class Placed:
    index: int
    cut: Cut
    start_frame: int
    end_frame: int


@dataclass(frozen=True)
class Plan:
    request_id: str
    name: str
    rate: Fraction
    cuts: tuple[Placed, ...]
    project_id: str | None
    fingerprint: str
    media_names: dict[str, str]
    with_audio: frozenset[str]  # Sources whose file says it has audio. For the others it is not known.

    @property
    def total_frames(self) -> int:
        return self.cuts[-1].end_frame

    def to_wire(self) -> dict[str, Any]:
        def ticks(frames: int) -> str:
            return str(frames_to_ticks(frames, self.rate))

        return {
            "request_id": self.request_id,
            "fingerprint": self.fingerprint,
            "project_id": self.project_id,
            "name": self.name,
            "ticks_per_frame": str(ticks_per_frame(self.rate)),
            "with_audio": sorted(self.with_audio),
            "cuts": [
                {
                    "index": placed.index,
                    "media_id": placed.cut.media_id,
                    "start": ticks(placed.start_frame),
                    "end": ticks(placed.end_frame),
                    "in": ticks(placed.cut.in_frame),
                    "out": ticks(placed.cut.out_frame),
                    "disabled": placed.cut.disabled,
                    "marker": marker_of(placed.cut),
                }
                for placed in self.cuts
            ],
        }


def marker_of(cut: Cut) -> dict[str, str] | None:
    if cut.marker_name is None and cut.marker_comment is None:
        return None
    return {"name": cut.marker_name or "", "comment": cut.marker_comment or ""}


def check_request(request_id: str, name: str, cuts: list[Cut]) -> None:
    if not re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", request_id):
        raise PlanError("request_id must be 1 to 128 letters, digits or . _ : - characters.")
    if not name or name != name.strip() or len(name) > 255 or any(ord(c) < 32 or ord(c) == 127 for c in name):
        raise PlanError("sequence_name must be 1 to 255 characters, without line breaks or spaces at either end.")
    if not 1 <= len(cuts) <= MAX_CUTS:
        raise PlanError(f"cuts must hold 1 to {MAX_CUTS} cuts.")
    for index, cut in enumerate(cuts):
        if cut.out_frame <= cut.in_frame:
            raise PlanError(
                f"Cut {index + 1}: out_frame ({cut.out_frame}) must be larger than in_frame ({cut.in_frame})."
            )


def fingerprint(name: str, cuts: list[Cut], project_id: str | None) -> str:
    content = [name, project_id, [cut.model_dump() for cut in cuts]]
    return hashlib.sha256(json.dumps(content, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def make_plan(request_id: str, name: str, cuts: list[Cut], project_id: str | None, media: list[dict[str, Any]]) -> Plan:
    """`media` is the panel's answer to list_media for the IDs in the cuts."""
    check_request(request_id, name, cuts)
    by_id = {entry["id"]: entry for entry in media}
    rates: dict[str, Fraction] = {}
    for index, cut in enumerate(cuts):
        entry = by_id.get(cut.media_id)
        if entry is None:
            raise PlanError(f"Cut {index + 1}: no media with the ID '{cut.media_id}' in the open project.")
        if entry.get("offline"):
            raise PlanError(f"Cut {index + 1}: '{entry['name']}' is offline.")
        rate = rate_from_reported(entry.get("reported_fps"))
        if rate is None:
            raise PlanError(
                f"Cut {index + 1}: the frame rate of '{entry['name']}' is not known "
                f"(Premiere says {entry.get('reported_fps')!r})."
            )
        rates[cut.media_id] = rate
        duration = entry.get("duration_ticks")
        if duration is not None and frames_to_ticks(cut.out_frame, rate) > int(duration):
            raise PlanError(
                f"Cut {index + 1}: out_frame {cut.out_frame} is behind the end of '{entry['name']}' "
                f"({int(duration) // ticks_per_frame(rate)} frames)."
            )
    if len(set(rates.values())) != 1:
        names = ", ".join(sorted(describe_rate(rate) for rate in set(rates.values())))
        raise PlanError(f"All media must have the same frame rate in this version (found: {names} fps).")

    placed: list[Placed] = []
    position = 0
    for index, cut in enumerate(cuts):
        end = position + cut.out_frame - cut.in_frame
        placed.append(Placed(index, cut, position, end))
        position = end
    return Plan(
        request_id,
        name,
        rates[cuts[0].media_id],
        tuple(placed),
        project_id,
        fingerprint(name, cuts, project_id),
        media_names={media_id: str(by_id[media_id].get("name")) for media_id in rates},
        with_audio=frozenset(media_id for media_id in rates if _has_audio(by_id[media_id])),
    )


def _has_audio(entry: dict[str, Any]) -> bool:
    """True if the file's XMP describes audio. False means "not known", not "silent"."""
    return not {"audio_sample_rate", "audio_channels"}.isdisjoint(read_xmp(entry.get("xmp")))
