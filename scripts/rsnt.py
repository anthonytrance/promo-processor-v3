"""RSNT Promo Hub (rsnt.fi/promos): the RSNT, Polaris and Valo labels' own WordPress promo portal.

Each promo mail carries a personal access link, /promos/access/<list>/<promo_id>/<key>/, which signs the recipient in
(cookie rsntp_contact) and opens the promo page. Downloads stay locked until one feedback choice is sent; the page's
own form (admin-post.php, action rsntp_feedback) is posted once and its wording persisted first. About three weeks
after release a promo expires (the access link answers 410) and moves to the Backcatalog, which offers one ZIP per
format, often MP3 only. The dashboard lists active promos, also ones whose mail never arrived.
Links and the cookie stay DPAPI protected. Protocol notes: references/rsnt.md.
"""
import argparse
import json
import random
import re
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs, quote, urljoin, urlsplit

from bs4 import BeautifulSoup
from curl_cffi import requests

from promo_automation import Store, now
from promo_cloud import FEEDBACK_CLOSERS, FEEDBACK_OPENERS, RATING_RANGE, catalogue_label, protect_json, read_protected_json
from promo_mail import newest_offer_age
from promo_outcomes import ReleaseUnavailable
from promo_pipeline import LibraryIndex, collect_release, normalized, version_kind, write_stream

HOST = "rsnt.fi"
BASE = "https://rsnt.fi/promos/"
POST = "https://rsnt.fi/wp-admin/admin-post.php"
ACCESS = re.compile(r"/promos/access/(\d+)/(\d+)/([0-9a-f]{32,128})/?")
SLUG = re.compile(r"/promos/([a-z0-9][a-z0-9-]{0,150})/?")
NOT_PROMOS = {"access", "my-feedback", "received-feedback", "history", "backcatalog", "charts", "subscriptions",
              "profile", "license", "privacy", "terms", "unsubscribe"}
AUDIO = (".wav", ".aif", ".aiff", ".flac", ".mp3")


class LoginRequired(RuntimeError):
    pass


def link_kind(url):
    """('access', promo_id) for a mailed access link, ('page', slug) for a dashboard promo page, else None."""
    p = urlsplit(url)
    if p.scheme != "https" or p.hostname != HOST or p.username or p.password or p.port not in (None, 443):
        return None
    if m := ACCESS.fullmatch(p.path):
        return "access", m[2]
    if (m := SLUG.fullmatch(p.path)) and m[1] not in NOT_PROMOS:
        return "page", m[1]
    return None


def _download_link(href):
    """(promo_id, track index, kind) of a portal download control; anything else is not a download."""
    p = urlsplit(href)
    q = parse_qs(p.query)
    if (p.scheme, p.hostname, p.path) != ("https", HOST, "/wp-admin/admin-post.php") or q.get("action") != ["rsntp_download"]:
        return None
    try:
        return q["promo_id"][0], int(q["track"][0]), q["kind"][0]
    except (KeyError, ValueError):
        raise RuntimeError("RSNT download control changed; inspect before downloading") from None


def _format(kind):
    kind = kind.lower()
    return "wav" if "wav" in kind else "mp3" if "mp3" in kind else None


def parse_promo(html, page_url):
    soup = BeautifulSoup(html, "html.parser")
    heading = soup.select_one(".rsntp-info h1")
    player = soup.select_one(".rsntp-wave-player[data-tracks]")
    if heading is None or player is None:
        raise RuntimeError("RSNT promo page schema changed")
    title_tag = heading.select_one("span")
    title = title_tag.get_text(" ", strip=True) if title_tag else ""
    if title_tag:
        title_tag.extract()
    artist = heading.get_text(" ", strip=True)
    logo = soup.select_one(".rsntp-info img.rsntp-label-logo")
    label = (logo.get("alt") or "").strip() if logo else None
    catalog = soup.select_one(".rsntp-info .rsntp-kicker")
    data = {}
    for cell in soup.select(".rsntp-data > div"):
        small = cell.select_one("small")
        if small:
            key = small.get_text(" ", strip=True).lower()
            small.extract()
            data[key] = cell.get_text(" ", strip=True)
    try:
        listed = json.loads(player["data-tracks"])
    except ValueError:
        raise RuntimeError("RSNT track list is not readable") from None
    form = soup.select_one("form.rsntp-feedback")
    promo_id = None
    if form is not None and form.select_one("input[name=promo_id]"):
        promo_id = form.select_one("input[name=promo_id]").get("value")
    tracks = []
    for index, item in enumerate(listed):
        row = soup.select_one(f'.rsntp-track-select[data-player-index="{index}"]')
        if row is None or not item.get("title"):
            raise RuntimeError("RSNT track rows do not match the track list")
        files = []
        for a in row.select(".rsntp-downloads a[href]"):
            control = _download_link(urljoin(page_url, a["href"]))
            if control is None:
                continue
            promo_id = promo_id or control[0]
            # The kind names the route (stream = MP3, download = WAV master); the button says the format.
            kind = _format(a.get("aria-label") or a.get_text(" ", strip=True))
            if control[1] != index or kind is None or "zip" in control[2].lower():
                continue
            files.append({"id": f"{index}:{control[2]}", "type": kind, "url": urljoin(page_url, a["href"])})
        tracks.append({"name": (item.get("artist") or artist) + " - " + item["title"], "artist": item.get("artist") or artist,
                       "index": index, "files": files, "locked": bool(row.select_one(".rsntp-download-lock")),
                       "duration": item.get("duration")})
    if not tracks:
        raise RuntimeError("RSNT promo page lists no tracks")
    gated = all(t["locked"] and not t["files"] for t in tracks)
    feedback = None
    if gated:
        if form is None or form.get("action") != POST:
            raise RuntimeError("RSNT downloads are locked but the feedback form changed; inspect before submitting")
        fields = {i.get("name"): i.get("value") or "" for i in form.select("input[type=hidden]")}
        names = {i.get("name") for i in form.select("input, select, textarea")}
        ratings = {i.get("value") for i in form.select("input[name=rating]")}
        versions = {o.get("value") for o in form.select("select[name=best_version] option")}
        if (fields.get("action") != "rsntp_feedback" or not {"_wpnonce", "promo_id", "rating", "comment"} <= names
                or not {"good", "support"} <= ratings or "best_version" in names and not
                {str(t["index"]) for t in tracks} <= versions):
            raise RuntimeError("RSNT feedback form changed; inspect before submitting")
        feedback = {"fields": fields, "best_version": "best_version" in names}
        for track in tracks:
            # Formats appear only after feedback; download() then reads this track's real control, WAV first.
            track["files"] = [{"id": f"{track['index']}:after-feedback", "type": "wav", "after_feedback": True}]
    elif not any(t["files"] for t in tracks):
        raise RuntimeError("RSNT page shows neither downloads nor its feedback lock; inspect the page")
    for track in tracks:
        track.pop("locked")
    catalog = catalog.get_text(" ", strip=True) if catalog else None
    # Beatport files RSNT and its Valo series (RSNTV) under "RSNT"; the page logo says "RSNT VALO".
    return {"title": artist + " - " + title, "label": catalogue_label(catalog) or label, "catalog": catalog,
            "release_date": data.get("release"), "available_until": data.get("available until"),
            "promo_id": promo_id, "gated": gated, "feedback": feedback, "tracks": tracks, "page": page_url}


def parse_backcatalog(html, promo_id):
    """The Backcatalog card of one promo: its tracks and ZIP downloads, or None when this page does not list it."""
    soup = BeautifulSoup(html, "html.parser")
    for card in soup.select(".rsntp-backcatalog-body"):
        select = card.select_one(f'select[id="backcatalog-version-{promo_id}"]')
        if select is None:
            continue
        artist, title = card.select_one("h2"), card.select_one("h3")
        catalog = card.select_one(".rsntp-backcatalog-eyebrow")
        names = [o.get_text(" ", strip=True) for o in select.select("option")]
        zips = []
        for a in card.select(".rsntp-backcatalog-downloads a[href]"):
            control = _download_link(a["href"])
            if control and control[0] == promo_id and "zip" in control[2] and _format(control[2]):
                zips.append({"type": _format(control[2]), "kind": control[2], "url": a["href"]})
        if artist is None or title is None or not names:
            raise RuntimeError("RSNT Backcatalog card changed")
        if not zips:
            raise ReleaseUnavailable("RSNT promo expired and its Backcatalog entry offers no download")
        artist = artist.get_text(" ", strip=True)
        tracks = [{"name": artist + " - " + name, "artist": artist, "index": i,
                   "files": [{"id": f"{i}:{z['kind']}", "type": z["type"], "url": z["url"], "zip": True,
                              "member": name} for z in zips]} for i, name in enumerate(names)]
        catalog = catalog.get_text(" ", strip=True) if catalog else None
        return {"title": artist + " - " + title.get_text(" ", strip=True), "label": catalogue_label(catalog),
                "catalog": catalog, "promo_id": promo_id,
                "gated": False, "feedback": None, "tracks": tracks, "backcatalog": True}
    return None


def zip_member(names, wanted):
    """The one audio member whose file name carries the track's mix name, e.g. 'Max-Q (Extended Mix)'."""
    key = normalized(wanted)
    audio = [n for n in names if n.lower().endswith(AUDIO) and not n.startswith("__MACOSX/")]
    hits = [n for n in audio if key in normalized(n.rsplit("/", 1)[-1].rsplit(".", 1)[0])]
    if len(hits) != 1:
        raise RuntimeError(f"RSNT ZIP has {len(hits)} files for one track; inspect before delivery")
    return hits[0]


class RSNT:
    def __init__(self, store):
        self.store, self.calls = store, 0
        self.session = requests.Session(impersonate="chrome")
        self._cookie_loaded = False

    # --- session -----------------------------------------------------------------------------------------------
    def _session_path(self):
        return self.store.root / "rsnt-session.dpapi"

    def _load_cookie(self):
        if not self._cookie_loaded:
            self._cookie_loaded = True
            path = self._session_path()
            if path.exists():
                for name, value in read_protected_json(path).items():
                    self.session.cookies.set(name, value, domain=HOST)

    def _save_cookie(self):
        value = self.session.cookies.get("rsntp_contact", domain=HOST) or self.session.cookies.get("rsntp_contact")
        if value:
            protect_json(self._session_path(), {"rsntp_contact": value})

    def _get(self, url, **kwargs):
        self._load_cookie()
        self.calls += 1
        try:
            response = self.session.get(url, timeout=kwargs.pop("timeout", 60), **kwargs)
        except Exception as error:
            raise RuntimeError("RSNT request failed: " + type(error).__name__) from None
        final = urlsplit(response.url)
        if final.scheme != "https" or final.hostname != HOST:
            response.close()
            raise RuntimeError("RSNT redirected off its own site")
        return response

    def _signed_in(self, html):
        return "action=rsntp_logout" in html

    def ensure_login(self):
        """A working portal cookie, from the saved one or from the newest still-active mailed access link."""
        response = self._get(BASE)
        try:
            if response.status_code == 200 and self._signed_in(response.text):
                return
        finally:
            response.close()
        rows = self.store.db.execute("SELECT id FROM sources WHERE platform='rsnt' ORDER BY discovered_at DESC").fetchall()
        for (sid,) in rows:
            url = self.store.source_url(sid)
            if (link_kind(url) or ("",))[0] != "access":
                continue
            response = self._get(url)
            try:
                if response.status_code == 200 and self._signed_in(response.text):
                    self._save_cookie()
                    return
            finally:
                response.close()
        raise LoginRequired("RSNT: no mailed access link still signs in; a new promo mail renews it")

    # --- discovery ---------------------------------------------------------------------------------------------
    def discover_catalogue(self):
        """Register the dashboard's active promos; a mailed source for the same promo id keeps its own link."""
        self.ensure_login()
        response = self._get(BASE)
        try:
            soup = BeautifulSoup(response.text, "html.parser")
        finally:
            response.close()
        pages = {}
        for a in soup.select("a[href]"):
            href = urljoin(BASE, a["href"])
            kind = link_kind(href)
            if kind and kind[0] == "page" and kind[1] not in pages:
                pages[kind[1]] = href
        added = 0
        for slug, href in pages.items():
            if self.store.db.execute("SELECT 1 FROM sources WHERE platform='rsnt' AND "
                                     "json_extract(metadata,'$.slug')=?", (slug,)).fetchone():
                continue
            release = self._page(href)
            known = self.store.db.execute("SELECT id FROM sources WHERE platform='rsnt' AND remote_id=?",
                                          (release["promo_id"],)).fetchone() if release["promo_id"] else None
            if known:
                # Mailed already: remember the slug so the page is not opened again next run.
                self.store.db.execute("UPDATE sources SET metadata=json_set(metadata,'$.slug',?) WHERE id=?", (slug, known[0]))
                self.store.db.commit()
                continue
            self.store.add_source("rsnt", "RSNT dashboard: " + release["title"], href,
                                  remote_id=release["promo_id"] or "slug:" + slug, slug=slug,
                                  catalogue_seen=now(), release_date=release.get("release_date"))
            added += 1
        return {"active_promos": len(pages), "new_sources": added}

    def offer_age(self, source_id):
        """Mail age, else days since the dashboard first listed it."""
        age = newest_offer_age(self.store, source_id)
        if age is not None:
            return age
        row = self.store.db.execute("SELECT discovered_at FROM sources WHERE id=?", (source_id,)).fetchone()
        try:
            moment = datetime.fromisoformat(row[0].replace("Z", "+00:00"))
        except (TypeError, ValueError, AttributeError):
            return None
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - moment).total_seconds() / 86400

    def campaigns(self, max_age_days=30):
        """One source per promo id inside the window, the mailed link first."""
        best = {}
        for sid, remote, discovered in self.store.db.execute(
                "SELECT id,remote_id,discovered_at FROM sources WHERE platform='rsnt' ORDER BY discovered_at,id").fetchall():
            kind = link_kind(self.store.source_url(sid))
            age = self.offer_age(sid) if kind else None
            if age is None or age > max_age_days:
                continue
            key = remote or sid
            if key not in best or (kind[0] == "access" and best[key][1] != "access"):
                best[key] = (sid, kind[0])
        return [sid for sid, _ in best.values()]

    # --- release -----------------------------------------------------------------------------------------------
    def _page(self, url):
        response = self._get(url)
        try:
            if response.status_code in (404, 410):
                raise ReleaseUnavailable(f"RSNT promo link answered HTTP {response.status_code}")
            if response.status_code != 200:
                raise RuntimeError(f"RSNT promo page answered HTTP {response.status_code}")
            if not self._signed_in(response.text):
                raise LoginRequired("RSNT page did not sign the recipient in")
            if link_kind(url)[0] == "access":
                self._save_cookie()
            return parse_promo(response.text, response.url)
        finally:
            response.close()

    def _backcatalog(self, source_id, promo_id):
        """An expired promo from the Backcatalog, searched by title first, then page by page."""
        self.ensure_login()
        subject = self.store.db.execute("SELECT subject FROM sources WHERE id=?", (source_id,)).fetchone()[0]
        title = re.sub(r"^(?:PROMO:|RSNT dashboard:)\s*", "", subject, flags=re.I).rsplit(" - ", 1)[-1].strip()
        urls = [BASE + "backcatalog/?q=" + quote(title)] if title else []
        urls += [BASE + f"backcatalog/?q&label&genre&year&sort=newest&catalog_page={n}" for n in range(1, 16)]
        for url in urls:
            response = self._get(url)
            try:
                if response.status_code != 200:
                    raise RuntimeError(f"RSNT Backcatalog answered HTTP {response.status_code}")
                found = parse_backcatalog(response.text, promo_id)
                last = "catalog_page=" in url and "Next" not in response.text
            finally:
                response.close()
            if found:
                return found
            if last:
                break
        raise ReleaseUnavailable("RSNT promo expired and is not in the Backcatalog")

    def snapshot(self, source_id, refresh=False):
        row = self.store.db.execute("SELECT * FROM sources WHERE id=? AND platform='rsnt'", (source_id,)).fetchone()
        if row is None:
            raise ValueError("Unknown RSNT source")
        url = self.store.source_url(source_id)
        kind = link_kind(url)
        if kind is None:
            raise ValueError("Expected an RSNT promo access link or promo page")
        path = self.store.root / f"rsnt-{source_id}.dpapi"
        if path.exists() and not refresh:
            return read_protected_json(path)
        self.store.event(source_id, "view", "intent", platform_effect="recipient promo page; may mark it seen")
        self.store.sync_logs()
        if kind[0] == "page":
            self.ensure_login()
        try:
            release = self._page(url)
        except ReleaseUnavailable:
            promo_id = row["remote_id"] if row["remote_id"] and row["remote_id"].isdecimal() else None
            if promo_id is None:
                raise
            release = self._backcatalog(source_id, promo_id)
        protect_json(path, release)
        self.store.event(source_id, "view", "inspected", tracks=len(release["tracks"]), gated=release["gated"],
                         backcatalog=bool(release.get("backcatalog")))
        self.store.sync_logs()
        return release

    def release(self, source_id):
        return self.snapshot(source_id)

    @staticmethod
    def extension(file):
        return "." + file["type"]

    # --- feedback ----------------------------------------------------------------------------------------------
    def choose_feedback(self, source_id, release):
        """Persist rating and wording before any submission so a retry reuses exactly the same text."""
        row = self.store.db.execute("SELECT * FROM feedback WHERE source_id=?", (source_id,)).fetchone()
        if row:
            return row
        rng = random.Random(source_id + "|" + (release["title"] or ""))
        comment = rng.choice(FEEDBACK_OPENERS) + ", " + rng.choice(FEEDBACK_CLOSERS)
        self.store.db.execute("INSERT INTO feedback VALUES(?,?,?,?,?,?,NULL)",
                              (source_id, rng.randint(*RATING_RANGE), comment, 0, "pending", now()))
        self.store.db.commit()
        return self.store.db.execute("SELECT * FROM feedback WHERE source_id=?", (source_id,)).fetchone()

    def unlock(self, source_id, release):
        """Post the page's own form once: 'Good' (or 'Support' when supporting), best version, comment."""
        row = self.choose_feedback(source_id, release)
        if row["status"] == "submitted":
            return
        if row["status"] != "pending":
            raise RuntimeError("Previous RSNT feedback has an uncertain outcome; inspect before retrying")
        current = self.snapshot(source_id, refresh=True)  # a fresh form nonce
        if not current["gated"]:
            self.store.db.execute("UPDATE feedback SET status='submitted',submitted_at=? WHERE source_id=?", (now(), source_id))
            self.store.db.commit()
            self.store.event(source_id, "feedback", "not_needed", note="downloads were already unlocked")
            return
        favourite = next((t for t in current["tracks"] if version_kind(t["name"]) == "extended"), current["tracks"][0])
        form = dict(current["feedback"]["fields"])
        form.update(comment=row["comment"], rating="support" if row["supporting"] else "good")
        if current["feedback"]["best_version"]:
            form["best_version"] = str(favourite["index"])
        self.store.db.execute("UPDATE feedback SET status='submitting' WHERE source_id=?", (source_id,))
        self.store.db.commit()
        self.store.event(source_id, "feedback", "intent", platform="rsnt", rating=form["rating"],
                         comment=row["comment"], favourite=favourite["name"],
                         platform_effect="unlocks downloads, visible to the label")
        self.store.sync_logs()
        self.calls += 1
        try:
            response = self.session.post(POST, data=form, timeout=60, allow_redirects=False,
                                         headers={"Referer": current["page"], "Origin": "https://" + HOST})
        except Exception as error:
            self.store.event(source_id, "feedback", "uncertain", error=type(error).__name__)
            raise RuntimeError("RSNT feedback request failed: " + type(error).__name__) from None
        try:
            status = response.status_code
        finally:
            response.close()
        if status in (401, 403):
            self.store.db.execute("UPDATE feedback SET status='pending' WHERE source_id=?", (source_id,))
            self.store.db.commit()
            self.store.event(source_id, "feedback", "refused", http=status)
            raise LoginRequired(f"RSNT refused the feedback (HTTP {status}); nothing was accepted")
        if status not in (200, 302, 303):
            self.store.event(source_id, "feedback", "uncertain", http=status)
            raise RuntimeError(f"RSNT feedback answered HTTP {status}; inspect before retrying")
        after = self.snapshot(source_id, refresh=True)
        if after["gated"] or not any(f.get("url") for t in after["tracks"] for f in t["files"]):
            self.store.event(source_id, "feedback", "uncertain", http=status, note="page still shows no downloads")
            raise RuntimeError("RSNT still shows no downloads after feedback; inspect before retrying")
        self.store.db.execute("UPDATE feedback SET status='submitted',submitted_at=? WHERE source_id=?", (now(), source_id))
        self.store.db.commit()
        self.store.event(source_id, "feedback", "submitted", platform="rsnt", http=status)
        self.store.sync_logs()

    # --- download ----------------------------------------------------------------------------------------------
    def _stream(self, url, destination):
        response = self._get(url, timeout=900, stream=True, allow_redirects=False)
        try:
            if response.status_code != 200:
                raise RuntimeError(f"RSNT download answered HTTP {response.status_code}; inspect the gate")
            if any(k in response.headers.get("Content-Type", "").lower() for k in ("html", "json")):
                raise RuntimeError("RSNT returned a page instead of audio; inspect before retrying")
            return write_stream(response.iter_content(1 << 20), destination,
                                int(response.headers.get("Content-Length") or 0), tolerance=0)
        finally:
            response.close()

    def download(self, source_id, file, destination):
        if file.get("after_feedback"):
            index = int(file["id"].split(":", 1)[0])
            current = self.snapshot(source_id)
            if current["gated"]:
                current = self.snapshot(source_id, refresh=True)
            offered = next((t["files"] for t in current["tracks"] if t["index"] == index), [])
            offered = [f for f in offered if f.get("url")]
            if not offered:
                raise RuntimeError("RSNT offers no download for this track after feedback")
            file = next((f for f in offered if f["type"] == "wav"), offered[0])
        if not file.get("zip"):
            return self._stream(file["url"], destination)
        # One ZIP per format holds every version; it is fetched once into the release's staging folder.
        destination = Path(destination)
        package = destination.parent / f".rsnt-{file['id'].split(':', 1)[1]}.zip"
        if not package.exists():
            self._stream(file["url"], package)
        with zipfile.ZipFile(package) as archive:
            member = zip_member(archive.namelist(), file["member"])
            with archive.open(member) as source:
                return write_stream(iter(lambda: source.read(1 << 20), b""), destination,
                                    archive.getinfo(member).file_size, tolerance=0)

    def batch(self, dry_run=False, allow_gate=False, max_age_days=30):
        library, report = LibraryIndex(self.store), []
        for sid in self.campaigns(max_age_days):
            subject = self.store.db.execute("SELECT subject FROM sources WHERE id=?", (sid,)).fetchone()[0]
            try:
                report.append({"source_id": sid, **collect_release(self.store, self, sid, library, dry_run=dry_run,
                                                                   allow_gate=allow_gate)})
            except Exception as error:
                self.store.event(sid, "batch", "release_failed", error=str(error)[:160])
                report.append({"source_id": sid, "release": subject, "error": str(error)[:160]})
        self.store.sync_logs(force=True)
        return {"releases": report, "http_requests": self.calls}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("catalogue")
    collect = sub.add_parser("collect")
    collect.add_argument("source_id")
    collect.add_argument("--dry-run", action="store_true")
    collect.add_argument("--allow-gate", action="store_true", help="send the feedback that unlocks downloads")
    batch = sub.add_parser("batch")
    batch.add_argument("--dry-run", action="store_true")
    batch.add_argument("--allow-gate", action="store_true")
    batch.add_argument("--max-age-days", type=int, default=30)
    args = parser.parse_args()
    store = Store()
    try:
        adapter = RSNT(store)
        if args.command == "catalogue":
            result = adapter.discover_catalogue()
        elif args.command == "collect":
            result = collect_release(store, adapter, args.source_id, LibraryIndex(store), dry_run=args.dry_run,
                                     allow_gate=args.allow_gate)
            store.sync_logs(force=True)
        else:
            result = adapter.batch(args.dry_run, args.allow_gate, args.max_age_days)
        print(json.dumps(result, ensure_ascii=False, indent=2))
    finally:
        store.db.close()


if __name__ == "__main__":
    main()
