# RSNT Promo Hub adapter

`scripts/rsnt.py`, offline contracts in `scripts/test_rsnt.py`. Added 2026-11-26.

RSNT Music (labels RSNT, Polaris and Valo) runs its own WordPress promo portal at
`https://rsnt.fi/promos/` ("RSNT Promo Hub", beta 0.16.0 when inspected). Promos
arrive from `promos@rsnt.fi`, weekly. Before this adapter, mail discovery routed only
their footer SoundCloud profile link and listed `rsnt.fi` under "links needing
investigation", so nothing was collected.

## Links and sign-in

- Mail link: `/promos/access/<list>/<promo_id>/<key>/`. The source's `remote_id` is the
  promo id, so a reminder mail and the dashboard page are one source.
- Opening it sets the `rsntp_contact` cookie and redirects to `/promos/<slug>/`. The
  adapter keeps the cookie DPAPI-protected in `rsnt-session.dpapi`. When the cookie
  stops working, it signs in again through the newest still-active access link.
- A signed-in page contains the `action=rsntp_logout` link.
- An access link for an expired promo answers HTTP 410.

## Promo page

- `.rsntp-info` holds:
  - the label logo (alt "RSNT VALO" and so on)
  - the catalogue number (`.rsntp-kicker`)
  - `h1` artist with a `span` title
  - release and "Available until" dates
- `.rsntp-wave-player[data-tracks]` is a JSON array of title, artist and `m:ss` duration.
- Each `.rsntp-track-select[data-player-index]` row holds either "Feedback unlocks
  downloads" or its download buttons.
- The buttons are `admin-post.php?action=rsntp_download&promo_id&track&kind`, with
  `kind=stream` for the MP3 and `kind=download` for the WAV master. The format is read
  from the button label, not the kind.

## Label

Beatport files RSNT and its Valo series under "RSNT". So `label_codes.csv` maps both
catalogue prefixes, RSNT and RSNTV, to "RSNT".

## Feedback gate

The form is `form.rsntp-feedback`, POST to `/wp-admin/admin-post.php`. It sends:

- the hidden fields: `_wpnonce`, `_wp_http_referer`, `action=rsntp_feedback`,
  `promo_id`, `track_signature`
- `best_version`: the track index
- an optional `comment`
- `rating`: `support`, `good` or `not_for_me`

The adapter re-reads the page for a fresh nonce, then posts once:

- `rating=good`, or `support` when the stored feedback is supporting
- the extended mix as best version
- the persisted comment

The proof is the page showing download buttons afterwards. A still-locked page blocks
automatic retries, and 401/403 leaves the feedback retryable.

## Expiry and Backcatalog

About three weeks after release, a promo moves to `/promos/backcatalog/`. It is
searchable with `?q=` and paged with `catalog_page=N`, 12 per page. Each card offers one
ZIP per format (`kind=backcatalog_mp3_zip`, sometimes `backcatalog_wav_zip`) for all
versions.

The adapter downloads the ZIP once into the release's staging folder. It then extracts
the single audio member whose name contains the version, for example
"Max-Q (Extended Mix)".

## Discovery

- Mail discovery routes the access link.
- `rsnt.py catalogue` (the coordinator's catalogue step) registers dashboard promos that
  never arrived by mail. Kaimo K "Messiah" was the first.
- `campaigns()` keeps one source per promo id inside the window, preferring the mailed
  link.

## Commands

- `rsnt.py catalogue`
- `rsnt.py collect SOURCE_ID --dry-run`
- `rsnt.py collect SOURCE_ID --allow-gate`
- `rsnt.py batch [--dry-run] [--allow-gate]`
