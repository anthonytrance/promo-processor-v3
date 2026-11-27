import tempfile
import unittest
from pathlib import Path
from unittest import mock

import ampsuite
from ampsuite import parse_release
from promo_automation import Store
from promo_pipeline import select_versions


def fixture(host="label.ampsuite.com"):
    rows = []
    for ident, mix in ((1, "Extended Mix"), (2, "Radio Edit"), (3, "Intro Mix")):
        rows.append(f'''<div><div><span id="track_title_{ident}">Song ({mix})</span>
          <span id="track_artist_{ident}">Artist</span></div><div>
          <img class="web-link" alt="wav" onclick="document.location='https://{host}/views/promotion/download_track.php?p=1&amp;c=2&amp;id={ident}&amp;i=test&amp;f=w';" />
          </div></div>''')
    return '''<span id="release_title">Artist</span><span id="release_artist">Song</span>
      <span id="release_date">Out 04 Nov 2026 on Test Label</span><form id="feedback_form"></form>''' + "".join(rows)


class AmpsuiteTests(unittest.TestCase):
    def test_structured_metadata_and_actual_download_controls_are_mapped(self):
        release = parse_release(fixture(), "https://label.ampsuite.com/promotion/leave_feedback?p=test")
        self.assertEqual(release["label"], "Test Label")
        self.assertEqual(release["tracks"][0]["name"], "Artist - Song (Extended Mix)")
        self.assertFalse(release["gated"], "an optional feedback form is not proof of a mandatory gate")
        selected = select_versions(release["tracks"])
        self.assertEqual({name for name, result in selected.items() if result[0]},
                         {"Artist - Song (Extended Mix)", "Artist - Song (Intro Mix)"})

    def test_a_changed_download_host_is_not_followed(self):
        with self.assertRaisesRegex(RuntimeError, "Unexpected"):
            parse_release(fixture("evil.example"), "https://label.ampsuite.com/promotion/leave_feedback?p=test")

    def test_login_or_expired_page_does_not_masquerade_as_an_empty_release(self):
        with self.assertRaisesRegex(RuntimeError, "unavailable"):
            parse_release("<html>Sign in</html>", "https://label.ampsuite.com/promotion/leave_feedback?p=test")


def gated_fixture(unlocked=False):
    rows, options = [], ""
    for ident, mix in ((11, "Extended Mix"), (12, "Radio Edit")):
        control = (f'''<img class="web-link" alt="wav" onclick="document.location='https://label.ampsuite.com/views/promotion/download_track.php?id={ident}&amp;f=w';" />'''
                   if unlocked else "")
        rows.append(f'''<div><div><span id="track_title_{ident}">Song ({mix})</span>
          <span id="track_artist_{ident}">Artist</span></div><div>{control}</div></div>''')
        options += f'<option value="{ident}">{mix}</option>'
    form = ('''<form id="feedback_form" method="post" action=""><input name="leave_feedback" value="1"/>
      <input name="support" value="1"/><input name="rating" value="7"/>
      <select name="fave_track"><option value="-1">Please select...</option>''' + options +
            '''</select><textarea name="comments"></textarea></form>
      <p>Once feedback has been left you will be able to download the full tracks.</p>''')
    return '''<span id="release_title">Artist</span><span id="release_artist">Song</span>
      <span id="release_date">Out 04 Dec 2026 on Rated Records</span>''' + "".join(rows) + ("" if unlocked else form)


class AmpsuiteGateTests(unittest.TestCase):
    URL = "https://label.ampsuite.com/promotion/leave_feedback?p=1&c=2&i=3"

    def setUp(self):
        mock.patch.object(ampsuite.requests, "Session", return_value=mock.Mock()).start()
        self.addCleanup(mock.patch.stopall)
        mock.patch.object(Store, "sync_logs", autospec=True).start()
        mock.patch("promo_automation.dropbox_skill", side_effect=AssertionError("real Dropbox forbidden")).start()
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = Store(temp.name)
        self.addCleanup(self.store.db.close)
        self.sid = self.store.add_source("ampsuite", "Synthetic", self.URL)
        self.adapter = ampsuite.Ampsuite(self.store)

    def page(self, html):
        return mock.Mock(status_code=200, text=html, headers={})

    def test_explicit_download_gate_is_recognised_with_tracks_available_after_feedback(self):
        release = parse_release(gated_fixture(), self.URL)
        self.assertTrue(release["gated"])
        self.assertTrue(all(t["files"][0]["after_feedback"] for t in release["tracks"]))

    def test_feedback_is_posted_once_and_downloads_come_from_the_unlocked_page(self):
        session = self.adapter.session
        session.get.side_effect = [self.page(gated_fixture()), self.page(gated_fixture(True))]
        session.post.return_value = mock.Mock(status_code=200, headers={})
        release = self.adapter.snapshot(self.sid)
        self.adapter.unlock(self.sid, release)
        form = session.post.call_args.kwargs["data"]
        self.assertEqual((form["leave_feedback"], form["support"], form["fave_track"]), ("1", "0", "11"))
        self.assertIn(int(form["rating"]), range(7, 10))
        self.assertTrue(form["comments"])
        self.assertEqual(self.store.db.execute("SELECT status FROM feedback").fetchone()[0], "submitted")
        self.adapter.unlock(self.sid, release)
        self.assertEqual(session.post.call_count, 1)
        session.get.side_effect = None
        session.get.return_value = mock.Mock(status_code=200, headers={"Content-Type": "audio/wav", "Content-Length": "4"},
                                             iter_content=lambda n: iter([b"RIFF"]))
        with tempfile.TemporaryDirectory() as folder:
            self.adapter.download(self.sid, release["tracks"][0]["files"][0], Path(folder) / "a.wav")
        self.assertIn("id=11", session.get.call_args.args[0])

    def test_page_still_locked_after_feedback_blocks_retry(self):
        session = self.adapter.session
        session.get.side_effect = [self.page(gated_fixture()), self.page(gated_fixture())]
        session.post.return_value = mock.Mock(status_code=200, headers={})
        release = self.adapter.snapshot(self.sid)
        with self.assertRaises(RuntimeError):
            self.adapter.unlock(self.sid, release)
        with self.assertRaisesRegex(RuntimeError, "uncertain"):
            self.adapter.unlock(self.sid, release)
        self.assertEqual(session.post.call_count, 1)


if __name__ == "__main__":
    unittest.main()
