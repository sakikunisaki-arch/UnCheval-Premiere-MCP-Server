"""Frames, ticks and timecode in whole numbers only.

Premiere counts 254016000000 ticks per second, which every supported frame rate divides exactly.
"""

from __future__ import annotations

from fractions import Fraction

TICKS_PER_SECOND = 254_016_000_000

KNOWN_RATES = tuple(
    Fraction(*rate)
    for rate in (
        (24000, 1001),
        (24, 1),
        (25, 1),
        (30000, 1001),
        (30, 1),
        (48000, 1001),
        (48, 1),
        (50, 1),
        (60000, 1001),
        (60, 1),
        (100, 1),
        (120000, 1001),
        (120, 1),
    )
)
DROP_FRAME_RATES = (Fraction(30000, 1001), Fraction(60000, 1001))


def rate_from_reported(value: object) -> Fraction | None:
    """Name the exact rate behind a rounded number such as 29.97. This is a lookup; nothing is calculated from it."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value:
        return None
    for rate in KNOWN_RATES:
        if abs(value - rate.numerator / rate.denominator) < 0.005:  # The closest known rates are 0.024 apart.
            return rate
    return None


def rate_from_ticks_per_frame(ticks: int) -> Fraction | None:
    return Fraction(TICKS_PER_SECOND, ticks) if ticks > 0 else None


def ticks_per_frame(rate: Fraction) -> int:
    if rate <= 0:
        raise ValueError(f"{rate} is not a frame rate.")
    ticks = Fraction(TICKS_PER_SECOND) / rate
    if ticks.denominator != 1:
        raise ValueError(f"{rate} fps has no whole number of ticks per frame.")
    return ticks.numerator


def frames_to_ticks(frames: int, rate: Fraction) -> int:
    return frames * ticks_per_frame(rate)


def ticks_to_frames(ticks: int, rate: Fraction) -> int | None:
    """None when the position is not on a frame."""
    frames, rest = divmod(ticks, ticks_per_frame(rate))
    return None if rest else frames


def frames_to_timecode(frames: int, rate: Fraction, drop_frame: bool) -> str:
    """Drop frame skips the numbers 00 and 01 (00 to 03 at 59.94) each minute, except every tenth minute."""
    if frames < 0:
        raise ValueError("A timecode cannot be negative.")
    nominal = round(rate)
    if drop_frame:
        if rate not in DROP_FRAME_RATES:
            raise ValueError("Drop frame exists only at 29.97 and 59.94 fps.")
        dropped = nominal // 15
        per_minute = nominal * 60 - dropped
        per_ten_minutes = per_minute * 10 + dropped
        tens, rest = divmod(frames, per_ten_minutes)
        frames += dropped * 9 * tens
        if rest >= nominal * 60:
            frames += dropped * ((rest - nominal * 60) // per_minute + 1)
    seconds, frame = divmod(frames, nominal)
    minutes, second = divmod(seconds, 60)
    hours, minute = divmod(minutes, 60)
    return f"{hours % 24:02d}:{minute:02d}:{second:02d}{';' if drop_frame else ':'}{frame:02d}"


def describe_rate(rate: Fraction) -> str:
    return str(rate.numerator) if rate.denominator == 1 else f"{rate.numerator}/{rate.denominator}"
