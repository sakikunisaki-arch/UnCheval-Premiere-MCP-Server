import unittest
from fractions import Fraction

from uncheval_premiere_mcp_server.timebase import (
    KNOWN_RATES,
    TICKS_PER_SECOND,
    frames_to_ticks,
    frames_to_timecode,
    rate_from_reported,
    rate_from_ticks_per_frame,
    ticks_per_frame,
    ticks_to_frames,
)

NTSC = Fraction(30000, 1001)


class TimebaseTests(unittest.TestCase):
    def test_ticks_per_frame_are_exact(self) -> None:
        expected = {
            NTSC: 8475667200,
            Fraction(24000, 1001): 10594584000,
            Fraction(60000, 1001): 4237833600,
            Fraction(25): 10160640000,
            Fraction(24): 10584000000,
            Fraction(30): 8467200000,
            Fraction(50): 5080320000,
            Fraction(60): 4233600000,
        }
        for rate, ticks in expected.items():
            self.assertEqual(ticks_per_frame(rate), ticks)
        for rate in KNOWN_RATES:
            self.assertEqual(ticks_per_frame(rate) * rate, TICKS_PER_SECOND)
            self.assertEqual(rate_from_ticks_per_frame(ticks_per_frame(rate)), rate)

    def test_frames_survive_the_round_trip_beyond_the_range_of_a_double(self) -> None:
        for frames in (0, 1, 180, 2_000_001, 10**9 + 7):
            ticks = frames_to_ticks(frames, NTSC)
            self.assertIsInstance(ticks, int)
            self.assertEqual(ticks_to_frames(ticks, NTSC), frames)
        self.assertGreater(frames_to_ticks(2_000_001, NTSC), 2**53)
        self.assertIsNone(ticks_to_frames(frames_to_ticks(5, NTSC) + 1, NTSC))

    def test_rounded_rates_get_their_exact_name(self) -> None:
        for reported, rate in (
            (29.97, NTSC),
            (29.97002997, NTSC),
            (30, Fraction(30)),
            (30.0, Fraction(30)),
            (23.976, Fraction(24000, 1001)),
            (23.98, Fraction(24000, 1001)),
            (24, Fraction(24)),
            (59.94, Fraction(60000, 1001)),
        ):
            self.assertEqual(rate_from_reported(reported), rate, reported)
        for unknown in (0, -1, 15, 12.5, None, "29.97", True, float("nan"), float("inf")):
            self.assertIsNone(rate_from_reported(unknown), unknown)

    def test_drop_frame_timecode(self) -> None:
        for frames, text in (
            (0, "00:00:00;00"),
            (1799, "00:00:59;29"),
            (1800, "00:01:00;02"),
            (17981, "00:09:59;29"),
            (17982, "00:10:00;00"),
            (107892, "01:00:00;00"),
            (180, "00:00:06;00"),
        ):
            self.assertEqual(frames_to_timecode(frames, NTSC, True), text)
        self.assertEqual(frames_to_timecode(3600, Fraction(60000, 1001), True), "00:01:00;04")
        self.assertEqual(frames_to_timecode(1800, NTSC, False), "00:01:00:00")

    def test_drop_frame_numbers_are_unique_and_skip_the_right_ones(self) -> None:
        labels = [frames_to_timecode(frame, NTSC, True) for frame in range(17982 * 2)]
        self.assertEqual(len(set(labels)), len(labels))
        self.assertFalse([t for t in labels if t[6:] in ("00;00", "00;01") and t[4] != "0"])

    def test_wrong_input_is_refused(self) -> None:
        for call in (
            lambda: frames_to_timecode(1, Fraction(25), True),
            lambda: frames_to_timecode(-1, NTSC, True),
            lambda: ticks_per_frame(Fraction(0)),
            lambda: ticks_per_frame(Fraction(254_016_000_001)),
        ):
            with self.assertRaises(ValueError):
                call()


if __name__ == "__main__":
    unittest.main()
