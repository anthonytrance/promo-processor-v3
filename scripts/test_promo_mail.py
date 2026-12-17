from email.message import EmailMessage
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

import promo_mail as mail
import promo_update as update
from promo_automation import Store


class UnknownSourceTests(unittest.TestCase):
    def test_new_sender_portal_is_reported_even_beside_supported_link(self):
        report = mail.unrecognised(["https://inflyteapp.com/review/releases/12",
                                   "https://label.invalid/promo/private-key"], "New EP promo", "Label <x@label.invalid>")
        self.assertEqual(report["hosts"], ["label.invalid"])
        self.assertNotIn("private-key", json.dumps(report))

    def test_ep_word_boundary_and_noise_and_consent_filters(self):
        self.assertIsNotNone(mail.unrecognised(["https://portal.invalid/music"], "Artist EP", ""))
        self.assertIsNone(mail.unrecognised(["https://portal.invalid/music"], "Receipt", ""))
        self.assertIsNone(mail.unrecognised(["https://portal.invalid/consent", "https://portal.invalid/art.jpg"], "New promo", ""))
        self.assertTrue(mail.unrecognised(["https://x.list-manage.com/click?secret=1"], "New promo", "")["tracker_only"])

    def test_ctrl_promo_routes_only_promo_pages(self):
        self.assertEqual(mail.route("https://ctrlpromo.com/view-promo/12/fakekeyfakekey1234?mailingId=3"), "ctrl-promo")
        for url in ("https://ctrlpromo.com/", "https://ctrlpromo.com/login", "https://ctrlpromo.com/promos"):
            self.assertIsNone(mail.route(url))

    def test_soundcloud_profile_footer_is_not_a_source_but_tracks_are(self):
        self.assertIsNone(mail.route("https://soundcloud.com/labelname"))
        self.assertEqual(mail.route("https://soundcloud.com/artist/track/s-fakeSecret"), "soundcloud")
        self.assertEqual(mail.route("https://on.soundcloud.com/fakeShort"), "soundcloud")

    def test_short_link_is_resolved_from_its_redirect_header_without_opening_the_target(self):
        answer = SimpleNamespace(status_code=301, headers={"location": "https://soundcloud.com/artist/promo/s-fakeSecret?si=x"})
        cache = {}
        with mock.patch.object(mail.requests, "head", return_value=answer) as head:
            links = mail.expand_short_links({"https://bit.ly/fake-promo", "https://soundcloud.com/artist"}, cache)
            mail.expand_short_links({"https://bit.ly/fake-promo"}, cache)
        head.assert_called_once()
        self.assertEqual(head.call_args.kwargs["allow_redirects"], False)
        self.assertIn("https://soundcloud.com/artist/promo/s-fakeSecret?si=x", links)
        self.assertNotIn("https://bit.ly/fake-promo", links)
        with mock.patch.object(mail.requests, "head", return_value=SimpleNamespace(status_code=404, headers={})):
            self.assertEqual(mail.expand_short_links({"https://bit.ly/gone"}), {"https://bit.ly/gone"})
        with mock.patch.object(mail.requests, "head") as head:
            self.assertEqual(mail.expand_short_links({"https://label.invalid/x"}), {"https://label.invalid/x"})
        head.assert_not_called()

    def test_known_platform_changed_recipient_path_is_reported(self):
        report = mail.unrecognised(["https://inflyteapp.com/new-recipient/12"], "New promo", "")
        self.assertEqual(report["known_platform_unrouted"], ["inflyteapp.com"])

    def test_homepage_footers_and_encoded_newsletter_trackers_are_not_new_sources(self):
        self.assertIsNone(mail.unrecognised(["https://label.invalid/", "https://disco.ac/"], "New promo", ""))
        report = mail.unrecognised(["https://label-dot-yamm-track.appspot.com/click?key=fake"], "New promo", "")
        self.assertEqual(report["hosts"], [])
        self.assertTrue(report["tracker_only"])

    def test_discovery_distinguishes_missing_adapter_from_selected_platform_filter(self):
        message = EmailMessage()
        message["Subject"], message["From"], message["Message-ID"] = "New promo", "x@label.invalid", "<synthetic>"
        message.set_content("https://hearthis.ai/downloads/a?token=fake https://fatdrop.co.uk/promo/a https://fatdrop.co.uk/promo/b")
        client = mock.Mock()
        client.response.return_value = ("OK", [b"1"])
        def uid(command, *args):
            return ("OK", [b"7"]) if command == "search" else ("OK", [(b"1 (UID 7)", message.as_bytes())])
        client.uid.side_effect = uid
        skill = SimpleNamespace(imap_login=mock.Mock(return_value=client), _select=mock.Mock(),
                                parse_date_arg=lambda x: "01-Oct-2026", decode_str=lambda x: x)
        with tempfile.TemporaryDirectory() as root:
            store = Store(root)
            try:
                with mock.patch.object(mail, "email_skill", return_value=skill), \
                        mock.patch.object(mail, "IMPLEMENTED_PLATFORMS", mail.IMPLEMENTED_PLATFORMS - {"fatdrop"}):
                    report = mail.discover(store, platforms=["promo-cloud"], folders=("INBOX", "Archive"))
            finally:
                store.db.close()
        self.assertEqual(set(report["platforms_without_adapter"]), {"fatdrop"})
        self.assertEqual(report["platforms_without_adapter"]["fatdrop"]["mails"], 2)
        self.assertTrue(all(call.args[-1] == "(UID BODY.PEEK[])" for call in client.uid.call_args_list if call.args[0] == "fetch"))
        self.assertTrue(all(call.kwargs["readonly"] for call in skill._select.call_args_list))

    def test_junk_folder_is_read_by_flag_and_its_spam_is_not_reported(self):
        promo, spam = EmailMessage(), EmailMessage()
        promo["Subject"], promo["From"], promo["Message-ID"] = "promo: Artist - Track [Label]", "x@label.invalid", "<p>"
        promo.set_content("https://hearthis.ai/downloads/a?token=fake")
        spam["Subject"], spam["From"], spam["Message-ID"] = "Exclusive release offer", "x@spam.invalid", "<s>"
        spam.set_content("https://phish.invalid/sign?doc=1")
        selected = []
        client = mock.Mock()
        client.response.return_value = ("OK", [b"1"])
        def uid(command, *args):
            folder = selected[-1]
            if command == "search":
                return ("OK", [b"7"])
            body = promo if folder == "Spam" else spam
            return ("OK", [(b"1 (UID 7)", body.as_bytes())])
        client.uid.side_effect = uid
        finder = mock.Mock(return_value="Spam")
        skill = SimpleNamespace(imap_login=mock.Mock(return_value=client),
                                _select=mock.Mock(side_effect=lambda c, f, readonly: selected.append(f)),
                                find_imap_folder=finder, parse_date_arg=lambda x: "01-Oct-2026", decode_str=lambda x: x)
        with tempfile.TemporaryDirectory() as root:
            store = Store(root)
            try:
                with mock.patch.object(mail, "email_skill", return_value=skill):
                    report = mail.discover(store, platforms=["hearthis"], folders=("INBOX",))
                    rows = [tuple(r) for r in store.db.execute("SELECT folder FROM messages")]
                    selected.clear()
                    mail.discover(store, platforms=["hearthis"], folders=("INBOX",), include_junk=False)
            finally:
                store.db.close()
        self.assertEqual(finder.call_args.kwargs["special_use"], "\\Junk")
        self.assertEqual(report["link_occurrences"], {"hearthis": 1})
        self.assertEqual(rows, [("Spam",)])
        self.assertEqual(len(report["unrecognised_promo_mails"]), 1, "the inbox mail is still reported")
        self.assertEqual(report["unrecognised_promo_mails"][0]["folder"], "INBOX")
        self.assertTrue(all(call.kwargs["readonly"] for call in skill._select.call_args_list))
        self.assertEqual(selected, ["INBOX"])

    def test_scanned_mail_is_not_downloaded_again_until_a_needed_source_is_missing(self):
        message = EmailMessage()
        message["Subject"], message["From"], message["Message-ID"] = "New promo", "x@label.invalid", "<synthetic>"
        message.set_content("https://hearthis.ai/downloads/a?token=fake https://fatdrop.co.uk/promo/a")
        client = mock.Mock()
        client.response.return_value = ("OK", [b"1"])
        def uid(command, *args):
            return ("OK", [b"7"]) if command == "search" else ("OK", [(b"1 (UID 7)", message.as_bytes())])
        client.uid.side_effect = uid
        skill = SimpleNamespace(imap_login=mock.Mock(return_value=client), _select=mock.Mock(),
                                parse_date_arg=lambda x: "01-Oct-2026", decode_str=lambda x: x)
        fetches = lambda: sum(c.args[0] == "fetch" for c in client.uid.call_args_list)
        with tempfile.TemporaryDirectory() as root:
            store = Store(root)
            try:
                with mock.patch.object(mail, "email_skill", return_value=skill):
                    first = mail.discover(store, platforms=["hearthis"])
                    self.assertEqual(fetches(), 1)
                    again = mail.discover(store, platforms=["hearthis"])
                    self.assertEqual(fetches(), 1, "an unchanged message is answered from the saved scan")
                    self.assertEqual(again["link_occurrences"], first["link_occurrences"])
                    self.assertEqual(again["messages_scanned"], 1)
                    wider = mail.discover(store, platforms=["hearthis", "fatdrop"])
                    self.assertEqual(fetches(), 2, "a newly selected platform needs its source stored")
                    self.assertEqual(wider["link_occurrences"], {"hearthis": 1, "fatdrop": 1})
                    mail.discover(store, platforms=["hearthis"])
                    mail.discover(store, platforms=["hearthis", "fatdrop"])
                    self.assertEqual(fetches(), 2)
                    self.assertEqual(store.db.execute("SELECT count(*) FROM messages").fetchone()[0], 2)
            finally:
                store.db.close()

    def test_end_summary_reports_coverage_gaps_and_does_not_excuse_old_unlisted_failure(self):
        with tempfile.TemporaryDirectory() as root:
            store = Store(root)
            run = Path(root)
            try:
                (run / "run.json").write_text(json.dumps({"started": "2026-10-01", "destination": "/test"}), encoding="utf-8")
                (run / "prepare.json").write_text(json.dumps({"mail": {"platforms_without_adapter": {"fatdrop": {"mails": 2}},
                    "unrecognised_promo_mails": [{"hosts": ["new.invalid"], "tracker_only": False}]}}), encoding="utf-8")
                (run / "inflyte.json").write_text(json.dumps({"releases": [{"state": "exception", "release": "Missing",
                    "error": "not in the current promo list"}]}), encoding="utf-8")
                with mock.patch.object(update, "STATE", run):
                    result = update.summary(store, run)
                self.assertEqual(result["exceptions"], ["inflyte: Missing"])
                self.assertIn("fatdrop (2 messages)", result["text"])
                self.assertIn("new.invalid", result["text"])
            finally:
                store.db.close()


class TrackerExpansionTests(unittest.TestCase):
    """2026-11-30: promos behind Brevo, YAMM and Disco trackers were never collected."""

    def test_disco_tracker_decodes_locally(self):
        import base64
        target = "https://label.disco.ac/share-new/1/user/2?signature=x"
        value = base64.b32encode(target.encode()).decode().rstrip("=")
        url = f"https://ab12.disco-tracking.net/campaign_redir?business_id=1&url={value}"
        with mock.patch.object(mail.requests, "get") as get:
            out = mail.expand_tracker_links({url}, footer={url})
        get.assert_not_called()
        self.assertIn(target, out)
        self.assertEqual(mail.route(target), "disco")

    def test_brevo_meta_refresh_and_footer_skipped(self):
        click = "https://ab.r.sp1-brevo.net/mk/cl/f/sh/abc/def"
        unsub = "https://ab.r.sp1-brevo.net/mk/un/v2/sh/abc/def"
        footer = "https://ab.r.sp1-brevo.net/mk/cl/f/sh/zzz/yyy"
        page = SimpleNamespace(status_code=200, headers={}, close=lambda: None,
                               text='<meta http-equiv="refresh" content="0.0;https://www.dropbox.com/scl/fo/a/b?rlkey=c&amp;dl=0">')
        with mock.patch.object(mail.requests, "get", return_value=page) as get:
            out = mail.expand_tracker_links({click, unsub, footer}, footer={footer})
        self.assertEqual(get.call_count, 1)
        self.assertIn("https://www.dropbox.com/scl/fo/a/b?rlkey=c&dl=0", out)
        self.assertIn(unsub, out)

    def test_yamm_location_header(self):
        url = "https://revealed-dot-yamm-track.appspot.com/2abc"
        reply = SimpleNamespace(status_code=302, headers={"location": "https://www.dropbox.com/scl/fo/x/y?rlkey=z"},
                                text="", close=lambda: None)
        with mock.patch.object(mail.requests, "get", return_value=reply):
            out = mail.expand_tracker_links({url})
        self.assertEqual(mail.route(next(iter(out))), "dropbox")

    def test_disco_playlist_new_routes(self):
        self.assertEqual(mail.route("https://label.disco.ac/playlist-new/12345?signature=v2"), "disco")

    def test_clean_link_strips_glued_text_after_unmatched_paren(self):
        self.assertEqual(mail.clean_link("https://soundcloud.com/examplelabel)YouTube"), "https://soundcloud.com/examplelabel")
        self.assertEqual(mail.clean_link("https://example.invalid/Track_(Extended_Mix)"), "https://example.invalid/Track_(Extended_Mix)")

    def test_drop_truncated_dropbox_links_removes_missing_rlkey_duplicate(self):
        full = "https://www.dropbox.com/scl/fo/abc123/fullkey?rlkey=secret&dl=0"
        short = "https://www.dropbox.com/scl/fo/abc123/fullke"
        solo = "https://www.dropbox.com/scl/fo/other999/onlycopy"
        self.assertEqual(mail.drop_truncated_dropbox_links({full, short, solo}), {full, solo})

    def test_lnk_to_is_noise_host(self):
        self.assertTrue(mail.noise_host("lnk.to"))
        self.assertTrue(mail.noise_host("label.lnk.to"))


if __name__ == "__main__":
    unittest.main()
