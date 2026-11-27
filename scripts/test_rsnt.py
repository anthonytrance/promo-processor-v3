import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock
import zipfile

import promo_mail as mail
import rsnt
from promo_automation import Store

PAGE = "https://rsnt.fi/promos/fake-artist-fake-title/"
POST = "https://rsnt.fi/wp-admin/admin-post.php"


def page(unlocked=False, logo="RSNT VALO", catalog="RSNTV099"):
    tracks = [{"title": "Fake Title (Extended Mix)", "artist": "Fake Artist", "duration": "6:34"},
              {"title": "Fake Title (Radio Edit)", "artist": "Fake Artist", "duration": "3:12"}]
    rows = ""
    for i, t in enumerate(tracks):
        if unlocked:
            cell = (f'<a aria-label="Download MP3" href="{POST}?action=rsntp_download&amp;promo_id=99&amp;track={i}&amp;kind=stream"><span>MP3</span></a>'
                    f'<a aria-label="Download WAV" href="{POST}?action=rsntp_download&amp;promo_id=99&amp;track={i}&amp;kind=download"><span>WAV</span></a>')
        else:
            cell = '<span class="rsntp-download-lock">Feedback unlocks downloads</span>'
        rows += (f'<div class="rsntp-track rsntp-track-select" data-player-index="{i}"><div>{i + 1}</div>'
                 f'<div><strong>{t["title"]}</strong></div><div>{t["duration"]}</div><div class="rsntp-downloads">{cell}</div></div>')
    form = "" if unlocked else f'''<form action="{POST}" class="rsntp-feedback" method="post">
      <input name="_wpnonce" type="hidden" value="fakenonce"/><input name="_wp_http_referer" type="hidden" value="/promos/x/"/>
      <input name="action" type="hidden" value="rsntp_feedback"/><input name="promo_id" type="hidden" value="99"/>
      <select name="best_version"><option value="">Choose</option><option value="0">1</option><option value="1">2</option></select>
      <input name="track_signature" type="hidden" value="fakesig"/><textarea name="comment"></textarea>
      <input name="rating" type="radio" value="support"/><input name="rating" type="radio" value="good"/>
      <input name="rating" type="radio" value="not_for_me"/><button type="submit">Submit</button></form>'''
    return f'''<html><body><a href="https://rsnt.fi/wp-admin/admin-post.php?action=rsntp_logout">Log out</a>
      <div class="rsntp-info"><img class="rsntp-label-logo" alt="{logo}"/><div class="rsntp-kicker">{catalog}</div>
      <h1>Fake Artist <span>Fake Title</span></h1><div class="rsntp-data"><div><small>Release</small>2026-12-04</div>
      <div><small>Available until</small>2027-01-03</div></div></div>
      <div class="rsntp-columns"><section><div class="rsntp-wave-player" data-tracks='{json.dumps(tracks)}'></div>{rows}</section>
      <section>{form}</section></div></body></html>'''


BACKCATALOG = f'''<div class="rsntp-backcatalog-body"><div class="rsntp-backcatalog-eyebrow">RSNTV033</div><h2>Fake Artist</h2>
  <h3>Fake Title</h3><select id="backcatalog-version-915"><option>Fake Title (Extended Mix)</option>
  <option>Fake Title (Radio Edit)</option></select><div class="rsntp-backcatalog-downloads">
  <a href="{POST}?action=rsntp_download&amp;promo_id=915&amp;track=0&amp;kind=backcatalog_mp3_zip">MP3 ZIP</a></div></div>'''


class ParsingTests(unittest.TestCase):
    def test_mail_route_and_store_identity_use_the_promo_id(self):
        access = "https://rsnt.fi/promos/access/75/915/" + "a" * 64 + "/"
        self.assertEqual(mail.route(access), "rsnt")
        self.assertIsNone(mail.route("https://rsnt.fi/promos/unsubscribe/75/" + "b" * 64 + "/"))
        self.assertIsNone(mail.route("https://rsnt.fi/promos/"))
        self.assertEqual(rsnt.link_kind(access), ("access", "915"))
        self.assertEqual(rsnt.link_kind(PAGE), ("page", "fake-artist-fake-title"))
        self.assertIsNone(rsnt.link_kind("https://rsnt.fi/promos/backcatalog/"))
        with tempfile.TemporaryDirectory() as root:
            store = Store(root)
            try:
                with mock.patch("win32crypt.CryptProtectData", side_effect=lambda data, *a: data):
                    sid = store.add_source("rsnt", "PROMO: x", access)
                self.assertEqual(store.db.execute("SELECT remote_id FROM sources WHERE id=?", (sid,)).fetchone()[0], "915")
            finally:
                store.db.close()

    def test_locked_page_offers_after_feedback_placeholders_and_catalogue_label(self):
        release = rsnt.parse_promo(page(), PAGE)
        self.assertTrue(release["gated"])
        self.assertEqual(release["label"], "RSNT")
        self.assertEqual(release["promo_id"], "99")
        self.assertEqual(release["tracks"][0]["name"], "Fake Artist - Fake Title (Extended Mix)")
        self.assertEqual(release["tracks"][0]["duration"], "6:34")
        self.assertTrue(all(f["after_feedback"] for t in release["tracks"] for f in t["files"]))
        self.assertEqual(release["feedback"]["fields"]["action"], "rsntp_feedback")

    def test_unlocked_page_takes_the_format_from_the_button_not_the_route_name(self):
        release = rsnt.parse_promo(page(unlocked=True, catalog="ZZZ1"), PAGE)
        self.assertFalse(release["gated"])
        self.assertEqual(release["label"], "RSNT VALO")
        files = release["tracks"][0]["files"]
        self.assertEqual({f["type"] for f in files}, {"mp3", "wav"})
        self.assertIn("kind=download", next(f["url"] for f in files if f["type"] == "wav"))

    def test_changed_form_is_refused(self):
        with self.assertRaises(RuntimeError):
            rsnt.parse_promo(page().replace('value="good"', 'value="great"'), PAGE)

    def test_backcatalog_card_and_zip_member(self):
        release = rsnt.parse_backcatalog(BACKCATALOG, "915")
        self.assertEqual(release["label"], "RSNT")
        self.assertEqual([t["name"] for t in release["tracks"]],
                         ["Fake Artist - Fake Title (Extended Mix)", "Fake Artist - Fake Title (Radio Edit)"])
        self.assertTrue(release["tracks"][0]["files"][0]["zip"])
        self.assertIsNone(rsnt.parse_backcatalog(BACKCATALOG, "916"))
        names = ["RSNTV033/Fake Artist - Fake Title (Extended Mix).mp3", "RSNTV033/Fake Artist - Fake Title (Radio Edit).mp3",
                 "__MACOSX/._x.mp3", "cover.jpg"]
        self.assertEqual(rsnt.zip_member(names, "Fake Title (Radio Edit)"), names[1])
        with self.assertRaises(RuntimeError):
            rsnt.zip_member(names, "Fake Title")


class FeedbackTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(self.tmp.name)
        self.store.event = mock.Mock()
        self.store.sync_logs = mock.Mock()
        self.adapter = rsnt.RSNT(self.store)
        self.sid = "fakesource"
        self.store.db.execute("INSERT INTO sources VALUES(?,?,?,?,?,?,?)",
                              (self.sid, "rsnt", "99", "PROMO: Fake Artist - Fake Title", b"", "{}", "2026-11-26T00:00:00+00:00"))
        self.store.db.commit()

    def tearDown(self):
        self.store.db.close()
        self.tmp.cleanup()

    def test_feedback_is_posted_once_with_the_page_fields_and_reused(self):
        locked, unlocked = rsnt.parse_promo(page(), PAGE), rsnt.parse_promo(page(unlocked=True), PAGE)
        snapshots = [locked, unlocked]
        self.adapter.snapshot = mock.Mock(side_effect=lambda sid, refresh=False: snapshots.pop(0))
        answer = SimpleNamespace(status_code=302, close=lambda: None)
        with mock.patch.object(self.adapter.session, "post", return_value=answer) as post:
            self.adapter.unlock(self.sid, locked)
            self.adapter.unlock(self.sid, locked)
        post.assert_called_once()
        form = post.call_args.kwargs["data"]
        self.assertEqual((form["action"], form["promo_id"], form["best_version"], form["rating"]),
                         ("rsntp_feedback", "99", "0", "good"))
        self.assertEqual(form["_wpnonce"], "fakenonce")
        row = self.store.db.execute("SELECT status, comment FROM feedback").fetchone()
        self.assertEqual(row[0], "submitted")
        self.assertEqual(form["comment"], row[1])

    def test_page_still_locked_after_feedback_blocks_automatic_retry(self):
        locked = rsnt.parse_promo(page(), PAGE)
        self.adapter.snapshot = mock.Mock(return_value=locked)
        with mock.patch.object(self.adapter.session, "post",
                               return_value=SimpleNamespace(status_code=302, close=lambda: None)) as post:
            with self.assertRaises(RuntimeError):
                self.adapter.unlock(self.sid, locked)
            with self.assertRaises(RuntimeError):
                self.adapter.unlock(self.sid, locked)
        post.assert_called_once()

    def test_zip_download_extracts_only_the_wanted_version(self):
        package = io.BytesIO()
        with zipfile.ZipFile(package, "w") as archive:
            archive.writestr("Fake Artist - Fake Title (Extended Mix).mp3", b"ID3extended")
            archive.writestr("Fake Artist - Fake Title (Radio Edit).mp3", b"ID3radio")
        file = rsnt.parse_backcatalog(BACKCATALOG, "915")["tracks"][0]["files"][0]
        with tempfile.TemporaryDirectory() as folder:
            def stream(url, destination):
                Path(destination).write_bytes(package.getvalue())
            self.adapter._stream = mock.Mock(side_effect=stream)
            target = Path(folder) / "out.mp3"
            self.adapter.download(self.sid, file, target)
            self.assertEqual(target.read_bytes(), b"ID3extended")
            self.adapter.download(self.sid, rsnt.parse_backcatalog(BACKCATALOG, "915")["tracks"][1]["files"][0],
                                  Path(folder) / "radio.mp3")
            self.adapter._stream.assert_called_once()


if __name__ == "__main__":
    unittest.main()
