#!/usr/bin/env python3
"""Access control, photo path safety, rendering and its memory bounds."""

import io
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ADDON = ROOT / "snapframe"
os.environ["SNAPFRAME_ASSET_DIR"] = str(ADDON / "rootfs/usr/share/snapframe")
sys.path.insert(0, str(ADDON / "rootfs/usr/bin"))

from PIL import Image  # noqa: E402

import snapframe  # noqa: E402

TOKEN = "t" * 32
AUTH = {"X-SnapFrame-Token": TOKEN}


def jpeg_bytes(size=(64, 48), date="2020:05:17 10:00:00", gps=True):
    exif = Image.Exif()
    exif[0x0132] = date
    if gps:
        exif.get_ifd(0x8825)[1] = "N"
        exif.get_ifd(0x8825)[2] = (49.0, 17.0, 0.0)
    buf = io.BytesIO()
    Image.new("RGB", size, "red").save(buf, "JPEG", exif=exif)
    return buf.getvalue()


def heic_bytes(size=(32, 32)):
    import pillow_heif
    buf = io.BytesIO()
    pillow_heif.from_pillow(Image.new("RGB", size, "blue")).save(buf)
    return buf.getvalue()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.photos = Path(self.tmp.name) / "photos"
        (self.photos / "Trip").mkdir(parents=True)
        (self.photos / "a.jpg").write_bytes(jpeg_bytes())
        (self.photos / "Trip" / "b.jpg").write_bytes(jpeg_bytes())
        (self.photos / ".hidden.jpg").write_bytes(jpeg_bytes())
        (self.photos / "notes.txt").write_text("secret")
        self.outside = Path(self.tmp.name) / "outside.jpg"
        self.outside.write_bytes(jpeg_bytes())
        (self.photos / "link.jpg").symlink_to(self.outside)
        app = snapframe.create_app(TOKEN, self.photos, Path(self.tmp.name) / "cache")
        self.c = app.test_client()

    def tearDown(self):
        self.tmp.cleanup()


class TestAccess(Base):
    def test_every_route_but_health_needs_a_token(self):
        for method, url in [("get", "/"), ("get", "/config"), ("get", "/albums"), ("get", "/photos"),
                            ("get", "/photo/a.jpg"), ("get", "/meta/a.jpg"), ("get", "/static/app.js"),
                            ("get", "/status")]:
            with self.subTest(url=url):
                self.assertEqual(getattr(self.c, method)(url).status_code, 401)
        self.assertEqual(self.c.get("/health").status_code, 200)

    def test_wrong_token_is_refused_everywhere(self):
        self.assertEqual(self.c.get("/photos", headers={"X-SnapFrame-Token": "x" * 32}).status_code, 401)
        self.assertEqual(self.c.get("/?token=" + "x" * 32).status_code, 401)
        self.assertEqual(self.c.get("/photos?token=" + TOKEN).status_code, 401)  # query token: only on /

    def test_header_token_works(self):
        self.assertEqual(self.c.get("/photos", headers=AUTH).status_code, 200)

    def test_one_time_url_sets_a_cookie_without_the_token(self):
        r = self.c.get("/?token=" + TOKEN)
        self.assertEqual(r.status_code, 302)
        self.assertEqual(r.headers["Location"], "/")
        cookie = r.headers["Set-Cookie"]
        self.assertNotIn(TOKEN, cookie)
        self.assertIn("HttpOnly", cookie)
        self.assertEqual(self.c.get("/photos").status_code, 200)
        self.assertEqual(self.c.get("/").status_code, 200)

    def test_forged_cookie_is_refused(self):
        self.c.set_cookie("snapframe", TOKEN)
        self.assertEqual(self.c.get("/photos").status_code, 401)

    def test_there_is_no_upload(self):
        for url in ("/upload", "/photo/a.jpg", "/photos"):
            with self.subTest(url=url):
                self.assertIn(self.c.post(url, headers=AUTH, data={"file": (io.BytesIO(jpeg_bytes()), "n.jpg")}).status_code,
                              (404, 405))
        self.assertEqual(sorted(p.name for p in self.photos.iterdir() if p.is_file()),
                         [".hidden.jpg", "a.jpg", "link.jpg", "notes.txt"])  # nothing was stored
        self.assertNotIn("upload", [r.rule.strip("/") for r in self.c.application.url_map.iter_rules()])
        code = (ADDON / "rootfs/usr/bin/snapframe.py").read_text()
        html = (ADDON / "rootfs/usr/share/snapframe/index.html").read_text()
        js = (ADDON / "rootfs/usr/share/snapframe/static/app.js").read_text()
        for text in (code, html, js, (ADDON / "config.yaml").read_text()):
            self.assertNotRegex(text, r"(?i)upload|jpg_quality|type=\"file\"")

    def test_short_token_refused_at_startup(self):
        with self.assertRaises(ValueError):
            snapframe.create_app("short", self.photos, self.photos)


class TestHomeScreenApp(Base):
    def test_manifest_and_icons_are_open_but_reveal_no_token(self):
        r = self.c.get("/manifest.webmanifest")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["start_url"], "/")
        self.assertNotIn(TOKEN, r.get_data(as_text=True))
        for size in (180, 192, 512):
            icon = self.c.get("/icon-{}.png".format(size))
            self.assertEqual(icon.status_code, 200)
            self.assertEqual(Image.open(io.BytesIO(icon.data)).size, (size, size))
        self.assertEqual(self.c.get("/icon-999.png").status_code, 404)

    def test_manifest_for_a_signed_in_client_launches_signed_in(self):
        self.c.get("/?token=" + TOKEN)  # the cookie
        m = self.c.get("/manifest.webmanifest").get_json()
        self.assertEqual(m["start_url"], "/?token=" + TOKEN)
        self.assertEqual(m["display"], "fullscreen")
        self.assertIn("standalone", m["display_override"])
        # a fresh client (the Home Screen app) launching from that start_url gets in
        app_client = self.c.application.test_client()
        self.assertEqual(app_client.get(m["start_url"]).status_code, 302)
        self.assertEqual(app_client.get("/photos").status_code, 200)

    def test_page_is_a_full_screen_app(self):
        html = (ADDON / "rootfs/usr/share/snapframe/index.html").read_text()
        for needle in ["apple-mobile-web-app-capable", "mobile-web-app-capable", "black-translucent",
                       "viewport-fit=cover", 'rel="manifest"', 'crossorigin="use-credentials"',
                       "apple-touch-icon"]:
            self.assertIn(needle, html)


class TestPhotos(Base):
    def test_listing_skips_hidden_symlinks_and_other_files(self):
        r = self.c.get("/photos", headers=AUTH).get_json()["photos"]
        self.assertEqual(sorted(r), ["Trip/b.jpg", "a.jpg"])
        r = self.c.get("/photos?album=Trip", headers=AUTH).get_json()["photos"]
        self.assertEqual(r, ["Trip/b.jpg"])

    def test_paths_outside_the_library_are_not_served(self):
        for url in ["/photo/../outside.jpg", "/photo/%2e%2e/outside.jpg", "/photo/link.jpg",
                    "/photo/.hidden.jpg", "/photo/notes.txt", "/meta/../outside.jpg",
                    "/photo/Trip/../../outside.jpg", "/photo//etc/passwd"]:
            with self.subTest(url=url):
                self.assertIn(self.c.get(url, headers=AUTH).status_code, (404, 308))

    def test_photo_is_resized_and_carries_no_metadata(self):
        r = self.c.get("/photo/a.jpg?w=512", headers=AUTH)
        self.assertEqual(r.status_code, 200)
        img = Image.open(io.BytesIO(r.data))
        self.assertEqual(len(img.getexif()), 0)

    def test_meta_has_the_date_only(self):
        self.assertEqual(self.c.get("/meta/a.jpg", headers=AUTH).get_json(), {"date": "May 2020"})

    def test_bad_album_filter(self):
        self.assertEqual(self.c.get("/photos?album=../x", headers=AUTH).status_code, 400)


class TestHeicIsShownAsItIs(Base):
    def test_heic_is_listed_and_served_as_a_resized_jpeg_with_its_date(self):
        data = heic_bytes()
        (self.photos / "h.heic").write_bytes(data)
        self.assertIn("h.heic", self.c.get("/photos", headers=AUTH).get_json()["photos"])
        r = self.c.get("/photo/h.heic?w=512", headers=AUTH)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.mimetype, "image/jpeg")
        self.assertEqual(len(Image.open(io.BytesIO(r.data)).getexif()), 0)
        self.assertEqual(self.c.get("/meta/h.heic", headers=AUTH).status_code, 200)
        self.assertEqual((self.photos / "h.heic").read_bytes(), data)  # untouched, and no sidecar JPEG
        self.assertFalse((self.photos / "h.jpg").exists())


class TestMemory(Base):
    """Rendering never decodes a big picture whole, and never more than one at a time."""

    def peak_mb(self, path, width=2048):
        """Peak RSS in MB of a fresh interpreter that renders one picture and nothing else."""
        import subprocess
        import textwrap
        code = textwrap.dedent("""
            import resource, sys, tempfile
            from pathlib import Path
            sys.path.insert(0, %r)
            import snapframe
            dest = Path(tempfile.mkdtemp()) / "out.jpg"
            snapframe.render_jpeg(Path(%r), %d, dest)
            peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
            print(peak / (1024 * 1024 if sys.platform == "darwin" else 1024))
        """) % (str(ADDON / "rootfs/usr/bin"), str(path), width)
        out = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, check=True,
                             env={"SNAPFRAME_ASSET_DIR": os.environ["SNAPFRAME_ASSET_DIR"]}).stdout
        return float(out)

    def test_a_2048_px_jpeg_renders_within_100_mb(self):
        path = self.photos / "big.jpg"
        Image.effect_noise((2048, 1536), 60).convert("RGB").save(path, "JPEG", quality=85)
        self.assertLess(self.peak_mb(path), 100)

    def test_a_full_size_jpeg_is_decoded_at_reduced_size(self):
        path = self.photos / "full.jpg"
        Image.effect_noise((6000, 4500), 60).convert("RGB").save(path, "JPEG", quality=85)   # 27 MP
        self.assertLess(self.peak_mb(path), 130)   # decoding it whole would be over 250 MB

    def test_a_picture_that_needs_a_whole_decode_is_refused_when_too_big(self):
        heic = self.photos / "h.heic"
        heic.write_bytes(heic_bytes((100, 100)))
        old = snapframe.MAX_FULL_DECODE_PIXELS
        snapframe.MAX_FULL_DECODE_PIXELS = 5000
        try:
            r = self.c.get("/photo/h.heic?w=512", headers=AUTH)
        finally:
            snapframe.MAX_FULL_DECODE_PIXELS = old
        self.assertEqual(r.status_code, 422)
        self.assertEqual(list((Path(self.tmp.name) / "cache").glob("*")), [])
        self.assertEqual(self.c.get("/photo/h.heic?w=512", headers=AUTH).status_code, 200)

    def test_only_one_render_runs_and_a_long_queue_gets_503_while_health_answers(self):
        import threading
        import time
        gate, started = threading.Event(), threading.Event()
        running, peak = [0], [0]
        real = snapframe.render_jpeg

        def slow(path, width, dest, quality=85):
            running[0] += 1
            peak[0] = max(peak[0], running[0])
            started.set()
            gate.wait(5)
            real(path, width, dest, quality)
            running[0] -= 1
        for i in range(6):
            (self.photos / "p{}.jpg".format(i)).write_bytes(jpeg_bytes())
        snapframe.render_jpeg = slow
        codes = {}
        try:
            def get(i):
                codes[i] = self.c.application.test_client().get("/photo/p{}.jpg?w=512".format(i), headers=AUTH).status_code
            threads = [threading.Thread(target=get, args=(i,)) for i in range(6)]
            threads[0].start()
            started.wait(5)
            for t in threads[1:]:
                t.start()
                time.sleep(0.05)
            self.assertEqual(self.c.get("/health").status_code, 200)   # not behind the renders
            gate.set()
            for t in threads:
                t.join(10)
        finally:
            snapframe.render_jpeg = real
        self.assertEqual(peak[0], 1)
        self.assertEqual(sorted(codes.values()), [200] * 3 + [503] * 3)

    def test_prerender_fills_the_cache_newest_first_and_drops_what_is_gone(self):
        old_pause = snapframe.PRERENDER_PAUSE
        snapframe.PRERENDER_PAUSE = 0
        cache = Path(self.tmp.name) / "cache"
        try:
            self.c.application.prerender()
            first = sorted(p.name for p in cache.glob("*.jpg"))
            self.assertEqual(len(first), 2 * len(snapframe.PRERENDER_WIDTHS))      # a.jpg and Trip/b.jpg
            (cache / ("0" * 64 + ".jpg")).write_bytes(b"x")                          # a stale entry
            (self.photos / "Trip" / "b.jpg").unlink()
            self.c.application.prerender()
        finally:
            snapframe.PRERENDER_PAUSE = old_pause
        self.assertEqual(len(list(cache.glob("*.jpg"))), len(snapframe.PRERENDER_WIDTHS))
        self.assertFalse((cache / ("0" * 64 + ".jpg")).exists())


class TestSettings(unittest.TestCase):
    NEEDED = {"ACCESS_TOKEN": "t" * 16, "PHOTO_DIR": "/p", "CACHE_DIR": "/c", "DATA_DIR": "/d"}

    def test_defaults(self):
        c = snapframe.settings(self.NEEDED)
        self.assertEqual((c["host"], c["port"], c["minutes"], c["seconds"], c["link"]), ("0.0.0.0", 8099, 30, 30, ""))
        self.assertEqual((c["photos"], c["cache"], c["data"]), (Path("/p"), Path("/c"), Path("/d")))

    def test_every_setting_can_be_given_and_empty_means_the_default(self):
        c = snapframe.settings(dict(self.NEEDED, ALBUM_URL=" https://x/ ", ALBUM_SYNC_MINUTES="10", SLIDESHOW_SECONDS="5",
                                    SLEEP_START="23:00", SLEEP_END="07:00", HOST="127.0.0.1", PORT="9000"))
        self.assertEqual((c["link"], c["minutes"], c["seconds"], c["host"], c["port"]), ("https://x/", 10, 5, "127.0.0.1", 9000))
        c = snapframe.settings(dict(self.NEEDED, ALBUM_SYNC_MINUTES="", HOST="", PORT=""))
        self.assertEqual((c["minutes"], c["host"], c["port"]), (30, "0.0.0.0", 8099))

    def test_the_four_paths_and_the_token_are_needed(self):
        for key in self.NEEDED:
            with self.assertRaises(KeyError):
                snapframe.settings({k: v for k, v in self.NEEDED.items() if k != key})


class TestPageControls(unittest.TestCase):
    def test_the_page_has_the_menu_choice_and_the_pause_mark(self):
        html = (ADDON / "rootfs/usr/share/snapframe/index.html").read_text()
        self.assertIn('<select id="seconds">', html)
        self.assertIn('id="pause"', html)
        self.assertIn("#pause", (ADDON / "rootfs/usr/share/snapframe/static/app.css").read_text())


class TestPageBuild(Base):
    def test_config_carries_a_build_that_changes_with_the_pages_code(self):
        build = self.c.get("/config", headers=AUTH).get_json()["build"]
        self.assertRegex(build, r"^[0-9a-f]{12}$")
        self.assertEqual(self.c.get("/config", headers=AUTH).get_json()["build"], build)
        old = snapframe.ASSET_DIR
        with tempfile.TemporaryDirectory() as d:
            for rel in ("index.html", "static/app.js", "static/app.css"):
                (Path(d) / rel).parent.mkdir(exist_ok=True)
                (Path(d) / rel).write_text("x")
            snapframe.ASSET_DIR = Path(d)
            try:
                first = snapframe.build_id()
                (Path(d) / "static/app.js").write_text("y")
                self.assertNotEqual(snapframe.build_id(), first)
            finally:
                snapframe.ASSET_DIR = old

    def test_static_files_are_revalidated_on_every_load(self):
        for url in ("/static/app.js", "/"):
            self.assertIn("no-cache", self.c.get(url, headers=AUTH).headers["Cache-Control"], url)


class TestStatus(Base):
    def test_status_has_no_last_seen_until_a_client_uses_the_frame(self):
        j = self.c.get("/status", headers=AUTH).get_json()
        self.assertIsNone(j["last_seen"])
        self.assertEqual(j["sync"], {"state": "disabled"})

    def test_a_slideshow_request_counts_but_health_status_and_icons_do_not(self):
        for url in ["/health", "/status", "/icon-180.png", "/manifest.webmanifest"]:
            self.c.get(url, headers=AUTH)
        self.assertIsNone(self.c.get("/status", headers=AUTH).get_json()["last_seen"])
        self.c.get("/meta/a.jpg", headers=AUTH)
        j = self.c.get("/status", headers=AUTH).get_json()
        self.assertLessEqual(j["last_seen_age_s"], 5)
        self.assertRegex(j["last_seen"], r"^\d{4}-\d\d-\d\dT")

    def test_an_unauthorised_request_does_not_count(self):
        self.c.get("/meta/a.jpg")
        self.assertIsNone(self.c.get("/status", headers=AUTH).get_json()["last_seen"])

    def test_last_seen_survives_a_restart(self):
        path = Path(self.tmp.name) / "last_seen"
        a = snapframe.create_app(TOKEN, self.photos, Path(self.tmp.name) / "c2", last_seen_path=path).test_client()
        a.get("/photos", headers=AUTH)
        b = snapframe.create_app(TOKEN, self.photos, Path(self.tmp.name) / "c2", last_seen_path=path).test_client()
        self.assertIsNotNone(b.get("/status", headers=AUTH).get_json()["last_seen"])

    def test_sync_status_is_passed_through(self):
        class Sync:
            def status(self):
                return {"state": "holding", "held_removals": 12}
        c = snapframe.create_app(TOKEN, self.photos, Path(self.tmp.name) / "c3", sync=Sync()).test_client()
        self.assertEqual(c.get("/status", headers=AUTH).get_json()["sync"], {"state": "holding", "held_removals": 12})


class TestAddonConfig(unittest.TestCase):
    def setUp(self):
        self.config = (ADDON / "config.yaml").read_text()

    def test_no_elevated_privileges(self):
        for key in ["full_access", "privileged", "apparmor", "host_network", "devices", "hassio_api",
                    "homeassistant_api", "auth_api", "docker_api", "host_pid", "SYS_ADMIN"]:
            self.assertNotRegex(self.config, r"(?m)^\s*" + key + r"\b", key)

    def test_token_is_a_password_option_and_not_preset(self):
        self.assertRegex(self.config, r"(?m)^  access_token: password$")
        self.assertRegex(self.config, r'(?m)^  access_token: ""$')

    def test_every_option_has_a_schema_entry(self):
        def keys(header):
            block = re.search(r"(?m)^" + header + r":\n((?:  .*\n)+)", self.config).group(1)
            return sorted(re.findall(r"(?m)^  (\w+):", block))
        self.assertEqual(keys("options"), keys("schema"))

    def test_run_script_refuses_a_missing_token(self):
        run = (ADDON / "rootfs/usr/bin/run.sh").read_text()
        self.assertIn("exit 1", run)
        self.assertNotRegex(run, r"(?i)smb|cifs|mount")

    def test_the_server_itself_has_no_outbound_network_code(self):
        # the only outbound code is albumsync.py's (tests/test_albumsync.py pins its hosts)
        code = (ADDON / "rootfs/usr/bin/snapframe.py").read_text()
        for word in ["urllib", "requests", "socket", "http.client", "subprocess", "nominatim"]:
            self.assertNotIn(word, code)

    def test_album_link_is_a_password_option_off_by_default(self):
        self.assertRegex(self.config, r"(?m)^  album_url: password$")
        self.assertRegex(self.config, r'(?m)^  album_url: ""$')

    def test_run_script_never_prints_the_album_link(self):
        run = (ADDON / "rootfs/usr/bin/run.sh").read_text()
        self.assertNotRegex(run, r"(echo|printf|bashio::log\.\w+)[^\n]*ALBUM_URL")


if __name__ == "__main__":
    unittest.main()
