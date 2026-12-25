# Changelog

## [5.0.0]

- Not a Home Assistant add-on any more: `config.yaml`, `build.yaml`, the Dockerfile, `run.sh` and `repository.yaml` are gone, and so are the add-on CI jobs. The server is the same code, run standalone (README, "Running it"); settings are the environment variables of `settings()`.

## [4.4.2]

- Runs without Home Assistant: `HOST` and `PORT` settings, and the settings in one place (`settings()` in `snapframe.py`; README, "Standalone"). The add-on is unchanged.

## [4.4.1]

- Memory: the Yellow's kernel killed the add-on (OOM) while it decoded a 5712 px HEIC (about 300 MB). The album source now takes the album's 2048 px JPEG version of a photo instead of the HEIC original (about 0.3 MB against 3 MB each on disk); the page decodes a JPEG at reduced size; a HEIC or PNG over 16 MP is refused; one decode at a time, a short queue behind it, then 503; downloads stream to disk; the album's listing is read a page at a time; the picture cache is filled after each sync and start-up, newest first, and pruned.
- `watchdog` is set, so Supervisor restarts the add-on when `/health` stops answering (the user setting `watchdog` must be on).
- Upload is gone: no button, no `/upload`, no `jpg_quality` option. Photos come from the album or are copied into the folder by hand.

## [4.4.0]

- Tap zones on the slideshow: top of the screen opens and closes the menu, left third previous, middle third pause or resume, right third next. See the README, "Controls".
- The menu has a "Per photo" choice of 3, 5, 10 or 15 seconds, remembered on the device. `slideshow_seconds` is the default until a device chooses.
- The first tap after a launch still asks for full screen, and now also does its own action; a refused request no longer opens the menu.

## [4.3.2]

- The page re-reads the photo list every 5 minutes (was 6 hours) and whenever it comes back to the foreground, so photos added or removed meanwhile (the album sync) show up without restarting the app. The photo on screen stays; a removed one moves on to the next; shuffle order is kept.
- `/config` carries a `build` of the page's own files: a running page that sees it change reloads itself, so a later add-on update reaches an app that is left running. (Pages from before 4.3.2 do not check it: quit and reopen the app once.)

## [4.3.1]

- The album link of albums made on iOS 27 (`https://photos.icloud.com/shared/album/<id>`) works: it is read through Apple's CloudKit public album API, which the older `www.icloud.com/sharedalbum/#<id>` form's web stream does not serve. Both forms are accepted; the original (HEIC included) is downloaded, never converted.
- A link that is refused is now explained by part (scheme, host, path, id) in the log, without echoing it.

## [4.3.0]

- Album source: `album_url` (password option) is the public link of an iCloud Shared Album, mirrored every `album_sync_minutes` (default 30) into the `Shared album` folder. No Apple credentials. Off when empty. A delete guard keeps removals back when a run would remove more than 10 photos or 20 % of the mirror, and clears itself. See the README.
- HEIC/HEIF files are listed and shown as they are (the resize route already decodes them). The 10-minute JPEG-sidecar conversion is gone, and an uploaded HEIC is stored as received.
- `/status` (token needed): when a client last used the frame, and the album source's state, for a monitor.
- No longer true: "no outbound calls" holds only while `album_url` is empty. The only outbound code is `albumsync.py`, to Apple's shared-album hosts.

## [4.2.0]

- The first tap asks for full screen (Fullscreen API, WebKit-prefixed fallback) where the browser has it; it is asked again after the app returns to the foreground or leaves full screen. Without the API, or if refused, the tap opens the menu as before.

## [4.1.1]

- The menu is back at the top of the screen, below the safe area.

## [4.1.0]

- Full-screen Home Screen app: manifest (`display: fullscreen`), Apple meta tags, icons, safe-area layout, no bounce or zoom.
- No scroll bounce or pinch zoom; the menu and date keep clear of the safe areas.
- `/manifest.webmanifest` and the icons are readable without the token; the manifest's `start_url` carries the token only for a signed-in client.

## [4.0.0]

Forked from emo546/ha-snapframe 3.1.3 and rewritten as a small, token-protected add-on.

- Removed `full_access`, `SYS_ADMIN`, `DAC_READ_SEARCH` and `apparmor: false`, the in-container SMB mount and all SMB options.
- Removed the Nominatim reverse-geocoding call, the Anthropic API key and its code, MQTT, waste-collection reminders, weather mode, the SK/DE translations, ingress and the basic-auth options.
- Every route except `/health` needs the access token (header or cookie); the one-time URL `/?token=…` sets the cookie.
- Photos are served only as resized re-encodes without metadata; uploads are re-encoded to JPEG with GPS dropped.
