import unittest

from labelengine import link_params, page_keys, parse_release, parse_share, share_link, store_label

LINK = ("https://label-engine.com/promo.php?label_id=80807&release_id=774637&recipient_id=9&blast_id=5"
        "&check=" + "a" * 64 + "&echeck=" + "b" * 64)
PAGE = ('<md-wavesurfer-audio><md-wavesurfer-source url="stream.php?track_id=11&key=K&t=1" duration="224" trackid="11" '
        'title="PRAANA - Mojave (mölly Remix)" downloadkey="k11" wav="1"></md-wavesurfer-source>'
        '<md-wavesurfer-source url="stream.php?track_id=12&key=K&t=1" duration="341" trackid="12" '
        'title="PRAANA - Mojave (mölly Extended Remix)" downloadkey="k12" wav="1"></md-wavesurfer-source></md-wavesurfer-audio>')
DATA = {"RELEASE_ID": 774637, "LABEL_ID": 80807, "CATALOGUE_NUMBER": "ENCOLOR15Y14P", "ARTIST": "PRAANA",
        "TITLE": "Mojave (mölly Remix)", "C_LINE": "2026 Colorize / Enhanced Music", "WAV_DOWNLOAD": 1,
        "FEEDBACK_GIVEN": 0, "FEEDBACK_REQUIRED": 1, "FEEDBACK_ID": 7, "FEEDBACK_ALERT": 0,
        "DOWNLOAD_CHECK": "c", "DOWNLOAD_ECHECK": "e", "label": {"NAME": "Colorize (Enhanced)"},
        "tracks": [{"TRACK_ID": 11, "ARTIST": "PRAANA", "TITLE": "Mojave", "TRACK_TITLE": "PRAANA - Mojave (mölly Remix)",
                    "FILE_INFO": "Stereo | 16-bit | 44100 Hz | 03:44 | 37.82 MB", "WAV": "11.flac", "ISRC": "X"},
                   {"TRACK_ID": 12, "ARTIST": "PRAANA", "TITLE": "Mojave",
                    "TRACK_TITLE": "PRAANA - Mojave (mölly Extended Remix)",
                    "FILE_INFO": "Stereo | 16-bit | 44100 Hz | 05:41 | 57.37 MB", "WAV": "12.flac", "ISRC": "Y"}]}


class LabelEngineTests(unittest.TestCase):
    def test_link_needs_all_six_parameters(self):
        self.assertEqual(link_params(LINK)["release_id"], "774637")
        self.assertIsNone(link_params("https://label-engine.com/"))
        self.assertIsNone(link_params(LINK.replace("&echeck=" + "b" * 64, "")))
        self.assertIsNone(link_params(LINK.replace("label-engine.com", "label-engine.com.evil.example")))

    def test_store_label_from_c_line(self):
        self.assertEqual(store_label("Colorize (Enhanced)", "2026 Colorize / Enhanced Music"), "Colorize")
        self.assertEqual(store_label("Enhanced Progressive", "2026 Enhanced Progressive / Enhanced Music"),
                         "Enhanced Progressive")
        self.assertEqual(store_label("Some Imprint", "2026 Other Owner"), "Some Imprint")

    def test_release_tracks_keys_and_lossless_first(self):
        release = parse_release(DATA, PAGE, link_params(LINK))
        self.assertEqual(release["label"], "Colorize")
        self.assertTrue(release["gated"])
        self.assertEqual(release["keys"], {"11": "k11", "12": "k12"})
        first, second = release["tracks"]
        self.assertEqual((first["artist"], first["title"]), ("PRAANA", "Mojave (mölly Remix)"))
        self.assertEqual((first["duration"], second["duration"]), (224.0, 341.0))
        self.assertEqual([f["type"] for f in second["files"]], ["flac", "mp3"])
        self.assertEqual(second["files"][0]["format"], "wav")

    def test_no_wav_offer_means_mp3_only_and_no_key_means_no_files(self):
        data = dict(DATA, WAV_DOWNLOAD=0)
        self.assertEqual([f["type"] for f in parse_release(data, PAGE, link_params(LINK))["tracks"][0]["files"]], ["mp3"])
        self.assertEqual(page_keys(PAGE.replace('downloadkey="k12" ', ""))["11"]["key"], "k11")
        self.assertEqual(parse_release(DATA, PAGE.replace('downloadkey="k12" ', ""), link_params(LINK))["tracks"][1]["files"], [])

    def test_feedback_already_given_is_not_gated(self):
        self.assertFalse(parse_release(dict(DATA, FEEDBACK_GIVEN=1), PAGE, link_params(LINK))["gated"])


SHARE = ("https://label-engine.com/sites_share.php?user_id=1&manager_id=0&share_id=5&release_id=900001&check=" + "c" * 64)
SHARE_PAGE = ("<div ng-init=\"sitesShare('100001','0','1','1','1')\"></div>"
              "<button ng-click=\"downloadShare('','mp3','900001','3','" + "d" * 64 + "')\">Download Zip</button>"
              '<md-wavesurfer-source url="stream.php?track_id=1" duration="361" trackid="1" '
              'title="Example Artist - Example Song (Extended Mix)" downloadkey="x"></md-wavesurfer-source>'
              '<md-wavesurfer-source url="stream.php?track_id=2" duration="265" trackid="2" '
              'title="Example Artist - Example Song (Original Mix)" downloadkey="y"></md-wavesurfer-source>')
SHARE_DATA = {"RELEASE_ID": 900001, "LABEL_ID": 20001, "NAME": "Example Label", "WAV_DOWNLOAD": 1,
              "release": {"ARTIST": "Example Artist", "TITLE": "Example Song"}}


class LabelEngineShareTests(unittest.TestCase):
    def test_share_links(self):
        self.assertEqual(share_link("https://label-engine.com/s/ExampleToken1234567890"), {"short": "/s/ExampleToken1234567890"})
        self.assertEqual(share_link(SHARE)["share_id"], "5")
        self.assertIsNone(share_link(SHARE.replace("&check=" + "c" * 64, "")))
        self.assertIsNone(share_link("https://evil.example/s/abc"))
        self.assertIsNone(link_params("https://label-engine.com/s/abc"))

    def test_share_release_is_ungated_with_lossless_zip(self):
        release = parse_share(SHARE_DATA, SHARE_PAGE, share_link(SHARE))
        self.assertFalse(release["gated"])
        self.assertEqual(release["label"], "Example Label")
        self.assertEqual(release["share"], {"share_id": "5", "guest_id": "100001", "file_id": "900001",
                                            "file_type": "3", "check": "d" * 64})
        first = release["tracks"][0]
        self.assertEqual((first["artist"], first["title"], first["duration"]), ("Example Artist", "Example Song (Extended Mix)", 361.0))
        self.assertEqual([f["type"] for f in first["files"]], ["wav", "mp3"])
        self.assertEqual(first["files"][0]["track_name"], "Example Artist - Example Song (Extended Mix)")

    def test_share_without_wav_or_approval(self):
        self.assertEqual([f["type"] for f in parse_share(dict(SHARE_DATA, WAV_DOWNLOAD=0), SHARE_PAGE, share_link(SHARE))
                          ["tracks"][0]["files"]], ["mp3"])
        with self.assertRaises(RuntimeError):
            parse_share(SHARE_DATA, SHARE_PAGE.replace("'100001','0','1'", "'100001','0','0'"),
                        share_link(SHARE))


if __name__ == "__main__":
    unittest.main()
