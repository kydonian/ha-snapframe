#!/usr/bin/env python3
"""SnapFrame: token-protected photo frame server. Makes no outbound network calls."""

import hashlib
import hmac
import io
import logging
import os
import re
import sys
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path

import pillow_heif
from flask import Flask, Response, jsonify, redirect, request, send_file, send_from_directory
from PIL import Image, ImageDraw, ImageOps

pillow_heif.register_heif_opener()
# Larger images are rejected with an error instead of exhausting the add-on's memory.
Image.MAX_IMAGE_PIXELS = 100_000_000

log = logging.getLogger("snapframe")

# Photo file types the frame lists and serves.
PHOTO_EXT = (".jpg", ".jpeg", ".png")
# File types the upload accepts; every one is re-encoded to JPEG.
UPLOAD_EXT = PHOTO_EXT + (".heic", ".heif")
# Largest accepted request body in bytes.
MAX_UPLOAD_BYTES = 30 * 1024 * 1024
# Widths a client may ask for; anything else snaps to the closest.
SIZES = (512, 1024, 1600, 2048)
ALBUM_RE = re.compile(r"^[^\W_][\w\- ().]{0,63}$")
MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August",
          "September", "October", "November", "December")
# Routes that carry no photo data and no secret, so Safari can fetch them without the cookie:
# the health probe, the web app icon, and the manifest (which only reveals the token to a signed-in client).
OPEN_ENDPOINTS = ("health", "icon", "manifest")
COOKIE = "snapframe"
ASSET_DIR = Path(os.environ.get("SNAPFRAME_ASSET_DIR", "/usr/share/snapframe"))


def cookie_value(token: str) -> str:
    """The cookie carries a digest of the token, not the token itself."""
    return hmac.new(token.encode(), b"snapframe-cookie", hashlib.sha256).hexdigest()


def make_icon(size: int) -> bytes:
    """The Home Screen icon: a white photo frame with a sun and hills on dark blue."""
    img = Image.new("RGB", (size, size), "#16233a")
    d = ImageDraw.Draw(img)
    m = size * 0.16
    d.rectangle([m, m, size - m, size - m], fill="#f2efe6")
    m2 = size * 0.24
    d.rectangle([m2, m2, size - m2, size - m2], fill="#7fb3e0")
    d.ellipse([size * 0.56, size * 0.3, size * 0.7, size * 0.44], fill="#f7d76a")
    d.polygon([(m2, size - m2), (size * 0.42, size * 0.5), (size * 0.62, size - m2)], fill="#3f7d4e")
    d.polygon([(size * 0.45, size - m2), (size * 0.66, size * 0.56), (size - m2, size - m2)], fill="#2d5f3b")
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def exif_date(img):
    """The photo's own date from EXIF (DateTimeOriginal, else DateTime), or None."""
    try:
        exif = img.getexif()
        raw = exif.get_ifd(0x8769).get(0x9003) or exif.get(0x0132)
        return datetime.strptime(str(raw)[:19], "%Y:%m:%d %H:%M:%S") if raw else None
    except (ValueError, TypeError, OSError, SyntaxError):
        return None


def is_hidden(parts) -> bool:
    return any(p.startswith((".", "_")) for p in parts)


def safe_filename_stem(name: str) -> str:
    stem = re.sub(r"[^\w\-() ]", "_", Path(name).stem, flags=re.UNICODE).strip(" .")
    return stem[:80] or "upload"


def unique_path(folder: Path, stem: str, ext: str) -> Path:
    dest, n = folder / (stem + ext), 1
    while dest.exists():
        dest = folder / "{}_{}{}".format(stem, n, ext)
        n += 1
    return dest


def store_as_jpeg(img, folder: Path, stem: str, quality: int) -> Path:
    """Re-encode to a JPEG in folder. Only the date survives of the metadata: no GPS."""
    taken = exif_date(img)
    img = ImageOps.exif_transpose(img)
    img = img.convert("RGB")
    exif = Image.Exif()
    if taken:
        exif[0x0132] = taken.strftime("%Y:%m:%d %H:%M:%S")
    folder.mkdir(parents=True, exist_ok=True)
    dest = unique_path(folder, stem, ".jpg")
    img.save(dest, "JPEG", quality=quality, optimize=True, exif=exif)
    return dest


def create_app(token: str, photo_dir, cache_dir, slideshow_seconds=30, sleep_start="",
               sleep_end="", jpg_quality=90) -> Flask:
    if len(token) < 16:
        raise ValueError("access token must be at least 16 characters")
    root = Path(photo_dir).resolve()
    cache = Path(cache_dir)
    expected_cookie = cookie_value(token)
    resize_lock = threading.Lock()

    app = Flask(__name__, static_folder=str(ASSET_DIR / "static"), static_url_path="/static")
    app.config["MAX_CONTENT_LENGTH"] = MAX_UPLOAD_BYTES

    def authorised() -> bool:
        header = request.headers.get("X-SnapFrame-Token", "")
        if header and hmac.compare_digest(header, token):
            return True
        cookie = request.cookies.get(COOKIE, "")
        return bool(cookie) and hmac.compare_digest(cookie, expected_cookie)

    @app.before_request
    def check_access():
        if request.endpoint in OPEN_ENDPOINTS:
            return None
        if request.endpoint == "index" and request.method == "GET":
            supplied = request.args.get("token", "")
            if supplied and hmac.compare_digest(supplied, token):
                resp = redirect("/")
                resp.set_cookie(COOKIE, expected_cookie, max_age=10 * 365 * 86400,
                                httponly=True, samesite="Lax")
                return resp
        if not authorised():
            return Response("Unauthorized", 401)
        if request.method == "POST" and not request.headers.get("X-Requested-With"):
            return Response("Forbidden", 403)
        return None

    @app.after_request
    def no_referrer(resp):
        resp.headers["Referrer-Policy"] = "no-referrer"
        resp.headers["Cache-Control"] = resp.headers.get("Cache-Control", "no-store")
        return resp

    def photo_path(rel: str):
        """The library file for a relative path, or None if it is outside it, hidden or not a photo."""
        if not rel or "\x00" in rel:
            return None
        try:
            path = (root / rel).resolve()
            parts = path.relative_to(root).parts
        except (ValueError, OSError):
            return None
        if is_hidden(parts) or path.suffix.lower() not in PHOTO_EXT or not path.is_file():
            return None
        return path

    def list_photos(album: str):
        out = []
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if not is_hidden([d])]
            for name in filenames:
                path = Path(dirpath) / name
                if is_hidden([name]) or path.suffix.lower() not in PHOTO_EXT or path.is_symlink():
                    continue
                rel = path.relative_to(root)
                top = rel.parts[0] if len(rel.parts) > 1 else ""
                if album and top != album:
                    continue
                try:
                    out.append((path.stat().st_mtime, rel.as_posix()))
                except OSError:
                    continue
        return [rel for _, rel in sorted(out)]

    @app.route("/health")
    def health():
        return jsonify({"ok": True})

    @app.route("/icon-<int:size>.png")
    def icon(size):
        if size not in (180, 192, 512):
            return Response("not found", 404)
        return Response(make_icon(size), mimetype="image/png", headers={"Cache-Control": "max-age=86400"})

    @app.route("/manifest.webmanifest")
    def manifest():
        """A signed-in client gets a start_url that carries the token: a Home Screen app may not share
        Safari's cookie, so its first launch signs itself in with the token. Anyone else gets a plain "/"."""
        start = "/?token=" + token if authorised() else "/"
        icons = [{"src": "/icon-{0}.png".format(n), "sizes": "{0}x{0}".format(n), "type": "image/png"}
                 for n in (180, 192, 512)]
        body = {"name": "SnapFrame", "short_name": "SnapFrame", "start_url": start, "scope": "/",
                "display": "fullscreen", "display_override": ["fullscreen", "standalone"],
                "orientation": "any", "background_color": "#000000", "theme_color": "#000000",
                "icons": icons}
        return jsonify(body), 200, {"Content-Type": "application/manifest+json", "Cache-Control": "no-store"}

    @app.route("/")
    def index():
        return send_from_directory(str(ASSET_DIR), "index.html", max_age=0)

    @app.route("/config")
    def config():
        return jsonify({"slideshow_seconds": slideshow_seconds, "sleep_start": sleep_start,
                        "sleep_end": sleep_end})

    @app.route("/albums")
    def albums():
        names = sorted(d.name for d in root.iterdir() if d.is_dir() and not is_hidden([d.name]))
        return jsonify({"albums": names})

    @app.route("/photos")
    def photos():
        album = request.args.get("album", "")
        if album and not ALBUM_RE.match(album):
            return jsonify({"error": "bad album"}), 400
        return jsonify({"photos": list_photos(album)})

    @app.route("/meta/<path:rel>")
    def meta(rel):
        path = photo_path(rel)
        if path is None:
            return jsonify({"error": "not found"}), 404
        try:
            with Image.open(path) as img:
                taken = exif_date(img)
        except (OSError, Image.DecompressionBombError):
            taken = None
        taken = taken or datetime.fromtimestamp(path.stat().st_mtime)
        return jsonify({"date": "{} {}".format(MONTHS[taken.month - 1], taken.year)})

    @app.route("/photo/<path:rel>")
    def photo(rel):
        """A resized re-encode of the photo. The original, with its metadata, is never sent."""
        path = photo_path(rel)
        if path is None:
            return Response("not found", 404)
        want = request.args.get("w", type=int) or 1600
        width = min(SIZES, key=lambda s: abs(s - want))
        key = hashlib.sha256("{}|{}|{}".format(rel, path.stat().st_mtime_ns, width).encode()).hexdigest()
        cached = cache / (key + ".jpg")
        if not cached.is_file():
            with resize_lock:
                if not cached.is_file():
                    try:
                        cache.mkdir(parents=True, exist_ok=True)
                        with Image.open(path) as img:
                            img.draft("RGB", (width, width))
                            img = ImageOps.exif_transpose(img).convert("RGB")
                            img.thumbnail((width, width))
                            fd, tmp = tempfile.mkstemp(dir=cache, suffix=".tmp")
                            os.close(fd)
                            img.save(tmp, "JPEG", quality=85)
                        os.replace(tmp, cached)
                    except (OSError, Image.DecompressionBombError) as e:
                        log.warning("cannot resize %s: %s", rel, e)
                        return Response("unreadable image", 422)
        return send_file(cached, mimetype="image/jpeg", max_age=86400)

    @app.route("/upload", methods=["POST"])
    def upload():
        f = request.files.get("file")
        if f is None or not f.filename:
            return jsonify({"ok": False, "error": "no file"}), 400
        album = request.form.get("album", "").strip()
        if album and not ALBUM_RE.match(album):
            return jsonify({"ok": False, "error": "bad album name"}), 400
        if Path(f.filename).suffix.lower() not in UPLOAD_EXT:
            return jsonify({"ok": False, "error": "unsupported file type"}), 415
        try:
            with Image.open(f.stream) as img:
                img.load()
                dest = store_as_jpeg(img, root / album if album else root,
                                     safe_filename_stem(f.filename), jpg_quality)
        except (OSError, SyntaxError, ValueError, Image.DecompressionBombError):
            return jsonify({"ok": False, "error": "not a readable image"}), 415
        return jsonify({"ok": True, "saved": dest.relative_to(root).as_posix()})

    @app.errorhandler(413)
    def too_large(_):
        return jsonify({"ok": False, "error": "file too large"}), 413

    return app


def convert_heic_in_library(root: Path, quality: int) -> int:
    """Make a JPEG next to every HEIC/HEIF in the library that has none. Originals are kept."""
    done = 0
    for path in list(root.rglob("*")):
        rel = path.relative_to(root).parts
        if (is_hidden(rel) or path.suffix.lower() not in (".heic", ".heif") or path.is_symlink()
                or not path.is_file() or time.time() - path.stat().st_mtime < 30):
            continue
        if (path.parent / (path.stem + ".jpg")).exists():
            continue
        try:
            with Image.open(path) as img:
                img.load()
                store_as_jpeg(img, path.parent, path.stem, quality)
            done += 1
        except (OSError, SyntaxError, ValueError, Image.DecompressionBombError) as e:
            log.warning("cannot convert %s: %s", path.name, e)
    return done


def main():
    logging.basicConfig(level=logging.INFO, stream=sys.stdout,
                        format="%(asctime)s [%(levelname)s] %(message)s")
    from waitress import serve
    photo_dir = Path(os.environ["PHOTO_DIR"])
    quality = int(os.environ.get("JPG_QUALITY", "90"))
    app = create_app(os.environ["ACCESS_TOKEN"], photo_dir, os.environ["CACHE_DIR"],
                     int(os.environ.get("SLIDESHOW_SECONDS", "30")),
                     os.environ.get("SLEEP_START", ""), os.environ.get("SLEEP_END", ""), quality)

    def convert_forever():
        while True:
            try:
                n = convert_heic_in_library(photo_dir.resolve(), quality)
                if n:
                    log.info("converted %d HEIC file(s)", n)
            except Exception:
                log.exception("HEIC scan failed")
            time.sleep(600)

    threading.Thread(target=convert_forever, daemon=True).start()
    log.info("serving %s on :8099", photo_dir)
    serve(app, host="0.0.0.0", port=8099, threads=8, max_request_body_size=MAX_UPLOAD_BYTES + 1024 * 1024)


if __name__ == "__main__":
    main()
