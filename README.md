# SnapFrame

Photo frame add-on for Home Assistant: an old iPad opens a web page that shows a slideshow of the
photos in HA's media folder. Forked from [emo546/ha-snapframe](https://github.com/emo546/ha-snapframe)
3.1.3 (MIT, see `LICENSE`) and cut down to what a house box should run.

## Install

Add `https://github.com/kydonian/ha-snapframe` in Settings → Add-ons → Add-on Store → ⋮ →
Repositories. The Supervisor builds the image on the HA box; there is no registry image.

## Use

- Set `access_token` (password option, at least 16 characters, e.g. `openssl rand -hex 24`). The
  add-on refuses to start without it.
- On the iPad, open `http://<ha>:8099/?token=<access_token>` once in Safari. It sets a cookie and
  redirects to `/`, so the token is not left in the address bar. Then Share → Add to Home Screen and
  launch from the icon: full screen, without Safari's bars. Tap the top of the screen for the menu:
  album, seconds per photo, shuffle (the other taps are in Controls below). iOS may not share Safari's cookie with a Home Screen app, so the manifest
  served to a signed-in browser has a `start_url` of `/?token=…`: the token is stored on that device only,
  and each launch signs the app in. The manifest and icons are readable without the token; they hold no secret.
- Photos live in the HA media folder under `snapframe/`; each subfolder is an album. There is no upload: photos come
  from the album source below, or are copied into the folder by hand. JPEG, PNG and HEIC/HEIF files are listed and
  shown as they are; the add-on decodes HEIC itself and the iPad is only ever sent a resized JPEG.
- Options: [`config.yaml`](snapframe/config.yaml). `sleep_start`/`sleep_end` (`HH:MM`) blank the
  screen by the iPad's clock.

## Standalone

Without Home Assistant, run `python3 snapframe/rootfs/usr/bin/snapframe.py` (dependencies: `snapframe/requirements.txt`) with the
environment variables that `settings()` in that file lists, and `SNAPFRAME_ASSET_DIR` pointing at `snapframe/rootfs/usr/share/snapframe`.
The add-on's `run.sh` does the same from its options.

## Controls

Tap (not swipe) on the slideshow; the zone sizes are constants at the top of `static/app.js`.

| Where | What |
| --- | --- |
| Top 15 % of the screen height (at least 90 px), any width | Opens the menu; tapping it again closes it. Wins over the three below. |
| Left third | Previous photo |
| Middle third | Pause or resume (a mark shows briefly and fades; pause survives the 5-minute list reload and lasts until tapped again) |
| Right third | Next photo |

Previous and next follow the current order (newest first, or shuffled), wrap around, and restart the photo's timer. With
the menu open only the top zone and the menu answer. The first tap after a launch also asks for full screen and still
does its own action. The menu's "Per photo" list (3, 5, 10, 15 seconds) is remembered on the device; until a device
chooses, `slideshow_seconds` is its default and is listed as an extra entry when it is not one of the four.

## Album source: an iCloud Shared Album

Set `album_url` (password option) to the **public link** of a Shared Album and the add-on mirrors that album into
the library folder `Shared album/`, every `album_sync_minutes` (default 30). Leave it empty and the source is off; the
add-on starts the same. Settings and checks: `albumsync.py` (module docstring), `tests/test_albumsync.py`.

One-time, in Photos: create the album and share it publicly, then copy the link. Two link forms work:

- `https://photos.icloud.com/shared/album/<id>`: albums made on iOS 27 or later (Manage Shared Album, Copy Album Link,
  sharing set to anyone with the link). Read through Apple's CloudKit public album API.
- `https://www.icloud.com/sharedalbum/#<id>`: older albums with Public Website turned on (only the creator can).
  Read through the older web stream API. Not yet tried against a real album.

People add photos by hand; removing a photo from the album removes it from the frame. A link that is not one of these
is refused at start-up, and the log says which part (scheme, host, path or id), never the link.

- **How it reads:** the calls the public album page makes (CloudKit `records/resolve`, then `records/query` on the
  partition it names; or the older `webstream`, `webasseturls`), then downloads from `*.icloud-content.com`. Only
  those hosts are ever contacted. No Apple ID, no password, no cookie: nothing here can sign in to, or change, anyone's iCloud.
- **Resolution:** a photo's edited version if it has one, else its original. Of the versions of that, a JPEG of 2048 px or
  more on its long edge is taken (the smallest such): the page shows 2048 px at most, a JPEG decodes in a few MB, and it
  is about 0.3 MB on disk against 3 MB for the 5712 px HEIC original that a CloudKit album also offers. Only when there is
  no such JPEG is a HEIC or PNG of at most 16 MP taken, as it is; a photo with neither is skipped.
- **HEIC:** kept as it is when taken, never converted. Videos are skipped (the frame shows photos).
- **Order:** by the date each photo was taken, which the sync gives the file.
- **The link is a secret.** Anyone who has it can view the album, and Apple, not you, holds those photos
  (shared albums are outside Advanced Data Protection). It is a password option, never logged, never in `/status`.
  Turn Public Website off, or make a new album, to revoke it.
- **Delete safety.** The sync only creates and removes files inside `Shared album/`, only under names it generated
  (`<photo id>.jpg|png|heic`, ids checked) and recorded in `/data/albumsync.json`; it never lists-and-deletes, never
  follows links, and leaves anything else in the folder alone. A run that would remove more than 10 photos or more
  than 20 % of the mirror removes nothing, keeps everything and reports `holding` on `/status`. It clears itself: a
  later run within the limits (the album came back) drops the hold; the identical removal seen for 24 hours goes
  ahead (an album really cleared out). No approval is ever needed. New photos are added meanwhile.
- **Unreachable album** (no network, Apple changed something, link revoked): the last good state stays, nothing is
  removed, the frame shows what it had. `/status` says `unreachable`.
- **Fragility:** these are Apple's unofficial web endpoints (used by open-source clients; Apple began answering with a
  redirect in 2024). If they break, the frame keeps its photos and the album source needs an update.
- Limits: 5,000 photos and videos per shared album (Apple).

### Alternatives (not built; kept for when this is not enough)

The album shows what people put in it, not Apple's Favorites flag. If the frame must follow the real **Favorites**
album (heart on = shown, heart off = gone):

- **icloudpd** ([icloud_photos_downloader](https://github.com/icloud-photos-downloader/icloud_photos_downloader)) on an
  always-on machine, with `--album Favorites` (its Favorites smart album; `--library SharedSync-…` for an iCloud Shared
  Photo Library), then mirror its folder into the library. It needs an Apple ID and password, and a 2FA code every 30 to 60
  days. Its `--auto-delete` does not run with `--album`, so removal of un-favorited photos has to be your own step, with the
  same guard as above. Keep it **read-only toward iCloud**: never pass `--delete-after-download`, `--keep-icloud-recent-days`
  or `--delete-list` (the only code in icloudpd that writes to iCloud, `delete_photo`, is behind those three; it moves
  photos to Recently Deleted, restorable for about 30 days). Pin the binary by version and checksum, and test that the
  command line never contains those flags. Apple offers no read-only scope: a signed-in session can delete, so this
  is a policy and a pin, not a guarantee.
- **osxphotos** on a Mac signed in to Photos: `osxphotos export --update --cleanup --favorite` from the Mac's own Photos library. No web session to expire, but the whole library must sync onto that Mac,
  which needs a logged-in session and Full Disk Access.

## Memory

The frame's host is small (a Home Assistant Yellow has 1.9 GB for everything), so memory is bounded in code
(`tests/test_snapframe.py`, `TestMemory`): a JPEG is decoded at reduced size (peak about 60 MB for the whole process),
a HEIC or PNG over 16 MP is refused (a 24 MP HEIC took 300 to 440 MB), one picture is decoded at a time with at most
two more waiting (then 503, so `/health` always answers), downloads go to disk in chunks, the album's listing is read a
page at a time, and the resized JPEGs are cached on disk and filled in the background after each sync.

## Status endpoint

`GET /status` (token needed) returns the time a signed-in client last asked for the page, the list or a photo, and the
album source's state, for a monitor. A running slideshow asks every few seconds, so a frame that has not been seen for a day
has stopped (for example a sideloaded iPad app whose free-account signature expired after 7 days).

```json
{"last_seen": "2026-12-20T21:00:00+00:00", "last_seen_age_s": 12,
 "sync": {"state": "ok", "photos": 120, "held_removals": 0, "last_ok": 1766264400.0, "last_attempt": 1766264400.0}}
```

`sync.state` is `disabled`, `ok`, `holding` (removals kept back by the guard) or `unreachable`.

## iPad limits

Sources: [MDN browser-compat-data for `Element.requestFullscreen`](https://github.com/mdn/browser-compat-data/blob/main/api/Element.json),
[MDN, Fullscreen API](https://developer.mozilla.org/docs/Web/API/Fullscreen_API) and Apple's archived
[Supported Meta Tags](https://developer.apple.com/library/archive/documentation/AppleApplications/Reference/SafariHTMLRef/Articles/MetaTags.html) (2014).

- **Fullscreen API:** needs a tap (transient user activation). On Safari for iOS it works from 16.4
  (WebKit-prefixed from 12), on iPad only, not iPhone; Safari draws an overlay button that a page cannot
  turn off, and swiping down leaves full screen. The first tap therefore asks for full screen and only
  does that; a refused or missing API opens the menu instead. It asks again after the app returns to the
  foreground or leaves full screen. Whether Safari honours it inside a Home Screen app is not stated in
  these sources and is untested here.
- **Status bar:** `apple-mobile-web-app-status-bar-style` is `default` (normal bar), `black` (black bar) or
  `black-translucent` (black translucent bar, page drawn under it); with the first two the page starts
  below the bar. The page uses `black-translucent`, a black background and `viewport-fit=cover`, so the
  photo reaches the top and nothing but the system's own bar covers it. No documented page setting hides
  the status row (time, date, VPN, Wi-Fi, battery), its scrim or the rounded display corners.

## What it can do

- **Privileges:** the `media` folder, read-write, and port 8099/tcp. No `full_access`, privileged
  capabilities, host network, devices, or Supervisor/HA API access; AppArmor stays on.
- **Outbound calls:** none, unless `album_url` is set; then only `albumsync.py`'s, to Apple's shared-album servers
  (below). `snapframe.py` has no HTTP client, and `tests/test_snapframe.py` checks for one.
- **Access:** every route except `/health` needs the token (`X-SnapFrame-Token` header, or the
  cookie from the one-time URL). POSTs also need an `X-Requested-With` header. Plain HTTP: anyone who
  can sniff the LAN can read the token, so keep it on the trusted network.
- **Photo metadata:** the original files are never sent; the page gets resized re-encodes with no
  EXIF. The date overlay is the only EXIF value read; GPS is never read.

## Development

```sh
# shell: run the checks from the repo root
uv venv && uv pip install -r tests/requirements.txt ruff
.venv/bin/python -m unittest discover -s tests
.venv/bin/ruff check --config ruff.toml snapframe/rootfs/usr/bin tests
```
