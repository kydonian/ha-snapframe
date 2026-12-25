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
# The newer link form, redacted: https://photos.icloud.com/shared/album/<id> (id 25 characters in the real album)
CK_ID = "REDACTEDREDACTEDREDACTED1"
CK_LINK = "https://photos.icloud.com/shared/album/" + CK_ID
SECRET_PARTS = (TOKEN, CK_ID, "REDACTED-ACCESS-TOKEN")


def jpeg(color="red"):
    buf = io.BytesIO()
    Image.new("RGB", (16, 16), color).save(buf, "JPEG")
    return buf.getvalue()


def heic():
    import pillow_heif
    buf = io.BytesIO()
    pillow_heif.from_pillow(Image.new("RGB", (16, 16), "green")).save(buf)
    return buf.getvalue()


HEIC = None


def load(name):
    return json.loads((FIX / name).read_text())


HEIC = heic()


class Fake:
    """Serves a web stream and the files it points at, and counts the calls."""

    def __init__(self):
        self.stream = load("webstream.json")
        self.urls = load("webasseturls.json")
        self.blobs = {"chk-1-large": jpeg("red"), "chk-2-orig": heic()}
        self.ck_resolve = load("cloudkit_resolve.json")
        self.ck_query = load("cloudkit_query.json")
        # download path -> bytes. The edited photo's own version is a HEIC, the other JPEG-only photo has a JPEG
        self.ck_blobs = {"/B/AAA/med/photo.jpg": jpeg("red"), "/B/BBB/photo.heic": heic(), "/B/EEE/med/photo.jpg": jpeg("blue")}
        self.fail = None
        self.redirect_first = False
        self.posts, self.gets = [], []

    def post_json(self, url, payload, cloudkit=False):
        self.posts.append(url)
        if self.fail:
            raise AlbumUnreachable(self.fail)
        if cloudkit:
            return self.cloudkit(url, payload)
        if self.redirect_first and "p05-" in url:
            return 330, load("webstream_redirect.json")
        if url.endswith("webstream"):
            return 200, copy.deepcopy(self.stream)
        asked = set(payload["photoGuids"])
        assert asked <= {p["photoGuid"] for p in self.stream["photos"]}, "asked for something not in the album"
        return 200, copy.deepcopy(self.urls)

    def cloudkit(self, url, payload):
        """Apple's CloudKit public album: resolve, then a query for the records."""
        if url.startswith("https://ckdatabasews.icloud.com/") and url.split("?")[0].endswith("/public/records/resolve"):
            assert payload == {"shortGUIDs": [{"value": CK_ID}]}
            return 200, copy.deepcopy(self.ck_resolve)
        assert re.match(r"^https://p187-ckdatabasews\.icloud\.com/.*/shared/records/query\?remapEnums=true&publicAccessAuthToken=REDACTED-ACCESS-TOKEN$", url), "not the partition host"
        assert payload["zoneID"] == self.ck_resolve["results"][0]["zoneID"]
        return 200, copy.deepcopy(self.ck_query)

    def download(self, url, limit, out):
        """Write the body into the open file, as the real client does: nothing is held in memory whole."""
        out.write(self.get_blob(url, limit))

    def get_blob(self, url, limit):
        self.gets.append(url)
        if self.fail:
            raise AlbumUnreachable(self.fail)
        if url.startswith("https://cvws-h2.icloud-content.com/"):
            for marker, blob in self.ck_blobs.items():
                if marker in url:
                    return blob
            raise AlbumUnreachable("404")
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
    def test_both_link_forms_and_a_bare_id(self):
        self.assertEqual(albumsync.parse_link(LINK), ("stream", TOKEN))
        self.assertEqual(albumsync.parse_link("  " + TOKEN + "\n"), ("stream", TOKEN))
        self.assertEqual(albumsync.parse_link(CK_LINK), ("cloudkit", CK_ID))
        self.assertEqual(albumsync.parse_link(CK_LINK + "/\n"), ("cloudkit", CK_ID))

    def test_the_first_part_that_is_unsupported_is_named_and_the_link_is_not_echoed(self):
        cases = [
            ("http://photos.icloud.com/shared/album/" + CK_ID, "scheme"),
            ("https://evil.example/shared/album/" + CK_ID, "host"),
            ("https://photos.icloud.com.evil.example/shared/album/" + CK_ID, "host"),
            ("https://user:pw@photos.icloud.com/shared/album/" + CK_ID, "user, password or port"),
            ("https://photos.icloud.com:8443/shared/album/" + CK_ID, "user, password or port"),
            ("https://photos.icloud.com/shared/photo/" + CK_ID, "path"),
            ("https://photos.icloud.com/shared/album/" + CK_ID + "/extra", "path"),
            ("https://photos.icloud.com/shared/album/short", "after /shared/album/"),
            ("https://photos.icloud.com/shared/album/" + "x" * 41, "after /shared/album/"),
            ("https://www.icloud.com/sharedalbum/#", "after #"),
            ("https://www.icloud.com/sharedalbum/", "after #"),
            ("", "not a link"),
            ("has space", "not a link"),
        ]
        for bad, part in cases:
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError) as cm:
                    albumsync.parse_link(bad)
                self.assertIn(part, str(cm.exception))
                self.assertNotIn(CK_ID, str(cm.exception))
                self.assertNotIn("evil", str(cm.exception))

    def test_first_server_comes_from_the_token(self):
        self.assertEqual(albumsync.base_url("A5abc12"), "https://p05-sharedstreams.icloud.com/A5abc12/sharedstreams/")
        self.assertEqual(albumsync.base_url("B0z5qAGN1JIFd3y"),
                         "https://p61-sharedstreams.icloud.com/B0z5qAGN1JIFd3y/sharedstreams/")


class TestCloudKit(Base):
    """The newer link: Apple's CloudKit album. Fixtures are shaped like one real response, with names redacted."""

    def make(self, link=None):
        return super().make(link or CK_LINK)

    def test_first_run_takes_the_2048_jpeg_when_there_is_one_and_skips_video_and_oversize(self):
        self.sync.run_once()
        names = self.names()
        self.assertEqual(len(names), 3)  # the 2048 jpeg of the first, the edited HEIC (no JPEG), the second JPEG-only one
        self.assertTrue(all(re.match(r"^ck-[0-9a-f]{32}\.(heic|jpg)$", n) for n in names), names)
        self.assertEqual(sorted(n.rsplit(".", 1)[1] for n in names), ["heic", "jpg", "jpg"])
        gets = sorted(u.split(".com")[1].split("?")[0] for u in self.fake.gets)
        # never the 5712 px original beside a 2048 jpeg, never a thumb, never the movie, never the 48 MP original
        self.assertEqual(gets, ["/B/AAA/med/photo.jpg", "/B/BBB/photo.heic", "/B/EEE/med/photo.jpg"])
        self.assertEqual(self.sync.status()["state"], "ok")
        self.assertEqual(self.sync.status()["photos"], 3)

    def test_a_heic_is_kept_as_it_is_when_it_is_all_there_is_and_not_too_big(self):
        self.sync.run_once()
        stored = list(self.folder.glob("*.heic"))
        self.assertEqual(len(stored), 1)
        self.assertFalse(list(self.folder.glob("*.heic"))[0].read_bytes()[:3] == b"\xff\xd8\xff")

    def test_a_picture_that_would_need_a_huge_decode_is_not_taken(self):
        items, _ = albumsync.ck_items(self.fake.ck_query["records"])
        self.assertEqual(len(items), 3)          # the 48 MP HEIC-only photo in the fixture is left out, thumb and all
        self.assertFalse([i for i in items.values() if "/FFF/" in i.url])

    def test_file_time_is_the_photos_date_in_seconds(self):
        self.sync.run_once()
        times = sorted(int(p.stat().st_mtime) for p in self.folder.iterdir())
        self.assertEqual(times, [1715940000, 1717243800, 1717400000])

    def test_downloads_are_streamed_to_disk_and_leave_no_temporary_file(self):
        self.sync.run_once()
        self.assertFalse(list(self.folder.glob(".tmp-*")))
        self.fake.ck_blobs["/B/BBB/photo.heic"] = b"not a photo"
        self.fake.ck_query["records"][2]["fields"]["resJPEGFullRes"]["value"]["fileChecksum"] = "new"
        self.sync.run_once()
        self.assertFalse(list(self.folder.glob(".tmp-*")))

    def test_the_listing_is_taken_a_page_at_a_time_and_a_pair_split_across_pages_is_joined(self):
        recs = self.fake.ck_query["records"]
        asset, master = recs[0], recs[1]
        items, left = albumsync.ck_items([asset])
        self.assertEqual((items, [r["recordName"] for r in left]), ({}, ["ASSET-HEIC"]))
        items, left = albumsync.ck_items(left + [master])
        self.assertEqual(len(items), 1)
        self.assertEqual(left, [])

    def test_a_second_run_fetches_nothing_and_a_changed_checksum_fetches_again(self):
        self.sync.run_once()
        n = len(self.fake.gets)
        self.sync.run_once()
        self.assertEqual(len(self.fake.gets), n)
        self.fake.ck_query["records"][1]["fields"]["resJPEGMedRes"]["value"]["fileChecksum"] = "changed"
        self.sync.run_once()
        self.assertEqual(len(self.fake.gets), n + 1)

    def test_a_photo_removed_from_the_album_is_removed(self):
        self.sync.run_once()
        self.fake.ck_query["records"] = [r for r in self.fake.ck_query["records"] if "EDITED" not in r["recordName"]]
        # one of three photos is 33 %, over the 20 % limit: the guard holds it ...
        self.sync.run_once()
        self.assertEqual(len(self.names()), 3)
        self.assertEqual(self.sync.status()["state"], "holding")
        self.now += HOLD_RELEASE_SECONDS
        self.sync.run_once()  # ... until the identical removal has stood for a day
        self.assertEqual(len(self.names()), 2)

    def test_an_album_that_is_not_public_or_not_found_keeps_the_last_state(self):
        self.sync.run_once()
        for change in ({"requireAppleLogin": True}, {"serverErrorCode": "NOT_FOUND"}, {"anonymousPublicAccess": {}}):
            self.fake.ck_resolve = load("cloudkit_resolve.json")
            self.fake.ck_resolve["results"][0].update(change)
            self.sync.run_once()
            self.assertEqual(self.sync.status()["state"], "unreachable")
            self.assertEqual(len(self.names()), 3)

    def test_a_partition_or_download_host_outside_apples_is_refused(self):
        for host in ["https://evil.example.com", "https://p187-ckdatabasews.icloud.com.evil.example", "http://p187-ckdatabasews.icloud.com",
                     "https://www.icloud.com", "https://p187-ckdatabasews.icloud.com:8443"]:
            self.fake.ck_resolve = load("cloudkit_resolve.json")
            self.fake.ck_resolve["results"][0]["anonymousPublicAccess"]["databasePartition"] = host
            self.sync.run_once()
            self.assertEqual(self.fake.gets, [])
            self.assertEqual(self.sync.status()["state"], "unreachable", host)
        self.fake.ck_resolve = load("cloudkit_resolve.json")
        for rec in self.fake.ck_query["records"]:
            for v in rec["fields"].values():
                if isinstance(v.get("value"), dict) and "downloadURL" in v["value"]:
                    v["value"]["downloadURL"] = v["value"]["downloadURL"].replace("cvws-h2.icloud-content.com", "evil.example.com")
        self.sync.run_once()
        self.assertEqual(self.fake.gets, [])
        self.assertEqual(self.names(), [])

    def test_an_unreachable_album_changes_nothing(self):
        self.sync.run_once()
        self.fake.fail = "timeout"
        self.sync.run_once()
        self.assertEqual(len(self.names()), 3)

    def test_nothing_secret_reaches_the_log_status_or_state(self):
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
        self.assertNotIn("icloud-content", blob)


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
        self.assertEqual(hosts, {"www.icloud.com", "photos.icloud.com"})  # the Origin/Referer headers; the rest is built from Apple's names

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
            def reply(self, code, data):
                self.send_response(code)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length", 0)))
                self.reply(status, body)

            def do_GET(self):
                self.reply(200, b"x" * 100)

            def log_message(self, *a):
                pass
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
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
            albumsync.UrlLibFetcher().download(self.serve(200, b""), 10, io.BytesIO())
        out = io.BytesIO()
        albumsync.UrlLibFetcher().download(self.serve(200, b""), 1000, out)
        self.assertEqual(len(out.getvalue()), 100)

    def test_a_download_is_copied_in_chunks_not_read_whole(self):
        import http.server
        import threading
        reads = []

        class Body(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Length", str(10 * albumsync.DOWNLOAD_CHUNK))
                self.end_headers()
                self.wfile.write(b"x" * 10 * albumsync.DOWNLOAD_CHUNK)

            def log_message(self, *a):
                pass
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Body)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)

        class Out:
            def write(self, chunk):
                reads.append(len(chunk))
        albumsync.UrlLibFetcher().download("http://127.0.0.1:{}/".format(srv.server_address[1]), 10**8, Out())
        self.assertEqual(sum(reads), 10 * albumsync.DOWNLOAD_CHUNK)
        self.assertLessEqual(max(reads), albumsync.DOWNLOAD_CHUNK)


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
