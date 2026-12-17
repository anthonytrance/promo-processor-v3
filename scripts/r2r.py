"""Reason II Rise private DJ promo pool (Main, UPLIFT, REALMS).

A mailed private access link (/promo-pool/access/<token>) sets the r2r_promo_pool session cookie.
GET /api/dj-releases returns the complete release catalogue without touching previews or downloads.
POST /api/dj-support records the configured DJ name privately and returns the extended WAV download URL.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import re
from urllib.parse import urljoin, urlsplit

from curl_cffi import requests

from promo_automation import SETTINGS, Store, now
from promo_cloud import protect_json, read_protected_json
from promo_mail import discover
from promo_outcomes import AccessRequired, ReleaseUnavailable
from promo_pipeline import LibraryIndex, collect_release, write_stream

HOST = "reason-ii-rise-artist-portal.vercel.app"
BASE = "https://" + HOST
ACCESS_PATH = re.compile(r"/promo-pool/access/([0-9a-f]{24,128})/?$", re.I)
RELEASE_PATH = re.compile(r"/promo-pool/release/([A-Za-z0-9_-]+)/?$")
REDIRECTS = {301, 302, 303, 307, 308}

# Beatport-verified imprint spellings for the three Reason II Rise sublabels.
IMPRINTS = {
    "main": "Reason II Rise Music",
    "uplift": "Reason II Rise: UPLIFT",
    "realms": "Reason II Rise: REALMS",
}


def secure_url(parsed):
    try:
        return (parsed.scheme == "https" and parsed.port in (None, 443)
                and parsed.username is None and parsed.password is None)
    except ValueError:
        return False


def recipient_link(url):
    try:
        parsed = urlsplit(url)
    except ValueError:
        return None
    if not secure_url(parsed) or (parsed.hostname or "").lower() != HOST:
        return None
    match = ACCESS_PATH.fullmatch(parsed.path)
    if match:
        return "access", match.group(1)
    match = RELEASE_PATH.fullmatch(parsed.path)
    if match:
        return "release", match.group(1)
    return None


def imprint_name(raw_label):
    cleaned = (raw_label or "").strip()
    if not cleaned:
        return "Reason II Rise Music"
    mapped = IMPRINTS.get(cleaned.casefold())
    if mapped:
        return mapped
    if cleaned.casefold().startswith("reason ii rise"):
        return cleaned
    return "Reason II Rise: " + cleaned


def release_age_days(date_str):
    """Days since YYYY-MM-DD releaseDate; negative for upcoming pre-release promos."""
    try:
        stamp = datetime.strptime((date_str or "")[:10], "%Y-%m-%d").replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - stamp).total_seconds() / 86400
    except ValueError:
        return None


def normalize_release(item):
    if not isinstance(item, dict) or not item.get("catalogue") or not item.get("title"):
        raise RuntimeError("Reason II Rise release schema changed")
    catalogue = str(item["catalogue"]).strip()
    artist = (item.get("artist") or "").strip()
    title = (item.get("title") or "").strip()
    label = imprint_name(item.get("label"))
    dl = item.get("download") or {}
    mix = (dl.get("mix") or "extended").strip().lower()
    if mix == "extended" and not re.search(r"\([^)]*(?:extended|mix|remix|edit|dub)\b", title, re.I):
        full_title = f"{title} (Extended Mix)"
    else:
        full_title = title
    name = f"{artist} - {full_title}" if artist else full_title
    files = [{"id": f"{catalogue}-{mix}", "catalogue": catalogue, "mix": mix, "type": "wav"}] if dl.get("available") else []
    return {
        "title": f"{artist} - {title}" if artist else title,
        "label": label,
        "catalogue": catalogue,
        "release_date": item.get("releaseDate"),
        "gated": False,
        "tracks": [{
            "name": name,
            "artist": artist or None,
            "title": full_title,
            "label": label,
            "catalogue": catalogue,
            "duration": None,
            "files": files,
        }],
    }


class ReasonIIRise:
    platform = "r2r"

    def __init__(self, store):
        self.store, self.calls = store, 0
        self.session = requests.Session(impersonate="chrome124")
        self.session_path = store.root / "r2r-session.dpapi"
        self.catalogue_path = store.root / "r2r-catalogue.dpapi"
        self._catalogue = None
        if self.session_path.exists():
            saved = read_protected_json(self.session_path)
            self.session.cookies.update(saved.get("cookies", {}))

    def _save_session(self):
        protect_json(self.session_path, {"cookies": dict(self.session.cookies)})

    def _request(self, method, url, **kwargs):
        url = urljoin(BASE, url)
        parsed = urlsplit(url)
        if not secure_url(parsed) or (parsed.hostname or "").lower() != HOST:
            raise RuntimeError("Reason II Rise request left its verified host")
        self.calls += 1
        try:
            return self.session.request(method, url, allow_redirects=False, timeout=kwargs.pop("timeout", 60), **kwargs)
        except Exception:
            raise RuntimeError("Reason II Rise request failed; protected details suppressed") from None

    def _establish_session(self):
        """Open the latest stored private /promo-pool/access/<token> link to set r2r_promo_pool cookie."""
        rows = self.store.db.execute(
            "SELECT id FROM sources WHERE platform=? ORDER BY discovered_at DESC, id DESC", (self.platform,)).fetchall()
        for (sid,) in rows:
            url = self.store.source_url(sid)
            target = recipient_link(url)
            if not target or target[0] != "access":
                continue
            self.store.event(sid, "login", "intent", platform=self.platform,
                             platform_effect="opens private promo pool access link to refresh session cookie")
            self.store.sync_logs()
            response = self._request("GET", url)
            try:
                if response.status_code in {200, *REDIRECTS} and self.session.cookies.get("r2r_promo_pool"):
                    self._save_session()
                    self.store.event(sid, "login", "confirmed", platform=self.platform)
                    return True
            finally:
                response.close()
        return False

    def discover_catalogue(self):
        if not self.session_path.exists() or not self.session.cookies.get("r2r_promo_pool"):
            if not self._establish_session():
                raise AccessRequired("Reason II Rise has no saved promo-pool access link or session")
        self.store.event(None, "catalogue", "intent", platform=self.platform,
                         platform_effect="read private DJ promo pool release catalogue")
        self.store.sync_logs()
        response = self._request("GET", "/api/dj-releases")
        if response.status_code in {401, 403, *REDIRECTS}:
            status = response.status_code
            response.close()
            self.session.cookies.clear()
            if self._establish_session():
                response = self._request("GET", "/api/dj-releases")
            else:
                raise AccessRequired(f"Reason II Rise catalogue HTTP {status}; access link needs refresh")
        try:
            if response.status_code != 200:
                raise RuntimeError(f"Reason II Rise catalogue HTTP {response.status_code}")
            rows = response.json()
        finally:
            response.close()
        if not isinstance(rows, list) or not rows:
            raise RuntimeError("Reason II Rise catalogue returned unexpected or empty data")
        by_cat = {str(item["catalogue"]).strip(): item for item in rows if isinstance(item, dict) and item.get("catalogue")}
        protect_json(self.catalogue_path, by_cat)
        self._catalogue = by_cat
        sources = []
        for cat, item in by_cat.items():
            if not (item.get("download") or {}).get("available"):
                continue
            label = imprint_name(item.get("label"))
            title = f"{(item.get('artist') or '').strip()} - {(item.get('title') or '').strip()} [{label}]".strip(" -")
            url = f"{BASE}/promo-pool/release/{cat}"
            sid = self.store.add_source(self.platform, title, url, remote_id=cat, offered_at=item.get("releaseDate"))
            row = self.store.db.execute("SELECT metadata FROM sources WHERE id=?", (sid,)).fetchone()
            metadata = json.loads(row[0] or "{}")
            metadata.update(offered_at=item.get("releaseDate"), catalogue_title=title, sublabel=item.get("label"))
            self.store.db.execute("UPDATE sources SET metadata=? WHERE id=?", (json.dumps(metadata), sid))
            self.store.db.commit()
            sources.append(sid)
        self.store.event(None, "catalogue", "inspected", platform=self.platform, total=len(rows), available=len(sources))
        return {"total": len(rows), "available": len(sources), "sources": sources}

    def _load_catalogue(self, refresh=False):
        if not refresh and self._catalogue is not None:
            return self._catalogue
        if not refresh and self.catalogue_path.exists():
            self._catalogue = read_protected_json(self.catalogue_path)
            return self._catalogue
        self.discover_catalogue()
        return self._catalogue or {}

    def snapshot(self, source_id, refresh=False):
        row = self.store.db.execute("SELECT remote_id FROM sources WHERE id=? AND platform=?",
                                    (source_id, self.platform)).fetchone()
        if not row:
            raise ValueError("Not a known Reason II Rise source")
        target = recipient_link(self.store.source_url(source_id))
        if not target or target[0] != "release":
            raise ValueError("Not a Reason II Rise release source")
        cat = row["remote_id"] or target[1]
        catalogue = self._load_catalogue(refresh=refresh)
        item = catalogue.get(cat)
        if item is None and not refresh:
            catalogue = self._load_catalogue(refresh=True)
            item = catalogue.get(cat)
        if item is None:
            raise ReleaseUnavailable(f"Reason II Rise release {cat} is no longer in the promo pool")
        protect_json(self.store.root / f"r2r-{source_id}.dpapi", item)
        return item

    def release(self, source_id):
        return normalize_release(self.snapshot(source_id))

    @staticmethod
    def extension(file):
        return "." + file.get("type", "wav")

    def unlock(self, source_id, release):
        return  # download() posts DJ name to /api/dj-support to receive the WAV download URL

    def download(self, source_id, file, destination):
        dj_name = (SETTINGS.get("dj_name") or "").strip()
        if not dj_name:
            error = RuntimeError("Set dj_name in promo-processor settings.json before downloading from Reason II Rise")
            error.nothing_sent = True
            raise error
        if not self.session.cookies.get("r2r_promo_pool"):
            if not self._establish_session():
                raise AccessRequired("Reason II Rise session missing before download")
        cat = file["catalogue"]
        mix = file.get("mix", "extended")
        self.store.event(source_id, "platform_download", "intent", platform=self.platform, catalogue=cat, mix=mix,
                         platform_effect="records DJ name as supporter and requests original extended WAV URL")
        self.store.sync_logs()
        response = self._request("POST", "/api/dj-support",
                                 json={"djName": dj_name, "catalogue": cat, "mix": mix},
                                 headers={"Accept": "application/json", "Content-Type": "application/json",
                                          "Referer": BASE + "/promo-pool"})
        try:
            if response.status_code in {401, 403}:
                raise AccessRequired(f"Reason II Rise download support HTTP {response.status_code}; session expired")
            if response.status_code != 200:
                raise RuntimeError(f"Reason II Rise download support HTTP {response.status_code}")
            result = response.json()
            download_url = (result.get("downloadUrl") or "").strip() if isinstance(result, dict) else ""
            if not download_url:
                raise RuntimeError("Reason II Rise /api/dj-support returned no downloadUrl")
        finally:
            response.close()

        url = urljoin(BASE, download_url)
        for _ in range(5):
            parsed = urlsplit(url)
            if not secure_url(parsed):
                raise RuntimeError("Reason II Rise download URL is not a safe HTTPS address")
            self.calls += 1
            same_host = (parsed.hostname or "").lower() == HOST
            try:
                if same_host:
                    resp = self.session.get(url, stream=True, allow_redirects=False, timeout=900)
                else:
                    # External signed storage: never send r2r_promo_pool cookies off-host.
                    resp = requests.get(url, impersonate="chrome124", stream=True, allow_redirects=False, timeout=900)
            except Exception:
                raise RuntimeError("Reason II Rise audio download failed; signed URL suppressed") from None
            if resp.status_code in REDIRECTS:
                target = urljoin(url, resp.headers.get("Location", ""))
                resp.close()
                url = target
                continue
            try:
                if resp.status_code != 200:
                    raise RuntimeError(f"Reason II Rise audio HTTP {resp.status_code}")
                ctype = (resp.headers.get("Content-Type") or "").lower()
                if any(bad in ctype for bad in ("html", "json", "text/")):
                    raise RuntimeError("Reason II Rise returned a page instead of audio")
                size = int(resp.headers.get("Content-Length") or 0) or None
                return write_stream(resp.iter_content(1 << 20), destination, size, tolerance=0)
            finally:
                resp.close()
        raise RuntimeError("Reason II Rise audio download exceeded redirect limit")

    def campaigns(self, max_age_days=30):
        selected = []
        for row in self.store.db.execute(
                "SELECT id, metadata FROM sources WHERE platform=? ORDER BY discovered_at, id", (self.platform,)).fetchall():
            target = recipient_link(self.store.source_url(row["id"]))
            if not target or target[0] != "release":
                continue
            offered = json.loads(row["metadata"] or "{}").get("offered_at")
            age = release_age_days(offered)
            if age is not None and age <= max_age_days:
                selected.append(row["id"])
        return selected

    def batch(self, dry_run=False, allow_gate=False, max_age_days=30):
        catalogue = self.discover_catalogue()
        library, report = LibraryIndex(self.store), []
        for sid in self.campaigns(max_age_days):
            try:
                summary = collect_release(self.store, self, sid, library, dry_run=dry_run, allow_gate=allow_gate)
                report.append({"source_id": sid, **summary})
            except Exception as error:
                self.store.event(sid, "batch", "release_failed", platform=self.platform, error=str(error)[:200])
                report.append({"source_id": sid, "result": "failed: " + str(error)[:160]})
        self.store.sync_logs(force=True)
        return {"releases": report, "catalogue": catalogue, "http_requests": self.calls}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    mail = sub.add_parser("discover-mail")
    mail.add_argument("--since", default="30d")
    sub.add_parser("catalogue")
    collect = sub.add_parser("collect")
    collect.add_argument("source_id")
    collect.add_argument("--dry-run", action="store_true")
    collect.add_argument("--max-assets", type=int)
    batch = sub.add_parser("batch")
    batch.add_argument("--max-age-days", type=int, default=30)
    batch.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    store = Store()
    try:
        adapter = ReasonIIRise(store)
        if args.command == "discover-mail":
            result = discover(store, args.since, [adapter.platform])
        elif args.command == "catalogue":
            result = adapter.discover_catalogue()
        elif args.command == "collect":
            result = collect_release(store, adapter, args.source_id, LibraryIndex(store),
                                     dry_run=args.dry_run, allow_gate=True, max_assets=args.max_assets)
            store.sync_logs(force=True)
        else:
            result = adapter.batch(args.dry_run, True, args.max_age_days)
        print(json.dumps(result, ensure_ascii=False, indent=2))
    finally:
        store.db.close()


if __name__ == "__main__":
    main()
