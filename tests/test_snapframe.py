#!/usr/bin/env python3
"""Access control, photo path safety and the upload path."""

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
POST = dict(AUTH, **{"X-Requested-With": "snapframe"})


def jpeg_bytes(size=(64, 48), date="2020:05:17 10:00:00", gps=True):
    exif = Image.Exif()
    exif[0x0132] = date
    if gps:
        exif.get_ifd(0x8825)[1] = "N"
        exif.get_ifd(0x8825)[2] = (49.0, 17.0, 0.0)
    buf = io.BytesIO()
    Image.new("RGB", size, "red").save(buf, "JPEG", exif=exif)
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
                            ("post", "/upload")]:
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

    def test_post_needs_the_requested_with_header(self):
        r = self.c.post("/upload", headers=AUTH)
        self.assertEqual(r.status_code, 403)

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

    def test_page_is_a_full_screen_app_with_nothing_at_the_top(self):
        html = (ADDON / "rootfs/usr/share/snapframe/index.html").read_text()
        for needle in ["apple-mobile-web-app-capable", "mobile-web-app-capable", "black-translucent",
                       "viewport-fit=cover", 'rel="manifest"', 'crossorigin="use-credentials"',
                       "apple-touch-icon"]:
            self.assertIn(needle, html)
        css = (ADDON / "rootfs/usr/share/snapframe/static/app.css").read_text()
        self.assertNotRegex(re.search(r"#menu \{[^}]*\}", css).group(0), r"top:")
        self.assertNotRegex(re.search(r"#date \{[^}]*\}", css).group(0), r"top:")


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


class TestUpload(Base):
    def up(self, data, name="new.jpg", album=""):
        return self.c.post("/upload", headers=POST,
                           data={"file": (io.BytesIO(data), name), "album": album},
                           content_type="multipart/form-data")

    def test_jpeg_is_stored_without_gps_but_with_its_date(self):
        r = self.up(jpeg_bytes(), "My Photo.JPG", "Trip")
        self.assertEqual(r.get_json(), {"ok": True, "saved": "Trip/My Photo.jpg"})
        with Image.open(self.photos / "Trip" / "My Photo.jpg") as img:
            exif = img.getexif()
            self.assertEqual(exif.get(0x0132), "2020:05:17 10:00:00")
            self.assertEqual(len(exif.get_ifd(0x8825)), 0)

    def test_name_clash_does_not_overwrite(self):
        self.up(jpeg_bytes(), "a.jpg")
        self.assertTrue((self.photos / "a_1.jpg").is_file())

    def test_filename_cannot_climb_out(self):
        r = self.up(jpeg_bytes(), "../../evil.jpg")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["saved"], "evil.jpg")
        self.assertFalse((Path(self.tmp.name) / "evil.jpg").exists())

    def test_album_cannot_climb_out_or_be_hidden(self):
        for album in ["../x", "..", "/etc", "a/b", ".hid", "_kos", "x" * 100]:
            with self.subTest(album=album):
                self.assertEqual(self.up(jpeg_bytes(), album=album).status_code, 400)

    def test_file_type_is_checked_by_extension_and_content(self):
        self.assertEqual(self.up(b"<?php ?>", "x.php").status_code, 415)
        self.assertEqual(self.up(jpeg_bytes(), "x.gif").status_code, 415)
        self.assertEqual(self.up(b"not an image", "x.jpg").status_code, 415)
        self.assertEqual(self.up(b"", "x.jpg").status_code, 415)
        self.assertFalse((self.photos / "x.jpg").exists())

    def test_size_limit(self):
        r = self.up(b"0" * (snapframe.MAX_UPLOAD_BYTES + 10), "big.jpg")
        self.assertEqual(r.status_code, 413)

    def test_pixel_limit(self):
        old = Image.MAX_IMAGE_PIXELS
        Image.MAX_IMAGE_PIXELS = 1000
        try:
            self.assertEqual(self.up(jpeg_bytes((200, 200))).status_code, 415)
        finally:
            Image.MAX_IMAGE_PIXELS = old

    def test_heic_in_library_is_converted_and_original_kept(self):
        import pillow_heif
        heic = self.photos / "Trip" / "h.heic"
        pillow_heif.from_pillow(Image.new("RGB", (32, 32), "blue")).save(heic)
        os.utime(heic, (1, 1))
        self.assertEqual(snapframe.convert_heic_in_library(self.photos.resolve(), 90), 1)
        self.assertTrue((self.photos / "Trip" / "h.jpg").is_file())
        self.assertTrue(heic.is_file())
        self.assertEqual(snapframe.convert_heic_in_library(self.photos.resolve(), 90), 0)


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

    def test_no_outbound_network_code(self):
        code = (ADDON / "rootfs/usr/bin/snapframe.py").read_text()
        for word in ["urllib", "requests", "socket", "http.client", "subprocess", "nominatim"]:
            self.assertNotIn(word, code)


if __name__ == "__main__":
    unittest.main()
