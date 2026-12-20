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
  launch from the icon: full screen, without Safari's bars. Tap the screen for the menu:
  album, shuffle, upload. iOS may not share Safari's cookie with a Home Screen app, so the manifest
  served to a signed-in browser has a `start_url` of `/?token=…`: the token is stored on that device only,
  and each launch signs the app in. The manifest and icons are readable without the token; they hold no secret.
- Photos live in the HA media folder under `snapframe/`; each subfolder is an album. Upload takes
  JPEG, PNG and HEIC (30 MB each) and stores a JPEG with only its date kept. A HEIC copied into the folder is
  converted to a JPEG next to it every 10 minutes; the original stays.
- Options: [`config.yaml`](snapframe/config.yaml). `sleep_start`/`sleep_end` (`HH:MM`) blank the
  screen by the iPad's clock.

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
- **Outbound calls:** none. The code has no HTTP client, and `tests/test_snapframe.py` checks for one.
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
