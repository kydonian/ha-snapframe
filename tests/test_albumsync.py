#!/usr/bin/env python3
"""The shared-album source: new and removed photos, the delete guard, safe paths, HEIC kept, unreachable album.

The web-stream responses in tests/fixtures are shaped like the iCloud web page's own (field names as the open
source clients read them: photoGuid, derivatives, checksum, url_location, url_path); no real album is needed.
"""

import copy
import io
import json
import logging
import re
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ADDON = ROOT / "snapframe"
FIX = Path(__file__).resolve().parent / "fixtures"
sys.path.insert(0, str(ADDON / "rootfs/usr/bin"))

from PIL import Image  # noqa: E402

import albumsync  # noqa: E402
from albumsync import AlbumSync, AlbumUnreachable, HOLD_RELEASE_SECONDS  # noqa: E402

TOKEN = "B0z5qAGN1JIFd3y"
LINK = "https://www.icloud.com/sharedalbum/#" + TOKEN
SECRET_PARTS = (TOKEN,)


def jpeg(color="red"):
    buf = io.BytesIO()
    Image.new("RGB", (16, 16), color).save(buf, "JPEG")
    return buf.getvalue()


def heic():
    import pillow_heif
    buf = io.BytesIO()
    pillow_heif.from_pillow(Image.new("RGB", (16, 16), "green")).save(buf)
    return buf.getvalue()


def load(name):
    return json.loads((FIX / name).read_text())


class Fake:
    """Serves a web stream and the files it points at, and counts the calls."""

    def __init__(self):
        self.stream = load("webstream.json")
        self.urls = load("webasseturls.json")
        self.blobs = {"chk-1-large": jpeg("red"), "chk-2-orig": heic()}
        self.fail = None
        self.redirect_first = False
        self.posts, self.gets = [], []

    def post_json(self, url, payload):
        self.posts.append(url)
        if self.fail:
            raise AlbumUnreachable(self.fail)
        if self.redirect_first and "p05-" in url:
            return 330, load("webstream_redirect.json")
        if url.endswith("webstream"):
            return 200, copy.deepcopy(self.stream)
        asked = set(payload["photoGuids"])
        assert asked <= {p["photoGuid"] for p in self.stream["photos"]}, "asked for something not in the album"
        return 200, copy.deepcopy(self.urls)

    def get_bytes(self, url, limit):
        self.gets.append(url)
        if self.fail:
            raise AlbumUnreachable(self.fail)
        for checksum, v in self.urls["items"].items():
            if url == "https://{}{}".format(v["url_location"], v["url_path"]):
                if checksum not in self.blobs:
                    raise AlbumUnreachable("404")
                return self.blobs[checksum]
        raise AlbumUnreachable("404")


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.photos = base / "media"
        self.photos.mkdir()
        self.state = base / "data" / "albumsync.json"
        self.fake = Fake()
        self.now = 1_800_000_000.0
        self.sync = self.make()

    def make(self, link=LINK):
        return AlbumSync(link, self.photos, "Shared album", self.state, fetcher=self.fake, clock=lambda: self.now)

    def tearDown(self):
        self.tmp.cleanup()

    @property
    def folder(self):
        return self.photos / "Shared album"

    def names(self):
        return sorted(p.name for p in self.folder.iterdir()) if self.folder.exists() else []

    def many(self, n):
        """An album of n photos (all the same picture), after one run."""
        self.fake.stream["photos"] = [self.photo(i) for i in range(n)]
        self.fake.urls = {"items": {"chk-{}".format(i): {"url_location": "cvws.icloud-content.com",
                                                       "url_path": "/S/p{}.jpg".format(i)} for i in range(n)}}
        self.fake.blobs = {"chk-{}".format(i): jpeg() for i in range(n)}
        self.sync.run_once()

    @staticmethod
    def photo(i):
        return {"photoGuid": "G-{:04d}".format(i), "dateCreated": "2024-01-01T00:00:00Z",
                "derivatives": {"1": {"checksum": "chk-{}".format(i), "fileSize": "10", "width": "1", "height": "1"}}}


class TestLink(unittest.TestCase):
    def test_token_from_a_public_link_or_bare(self):
        self.assertEqual(albumsync.parse_link(LINK), TOKEN)
        self.assertEqual(albumsync.parse_link("  " + TOKEN + "\n"), TOKEN)

    def test_a_bad_link_is_refused_without_echoing_it(self):
        for bad in ["https://evil.example/x#a/b", "", "has space", "x" * 200, "../../etc"]:
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError) as cm:
                    albumsync.parse_link(bad)
                self.assertNotIn(bad or "zzz", str(cm.exception).replace("album link is not a shared album link", ""))

    def test_first_server_comes_from_the_token(self):
        self.assertEqual(albumsync.base_url("A5abc12"), "https://p05-sharedstreams.icloud.com/A5abc12/sharedstreams/")
        self.assertEqual(albumsync.base_url("B0z5qAGN1JIFd3y"),
                         "https://p61-sharedstreams.icloud.com/B0z5qAGN1JIFd3y/sharedstreams/")


class TestSync(Base):
    def test_first_run_mirrors_the_photos_largest_version_and_skips_video(self):
        self.sync.run_once()
        self.assertEqual(self.names(), ["11111111-AAAA-4AAA-8AAA-000000000001.jpg",
                                        "11111111-AAAA-4AAA-8AAA-000000000002.heic"])
        # the large version, not the small one; no video downloaded
        self.assertEqual(len(self.fake.gets), 2)
        self.assertTrue(all("small" not in u and "video" not in u for u in self.fake.gets))
        self.assertEqual(self.sync.status()["state"], "ok")
        self.assertEqual(self.sync.status()["photos"], 2)

    def test_file_time_is_when_the_photo_was_taken_so_the_frame_orders_by_it(self):
        self.sync.run_once()
        p = self.folder / "11111111-AAAA-4AAA-8AAA-000000000001.jpg"
        self.assertEqual(int(p.stat().st_mtime), 1715940000)  # 2024-05-17T10:00:00Z

    def test_heic_is_kept_as_it_is(self):
        self.sync.run_once()
        stored = (self.folder / "11111111-AAAA-4AAA-8AAA-000000000002.heic").read_bytes()
        self.assertEqual(stored, self.fake.blobs["chk-2-orig"])
        self.assertTrue(list(self.folder.glob("*.heic")) and not list(self.folder.glob("*-0002.jpg")))

    def test_a_new_photo_is_added_and_the_rest_is_not_fetched_again(self):
        self.sync.run_once()
        before = len(self.fake.gets)
        self.fake.stream["photos"].append(self.photo(7))
        self.fake.urls["items"]["chk-7"] = {"url_location": "cvws.icloud-content.com", "url_path": "/S/p7.jpg"}
        self.fake.blobs["chk-7"] = jpeg("blue")
        self.sync.run_once()
        self.assertIn("G-0007.jpg", self.names())
        self.assertEqual(len(self.fake.gets), before + 1)

    def test_a_changed_photo_is_fetched_again_and_replaced(self):
        self.sync.run_once()
        self.fake.stream["photos"][0]["derivatives"]["2049"]["checksum"] = "chk-1-new"
        self.fake.urls["items"]["chk-1-new"] = {"url_location": "cvws.icloud-content.com", "url_path": "/S/new.jpg"}
        self.fake.blobs["chk-1-new"] = jpeg("blue")
        self.sync.run_once()
        self.assertEqual((self.folder / "11111111-AAAA-4AAA-8AAA-000000000001.jpg").read_bytes(), jpeg("blue"))

    def test_a_removed_photo_is_removed_within_the_limits(self):
        self.many(6)
        del self.fake.stream["photos"][2]  # 1 of 6: under 20 % and under 10
        self.sync.run_once()
        self.assertNotIn("G-0002.jpg", self.names())
        self.assertEqual(len(self.names()), 5)
        self.assertEqual(self.sync.status()["state"], "ok")

    def test_state_survives_a_restart(self):
        self.sync.run_once()
        again = self.make()
        self.assertEqual(again.status()["photos"], 2)
        n = len(self.fake.gets)
        again.run_once()
        self.assertEqual(len(self.fake.gets), n)  # nothing fetched twice


class TestGuard(Base):
    def test_a_run_that_would_remove_too_much_keeps_everything_and_says_so(self):
        self.many(10)
        self.fake.stream["photos"] = []  # an iCloud hiccup: the album reads empty
        self.sync.run_once()
        self.assertEqual(len(self.names()), 10)
        st = self.sync.status()
        self.assertEqual((st["state"], st["held_removals"]), ("holding", 10))

    def test_more_than_ten_photos_trips_it_even_in_a_big_mirror(self):
        self.many(100)
        self.fake.stream["photos"] = self.fake.stream["photos"][11:]  # 11 of 100 = 11 %, but over 10
        self.sync.run_once()
        self.assertEqual(len(self.names()), 100)
        self.assertEqual(self.sync.status()["state"], "holding")

    def test_more_than_twenty_percent_trips_it_in_a_small_mirror(self):
        self.many(10)
        self.fake.stream["photos"] = self.fake.stream["photos"][3:]  # 3 of 10 = 30 %
        self.sync.run_once()
        self.assertEqual(len(self.names()), 10)

    def test_it_clears_itself_when_the_album_comes_back(self):
        self.many(10)
        good = copy.deepcopy(self.fake.stream["photos"])
        self.fake.stream["photos"] = []
        self.sync.run_once()
        self.assertEqual(self.sync.status()["state"], "holding")
        self.fake.stream["photos"] = good
        self.now += 1800
        self.sync.run_once()
        self.assertEqual(self.sync.status()["state"], "ok")
        self.assertEqual(self.sync.status()["held_removals"], 0)
        self.assertEqual(len(self.names()), 10)

    def test_it_clears_itself_when_a_real_change_stays_the_same_for_a_day(self):
        self.many(10)
        self.fake.stream["photos"] = []
        for _ in range(3):  # the same removal, seen again and again within the day
            self.now += 1800
            self.sync.run_once()
            self.assertEqual(len(self.names()), 10)
        self.now += HOLD_RELEASE_SECONDS
        self.sync.run_once()
        self.assertEqual(self.names(), [])
        self.assertEqual(self.sync.status()["state"], "ok")

    def test_a_changing_removal_restarts_the_clock(self):
        self.many(10)
        photos = self.fake.stream["photos"]
        self.fake.stream["photos"] = photos[4:]
        self.sync.run_once()
        self.now += HOLD_RELEASE_SECONDS - 60
        self.fake.stream["photos"] = photos[5:]  # a different set
        self.sync.run_once()
        self.now += 120
        self.sync.run_once()
        self.assertEqual(len(self.names()), 10)

    def test_the_hold_survives_a_restart(self):
        self.many(10)
        self.fake.stream["photos"] = []
        self.sync.run_once()
        self.now += HOLD_RELEASE_SECONDS + 1
        again = self.make()
        again.run_once()
        self.assertEqual(self.names(), [])

    def test_new_photos_are_still_added_while_removals_are_held(self):
        self.many(10)
        self.fake.stream["photos"] = [self.photo(50)]
        self.fake.urls["items"]["chk-50"] = {"url_location": "cvws.icloud-content.com", "url_path": "/S/p50.jpg"}
        self.fake.blobs["chk-50"] = jpeg()
        self.sync.run_once()
        self.assertEqual(len(self.names()), 11)


class TestSafety(Base):
    def test_a_photo_id_with_a_path_in_it_is_ignored(self):
        evil = ["../../evil", "..", "a/b", "/etc/passwd", ".hidden", "x\x00y", "", "a b"]
        for i, guid in enumerate(evil):
            p = self.photo(100 + i)
            p["photoGuid"] = guid
            self.fake.stream["photos"].append(p)
        self.sync.run_once()
        self.assertEqual(len(self.names()), 2)
        self.assertEqual(sorted(p.name for p in Path(self.tmp.name).iterdir()), ["data", "media"])
        self.assertFalse((self.photos / "evil.jpg").exists())

    def test_it_only_removes_what_it_made_and_never_outside_its_folder(self):
        self.many(6)
        (self.folder / "mine.jpg").write_bytes(jpeg())            # someone else's file in its folder
        (self.photos / "other.jpg").write_bytes(jpeg())           # the library root
        (self.photos / "Trip").mkdir()
        (self.photos / "Trip" / "t.jpg").write_bytes(jpeg())      # another album
        outside = Path(self.tmp.name) / "outside.jpg"
        outside.write_bytes(jpeg())
        self.fake.stream["photos"] = self.fake.stream["photos"][:5]
        self.sync.run_once()
        self.assertTrue((self.folder / "mine.jpg").exists())
        self.assertTrue((self.photos / "other.jpg").exists())
        self.assertTrue((self.photos / "Trip" / "t.jpg").exists())
        self.assertTrue(outside.exists())

    def test_a_tampered_state_file_cannot_make_it_delete_elsewhere(self):
        self.many(6)
        victim = self.photos / "victim.jpg"
        victim.write_bytes(jpeg())
        raw = json.loads(self.state.read_text())
        raw["files"]["G-0000"]["name"] = "../victim.jpg"
        raw["files"]["../x"] = {"name": "../victim.jpg", "checksum": "c"}
        self.state.write_text(json.dumps(raw))
        again = self.make()
        self.fake.stream["photos"] = self.fake.stream["photos"][1:]
        again.run_once()
        self.assertTrue(victim.exists())

    def test_a_linked_folder_is_refused(self):
        outside = Path(self.tmp.name) / "elsewhere"
        outside.mkdir()
        (self.photos / "Shared album").symlink_to(outside)
        self.sync.run_once()
        self.assertEqual(list(outside.iterdir()), [])
        self.assertEqual(self.sync.status()["state"], "unreachable")

    def test_files_are_named_by_a_safe_id_and_a_known_type(self):
        self.sync.run_once()
        for p in self.folder.iterdir():
            self.assertRegex(p.name, r"^[A-Za-z0-9-]+\.(jpg|png|heic)$")

    def test_a_download_that_is_not_a_photo_is_dropped(self):
        self.fake.blobs["chk-1-large"] = b"<html>no</html>"
        self.sync.run_once()
        self.assertEqual(self.names(), ["11111111-AAAA-4AAA-8AAA-000000000002.heic"])

    def test_downloads_only_from_apple_hosts_over_https(self):
        for bad in [("evil.example.com", "/x.jpg"), ("cvws.icloud-content.com.evil.com", "/x.jpg"),
                    ("127.0.0.1:8080", "/x.jpg"), ("cvws.icloud-content.com:8443", "/x.jpg")]:
            self.fake.urls["items"]["chk-1-large"] = {"url_location": bad[0], "url_path": bad[1]}
            self.sync.run_once()
            self.assertNotIn("11111111-AAAA-4AAA-8AAA-000000000001.jpg", self.names(), bad)
            self.assertFalse([u for u in self.fake.gets if "evil" in u or "127.0.0.1" in u or ":8443" in u])

    def test_it_only_talks_to_apple_albums_hosts(self):
        src = (ADDON / "rootfs/usr/bin/albumsync.py").read_text()
        hosts = {h for h in re.findall(r"https?://([A-Za-z0-9.\-]+)", src) if h != "p"}
        self.assertEqual(hosts, {"www.icloud.com"})  # the Origin/Referer headers; the rest is built from Apple's names

    def test_a_redirect_to_another_host_is_followed_only_within_apple_stream_hosts(self):
        self.fake.redirect_first = True
        self.sync.token = "A5abc12"  # first server p05
        self.sync.run_once()
        self.assertIn("https://p42-sharedstreams.icloud.com/A5abc12/sharedstreams/webstream", self.fake.posts)
        evil = Fake()
        evil.redirect_first = True
        evil.post_json = lambda url, payload: (330, {"X-Apple-MMe-Host": "evil.example.com"})
        s = AlbumSync("A5abc12", self.photos, "Shared album", self.state, fetcher=evil)
        s.run_once()
        self.assertEqual(s.status()["state"], "unreachable")

    def test_the_link_never_reaches_the_log_or_the_status(self):
        stream = io.StringIO()
        handler = logging.StreamHandler(stream)
        log = logging.getLogger("snapframe.albumsync")
        log.addHandler(handler)
        log.setLevel(logging.DEBUG)
        try:
            self.sync.run_once()
            self.fake.fail = "boom"
            self.sync.run_once()
        finally:
            log.removeHandler(handler)
        blob = stream.getvalue() + json.dumps(self.sync.status()) + self.state.read_text()
        for part in SECRET_PARTS:
            self.assertNotIn(part, blob)


class TestUnreachable(Base):
    def test_an_unreachable_album_keeps_the_last_good_state(self):
        self.many(6)
        self.fake.fail = "timeout"
        self.now += 3600
        self.sync.run_once()
        self.assertEqual(len(self.names()), 6)
        st = self.sync.status()
        self.assertEqual(st["state"], "unreachable")
        self.assertEqual(st["photos"], 6)
        self.fake.fail = None
        self.sync.run_once()
        self.assertEqual(self.sync.status()["state"], "ok")

    def test_an_error_answer_changes_nothing(self):
        self.many(6)
        self.fake.post_json = lambda url, payload: (503, {})
        self.sync.run_once()
        self.assertEqual(len(self.names()), 6)

    def test_an_album_that_cannot_be_read_at_the_start_leaves_the_folder_alone(self):
        self.fake.fail = "down"
        self.sync.run_once()
        self.assertEqual(self.names(), [])
        self.assertEqual(self.sync.status()["state"], "unreachable")

    def test_a_failed_download_is_retried_next_time_and_removes_nothing(self):
        self.many(6)
        self.fake.stream["photos"].append(self.photo(9))
        self.fake.urls["items"]["chk-9"] = {"url_location": "cvws.icloud-content.com", "url_path": "/S/p9.jpg"}
        self.sync.run_once()  # no blob for chk-9: the download fails
        self.assertEqual(len(self.names()), 6)
        self.fake.blobs["chk-9"] = jpeg()
        self.sync.run_once()
        self.assertIn("G-0009.jpg", self.names())


class TestFetcher(unittest.TestCase):
    """The real HTTP client against a local server (it never checks hosts; AlbumSync does)."""

    def serve(self, status, body):
        import http.server
        import threading

        class H(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                self.send_response(status)
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"x" * 100)

            def log_message(self, *a):
                pass
        srv = http.server.HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return "http://127.0.0.1:{}/".format(srv.server_address[1])

    def test_a_330_is_returned_with_its_body(self):
        url = self.serve(330, b'{"X-Apple-MMe-Host": "p42-sharedstreams.icloud.com"}')
        self.assertEqual(albumsync.UrlLibFetcher().post_json(url, {}),
                         (330, {"X-Apple-MMe-Host": "p42-sharedstreams.icloud.com"}))

    def test_a_200_is_parsed(self):
        self.assertEqual(albumsync.UrlLibFetcher().post_json(self.serve(200, b'{"photos": []}'), {}),
                         (200, {"photos": []}))

    def test_an_unreachable_server_does_not_leak_the_url(self):
        with self.assertRaises(AlbumUnreachable) as cm:
            albumsync.UrlLibFetcher().post_json("http://127.0.0.1:1/secret-token/", {})
        self.assertNotIn("secret-token", str(cm.exception))

    def test_a_download_over_the_limit_is_refused(self):
        with self.assertRaises(AlbumUnreachable):
            albumsync.UrlLibFetcher().get_bytes(self.serve(200, b""), 10)
        self.assertEqual(len(albumsync.UrlLibFetcher().get_bytes(self.serve(200, b""), 1000)), 100)


class TestDisabled(Base):
    def test_no_link_means_off_and_nothing_is_touched(self):
        s = self.make(link="")
        s.run_once()
        self.assertEqual(s.status()["state"], "disabled")
        self.assertEqual(self.fake.posts, [])
        self.assertFalse(self.folder.exists())

    def test_bashio_null_means_off(self):
        self.assertEqual(self.make(link="null").status()["state"], "disabled")

    def test_a_bad_link_is_an_error_not_a_crash_loop(self):
        with self.assertRaises(ValueError):
            self.make(link="not a link!")


if __name__ == "__main__":
    unittest.main()
