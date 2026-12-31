import unittest

from uncheval_premiere_mcp_server.readback import UNAVAILABLE, describe_media
from uncheval_premiere_mcp_server.xmp import read_xmp

FRAME = 8475667200
XMP = """<?xpacket begin="" id="x"?><x:xmpmeta xmlns:x="adobe:ns:meta/">
<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
<rdf:Description rdf:about="" xmlns:xmpDM="http://ns.adobe.com/xmp/1.0/DynamicMedia/"
 xmlns:stDim="http://ns.adobe.com/xap/1.0/sType/Dimensions#" xmpDM:audioSampleRate="48000" xmpDM:audioChannelType="Stereo">
<xmpDM:videoFrameSize stDim:w="1920" stDim:h="1080" stDim:unit="pixel"/>
<xmpDM:startTimecode xmpDM:timeFormat="2997NonDropTimecode" xmpDM:timeValue="00:00:00:00"/>
<xmpDM:altTimecode rdf:parseType="Resource"><xmpDM:timeValue>01;00;00;00</xmpDM:timeValue>
<xmpDM:timeFormat>2997DropTimecode</xmpDM:timeFormat></xmpDM:altTimecode>
</rdf:Description></rdf:RDF></x:xmpmeta><?xpacket end="w"?>"""
ENTRY = {
    "id": "m1",
    "name": "a.mov",
    "bin": "/",
    "path": "/a.mov",
    "offline": False,
    "reported_fps": 29.97,
    "start_ticks": str(107892 * FRAME),
    "duration_ticks": str(1000 * FRAME),
    "xmp": XMP,
    "source_marks": {"video": {"in": "0", "out": str(1000 * FRAME)}, "audio": None},
}


class MediaInfoTests(unittest.TestCase):
    def test_everything_available(self) -> None:
        media = describe_media(ENTRY)
        self.assertEqual(
            {k: media[k] for k in ("fps", "timecode_mode", "resolution", "start_timecode", "duration_frames", "audio")},
            {
                "fps": "30000/1001",
                "timecode_mode": "DF",
                "resolution": "1920x1080",
                "start_timecode": "01:00:00;00",
                "duration_frames": 1000,
                "audio": {"sample_rate": 48000, "channels": "Stereo"},
            },
        )
        self.assertEqual(media["source_in_out"]["video"], {"in_frame": 0, "out_frame": 1000})
        self.assertEqual(media["source_in_out"]["audio"], UNAVAILABLE)

    def test_missing_values_are_said_to_be_missing(self) -> None:
        media = describe_media({"id": "m1", "name": "a.mov", "xmp": None, "path": None, "source_marks": None})
        for key in ("path", "offline", "fps", "timecode_mode", "resolution", "start_timecode", "duration_frames"):
            self.assertEqual(media[key], UNAVAILABLE, key)
        self.assertEqual(media["audio"], {"sample_rate": UNAVAILABLE, "channels": UNAVAILABLE})

    def test_in_and_out_points_that_are_not_set_or_not_on_a_frame(self) -> None:
        unset = "-101606400000000000"  # Read from Premiere 26.5.4.
        marks = {"video": {"in": unset, "out": unset}, "audio": {"in": str(5 * FRAME + 1), "out": unset}}
        found = describe_media(ENTRY | {"source_marks": marks})["source_in_out"]
        self.assertEqual(found["video"], "未設定")
        self.assertEqual(found["audio"], {"in_frame": {"ticks": str(5 * FRAME + 1)}, "out_frame": "未設定"})

    def test_drop_frame_is_never_guessed(self) -> None:
        media = describe_media(ENTRY | {"xmp": ""})
        self.assertEqual(media["timecode_mode"], UNAVAILABLE)
        self.assertEqual(media["start_timecode"], UNAVAILABLE)
        self.assertEqual(describe_media(ENTRY | {"xmp": "", "reported_fps": 25})["timecode_mode"], "NDF")

    def test_hostile_or_broken_xmp_is_ignored(self) -> None:
        bomb = '<!DOCTYPE x [<!ENTITY a "aaaa">]>' + XMP
        for text in (bomb, "<x", "", None, "<a/>", XMP.replace("</rdf:RDF>", ""), "\x00"):
            self.assertEqual(read_xmp(text), {})
        self.assertNotIn("width", read_xmp(XMP.replace('"1920"', '"nan"')))


if __name__ == "__main__":
    unittest.main()
