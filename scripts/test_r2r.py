"""Offline contract tests for the Reason II Rise private DJ promo pool adapter."""
from datetime import datetime, timedelta, timezone
import json
import socket
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import r2r
from promo_automation import Store
from promo_pipeline import collect_release


RECENT_DATE = (datetime.now(timezone.utc) - timedelta(days=5)).strftime("%Y-%m-%d")
FUTURE_DATE = (datetime.now(timezone.utc) + timedelta(days=10)).strftime("%Y-%m-%d")
OLD_DATE = (datetime.now(timezone.utc) - timedelta(days=45)).strftime("%Y-%m-%d")
TOKEN = "a" * 48


def release_row(cat="RRU999", label="Uplift", date=RECENT_DATE, available=True):
    return {
        "catalogue": cat,
        "artist": "Example Artist",
        "title": "Example Track",
        "label": label,
        "releaseDate": date,
        "download": {"mix": "extended", "available": available},
        "mixes": {"extended": {"previewUrl": f"/api/audio/{cat}?mix=extended"}},
    }


class Response:
    def __init__(self, data=None, status=200, headers=None, body=b"RIFFaudio"):
        self.data, self.status_code, self.headers, self.body = data, status, headers or {}, body
        self.closed = False

    def json(self):
        return self.data

    def close(self):
        self.closed = True

    def iter_content(self, _):
        yield self.body


class ReasonIIRiseTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.patches = [
            patch.object(Store, "sync_logs", return_value=None),
            patch.object(r2r.requests, "Session"),
            patch.object(r2r.requests, "get", side_effect=AssertionError("Live HTTP forbidden")),
            patch.object(socket, "create_connection", side_effect=AssertionError("Live sockets forbidden")),
            patch.object(socket.socket, "connect", side_effect=AssertionError("Live sockets forbidden")),
            patch.object(r2r, "SETTINGS", {"dj_name": "Example DJ"}),
            patch.object(r2r, "protect_json", side_effect=lambda p, d: Path(p).write_text(json.dumps(d), encoding="utf-8")),
            patch.object(r2r, "read_protected_json", side_effect=lambda p: json.loads(Path(p).read_text(encoding="utf-8"))),
        ]
        for p in self.patches:
            p.start()
        self.store = Store(self.root)
        self.access_sid = self.store.add_source("r2r", "Private pool invite", f"{r2r.BASE}/promo-pool/access/{TOKEN}")
        self.adapter = r2r.ReasonIIRise(self.store)
        self.adapter.session.cookies = {}
        self.adapter.session.request.side_effect = AssertionError("Unstubbed HTTP forbidden")

    def tearDown(self):
        self.store.db.close()
        for p in reversed(self.patches):
            p.stop()
        self.temp.cleanup()

    def test_recipient_link_accepts_only_verified_access_and_release_paths(self):
        self.assertEqual(r2r.recipient_link(f"{r2r.BASE}/promo-pool/access/{TOKEN}"), ("access", TOKEN))
        self.assertEqual(r2r.recipient_link(f"{r2r.BASE}/promo-pool/release/RRU999"), ("release", "RRU999"))
        for bad in (
            f"http://{r2r.HOST}/promo-pool/access/{TOKEN}",
            f"https://evil.example/promo-pool/access/{TOKEN}",
            f"{r2r.BASE}/api/promo-click/{TOKEN}",
            f"{r2r.BASE}/promo-pool/access/short",
        ):
            self.assertIsNone(r2r.recipient_link(bad))

    def test_imprint_mapping_and_extended_mix_normalization(self):
        self.assertEqual(r2r.normalize_release(release_row(label="Main"))["label"], "Reason II Rise Music")
        self.assertEqual(r2r.normalize_release(release_row(label="Uplift"))["label"], "Reason II Rise: UPLIFT")
        self.assertEqual(r2r.normalize_release(release_row(label="Realms"))["label"], "Reason II Rise: REALMS")
        rel = r2r.normalize_release(release_row())
        self.assertEqual(rel["tracks"][0]["name"], "Example Artist - Example Track (Extended Mix)")
        self.assertEqual(rel["tracks"][0]["files"][0]["type"], "wav")
        self.assertEqual(r2r.normalize_release(release_row(available=False))["tracks"][0]["files"], [])

    def test_catalogue_establishes_session_and_window_includes_upcoming_promos(self):
        rows = [
            release_row("RRU901", "Uplift", RECENT_DATE),
            release_row("R2R902", "Main", FUTURE_DATE),
            release_row("RRR900", "Realms", OLD_DATE),
        ]
        def fake_request(method, url, **kwargs):
            if "/promo-pool/access/" in url:
                self.adapter.session.cookies["r2r_promo_pool"] = "session-token"
                return Response(status=200)
            if url == "/api/dj-releases":
                return Response(data=rows, status=200)
            raise AssertionError(url)
        self.adapter._request = Mock(side_effect=fake_request)
        cat = self.adapter.discover_catalogue()
        self.assertEqual(cat["total"], 3)
        self.assertEqual(cat["available"], 3)
        selected = self.adapter.campaigns(max_age_days=30)
        self.assertEqual(len(selected), 2)
        self.assertNotIn(self.access_sid, selected)

    def test_dry_run_never_calls_dj_support(self):
        sid = self.store.add_source("r2r", "Example", f"{r2r.BASE}/promo-pool/release/RRU999",
                                    remote_id="RRU999", offered_at=RECENT_DATE)
        self.adapter._catalogue = {"RRU999": release_row("RRU999")}
        self.adapter._request = Mock(side_effect=AssertionError("No network during dry run"))
        library = Mock()
        library.matches.return_value = []
        with patch("promo_pipeline.load_exclusions", return_value={}):
            plan = collect_release(self.store, self.adapter, sid, library, dry_run=True)
        self.assertEqual(plan["tracks"][0]["action"], "download")
        self.adapter._request.assert_not_called()

    def test_download_requires_dj_name_and_strips_cookies_on_external_storage(self):
        sid = self.store.add_source("r2r", "Example", f"{r2r.BASE}/promo-pool/release/RRU999",
                                    remote_id="RRU999", offered_at=RECENT_DATE)
        self.adapter.session.cookies["r2r_promo_pool"] = "cookie"
        with patch.object(r2r, "SETTINGS", {}):
            with self.assertRaisesRegex(RuntimeError, "dj_name") as caught:
                self.adapter.download(sid, {"catalogue": "RRU999", "mix": "extended"}, self.root / "out.wav")
            self.assertTrue(getattr(caught.exception, "nothing_sent", False))

        self.adapter._request = Mock(return_value=Response(data={"downloadUrl": "https://storage.example/RRU999.wav"}))
        audio_resp = Response(headers={"Content-Type": "audio/wav", "Content-Length": "9"}, body=b"RIFFaudio")
        with patch.object(r2r.requests, "get", return_value=audio_resp) as ext_get:
            size, _ = self.adapter.download(sid, {"catalogue": "RRU999", "mix": "extended"}, self.root / "out.wav")
        self.assertEqual(size, 9)
        self.assertEqual(self.adapter._request.call_args.kwargs["json"]["djName"], "Example DJ")
        self.assertNotIn("cookies", ext_get.call_args.kwargs)


if __name__ == "__main__":
    unittest.main()
