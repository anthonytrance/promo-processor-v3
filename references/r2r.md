# Reason II Rise private DJ promo pool adapter

Implemented in `scripts/r2r.py`, with network-blocked fixture tests in `scripts/test_r2r.py`.

## Access and catalogue

- Mailed private invite links have the form `https://reason-ii-rise-artist-portal.vercel.app/promo-pool/access/<hex-token>`.
- Opening that access link sets the `r2r_promo_pool` session cookie, stored DPAPI-encrypted in `r2r-session.dpapi`.
- `GET /api/dj-releases` returns the complete JSON catalogue across Reason II Rise Music (`Main`), Reason II Rise: UPLIFT (`Uplift`), and Reason II Rise: REALMS (`Realms`).
- No password or browser is required. Pre-release promos have future `releaseDate` values (`age < 0`), so the 30-day window includes upcoming releases plus releases up to 30 days past `releaseDate`.

## Original downloads

- `POST /api/dj-support` with `{djName, catalogue, mix: "extended"}` records the configured DJ name from `settings.json` (`dj_name`) privately against the release and returns `{"downloadUrl": ...}` for the original extended WAV.
- Dry runs never call `/api/dj-support`.
- External storage URLs are streamed through an unauthenticated client without the `r2r_promo_pool` cookie, rejecting HTML/JSON/text responses and checking byte lengths.
