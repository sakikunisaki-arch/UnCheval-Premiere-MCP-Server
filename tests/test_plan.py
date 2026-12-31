import unittest
from fractions import Fraction

from pydantic import ValidationError

from tests.test_media_info import XMP
from uncheval_premiere_mcp_server.plan import Cut, PlanError, make_plan

FRAME = 8475667200
MEDIA = [{"id": "m1", "name": "a.mov", "reported_fps": 29.97, "duration_ticks": str(1000 * FRAME), "offline": False}]


def cut(start: int, end: int, **more) -> Cut:
    return Cut(media_id="m1", in_frame=start, out_frame=end, **more)


FIXED = [cut(100, 160), cut(300, 390, disabled=True, marker_name="無効カット", marker_comment="理由"), cut(120, 150)]


class PlanTests(unittest.TestCase):
    def make(self, cuts=FIXED, name="固定テスト", request_id="r-1", media=MEDIA):
        return make_plan(request_id, name, cuts, None, media)

    def test_fixed_test_positions(self) -> None:
        plan = self.make()
        self.assertEqual([p.start_frame for p in plan.cuts], [0, 60, 150])
        self.assertEqual(plan.total_frames, 180)
        self.assertEqual(plan.rate, Fraction(30000, 1001))
        wire = plan.to_wire()
        self.assertEqual(wire["ticks_per_frame"], str(FRAME))
        self.assertEqual(
            [(c["start"], c["end"], c["in"], c["out"]) for c in wire["cuts"]],
            [
                tuple(str(f * FRAME) for f in row)
                for row in ((0, 60, 100, 160), (60, 150, 300, 390), (150, 180, 120, 150))
            ],
        )
        self.assertEqual([c["disabled"] for c in wire["cuts"]], [False, True, False])
        self.assertEqual(wire["cuts"][1]["marker"], {"name": "無効カット", "comment": "理由"})
        self.assertIsNone(wire["cuts"][0]["marker"])

    def test_the_panel_is_told_which_sources_have_audio(self) -> None:
        self.assertEqual(self.make().to_wire()["with_audio"], [])
        self.assertEqual(self.make(media=[MEDIA[0] | {"xmp": XMP}]).to_wire()["with_audio"], ["m1"])

    def test_the_last_frame_may_be_used_but_not_the_one_behind_it(self) -> None:
        self.make([cut(999, 1000)])
        with self.assertRaisesRegex(PlanError, "behind the end"):
            self.make([cut(999, 1001)])

    def test_bad_requests(self) -> None:
        for arguments, words in (
            ({"cuts": []}, "cuts must hold"),
            ({"cuts": [cut(0, 1)] * 501}, "cuts must hold"),
            ({"cuts": [cut(10, 10)]}, "must be larger"),
            ({"cuts": [cut(10, 5)]}, "must be larger"),
            ({"request_id": ""}, "request_id"),
            ({"request_id": "a b"}, "request_id"),
            ({"request_id": "ok\n"}, "request_id"),
            ({"name": ""}, "sequence_name"),
            ({"name": " a"}, "sequence_name"),
            ({"name": "a\nb"}, "sequence_name"),
            ({"media": []}, "no media"),
            ({"media": [MEDIA[0] | {"offline": True}]}, "offline"),
            ({"media": [MEDIA[0] | {"reported_fps": None}]}, "frame rate"),
        ):
            with self.subTest(arguments=arguments), self.assertRaisesRegex(PlanError, words):
                self.make(**arguments)

    def test_mixed_frame_rates_are_refused(self) -> None:
        media = [*MEDIA, MEDIA[0] | {"id": "m2", "reported_fps": 25}]
        with self.assertRaisesRegex(PlanError, "same frame rate"):
            self.make([cut(0, 10), Cut(media_id="m2", in_frame=0, out_frame=10)], media=media)

    def test_only_whole_numbers_and_known_fields(self) -> None:
        good = {"media_id": "m1", "in_frame": 0, "out_frame": 1}
        for bad in (
            {"in_frame": 1.5},
            {"in_frame": 1.0},
            {"in_frame": "1"},
            {"in_frame": True},
            {"in_frame": -1},
            {"disabled": "yes"},
            {"disabled": 1},
            {"media_id": ""},
            {"in_seconds": 3},
        ):
            with self.subTest(bad=bad), self.assertRaises(ValidationError):
                Cut(**(good | bad))

    def test_fingerprint_follows_the_content(self) -> None:
        self.assertEqual(self.make().fingerprint, self.make(request_id="other").fingerprint)
        self.assertNotEqual(self.make().fingerprint, self.make(name="別名").fingerprint)
        self.assertNotEqual(self.make().fingerprint, self.make([*FIXED[:2], cut(120, 151)]).fingerprint)


if __name__ == "__main__":
    unittest.main()
