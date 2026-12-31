"""What a source file says about itself in XMP (Adobe's Dynamic Media namespace).

Premiere's 25.6 API has no call for the frame size, drop frame or audio format of a source. XMP is where Adobe
documents them, but not every file has it, so every value here can be missing.
"""

from __future__ import annotations

import math
import re
import xml.etree.ElementTree as ElementTree
from typing import Any

DM = "{http://ns.adobe.com/xmp/1.0/DynamicMedia/}"
DIMENSIONS = "{http://ns.adobe.com/xap/1.0/sType/Dimensions#}"
RDF = "{http://www.w3.org/1999/02/22-rdf-syntax-ns#}"

TIMECODE_MODES = {
    "2997DropTimecode": "DF",
    "5994DropTimecode": "DF",
    "2997NonDropTimecode": "NDF",
    "5994NonDropTimecode": "NDF",
    "24Timecode": "NDF",
    "25Timecode": "NDF",
    "30Timecode": "NDF",
    "50Timecode": "NDF",
    "60Timecode": "NDF",
    "23976Timecode": "NDF",
}


def read_xmp(text: str | None) -> dict[str, Any]:
    """Return width, height, timecode_mode, start_timecode, audio_sample_rate and audio_channels, where present."""
    # The text comes from media files. Refusing declarations keeps entity expansion out of the XML parser.
    if not text or "<!DOCTYPE" in text or "<!ENTITY" in text:
        return {}
    start, end = text.find("<x:xmpmeta"), text.rfind("</x:xmpmeta>")
    if start >= 0 and end > start:
        text = text[start : end + len("</x:xmpmeta>")]
    try:
        root = ElementTree.fromstring(text.strip().lstrip("\ufeff"))
    except (ElementTree.ParseError, ValueError):
        return {}
    rdf = root if root.tag == RDF + "RDF" else root.find(RDF + "RDF")
    if rdf is None:
        return {}
    # Only the file's own description: ingredients and history nested below it describe other files.
    own = rdf.findall(RDF + "Description")
    found: dict[str, Any] = {}

    size = _structure(own, DM + "videoFrameSize")
    if size is not None:
        width, height = (_whole(_value([size], DIMENSIONS + side)) for side in ("w", "h"))
        if width and height:
            found.update(width=width, height=height)
    # altTimecode is what a person has set; Adobe says it takes the place of startTimecode.
    for name in ("altTimecode", "startTimecode"):
        timecode = _structure(own, DM + name)
        mode = TIMECODE_MODES.get(_value([timecode], DM + "timeFormat") or "") if timecode is not None else None
        if mode:
            found["timecode_mode"] = mode
            value = _value([timecode], DM + "timeValue") or ""
            if re.fullmatch(r"\d\d[:;]\d\d[:;]\d\d[:;]\d\d", value):
                found["start_timecode"] = value.replace(";", ":")[:8] + (";" if mode == "DF" else ":") + value[-2:]
            break
    rate = _whole(_value(own, DM + "audioSampleRate"))
    if rate:
        found["audio_sample_rate"] = rate
    channels = _value(own, DM + "audioChannelType")
    if channels:
        found["audio_channels"] = channels
    return found


def _value(nodes: list[Any], name: str) -> str | None:
    """A simple property is written either as an attribute or as a child element."""
    for node in nodes:
        text = node.get(name)
        if text is None:
            child = node.find(name)
            text = child.text if child is not None else None
        if text and text.strip():
            return text.strip()
    return None


def _structure(nodes: list[Any], name: str) -> Any:
    """A structure holds its fields itself, or in an rdf:Description inside it."""
    for node in nodes:
        child = node.find(name)
        if child is not None:
            inner = child.find(RDF + "Description")
            return child if inner is None else inner
    return None


def _whole(text: str | None) -> int | None:
    try:
        number = float(text or "")
    except ValueError:
        return None
    return int(number) if math.isfinite(number) and number > 0 and number == int(number) else None
