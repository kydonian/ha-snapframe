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
  launch from the icon: full screen, nothing at the top. Tap the screen for the menu (at the bottom):
  album, shuffle, upload. iOS may not share Safari's cookie with a Home Screen app, so the manifest
  served to a signed-in browser has a `start_url` of `/?token=…`: the token is stored on that device only,
  and each launch signs the app in. The manifest and icons are readable without the token; they hold no secret.
- Photos live in the HA media folder under `snapframe/`; each subfolder is an album. Upload takes
  JPEG, PNG and HEIC (30 MB each) and stores a JPEG with only its date kept. A HEIC copied into the folder is
  converted to a JPEG next to it every 10 minutes; the original stays.
- Options: [`config.yaml`](snapframe/config.yaml). `sleep_start`/`sleep_end` (`HH:MM`) blank the
  screen by the iPad's clock.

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
