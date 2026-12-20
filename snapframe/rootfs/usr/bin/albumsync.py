"""Album source: mirrors an iCloud Shared Album, read through its public link, into one folder of the library.

The link is the only secret and the only credential: no Apple ID, no password, no session. The only requests
made are the two read-only calls the iCloud web page itself makes for a public album (`webstream`, `webasseturls`)
and the downloads they point at. Files are only ever created or removed inside the sync's own folder, and only
under names this module generated and recorded.
"""

import json
import logging
import os
import re
import tempfile
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

log = logging.getLogger("snapframe.albumsync")

# The album token in the public link: https://www.icloud.com/sharedalbum/#<token>
TOKEN_RE = re.compile(r"^[A-Za-z0-9]{5,64}$")
# A photo id from Apple becomes a file name, so it may hold nothing but these.
GUID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,63}$")
# The folder name of the sync inside the photo library (the album the page shows).
FOLDER_RE = re.compile(r"^[^\W_][\w\- ().]{0,63}$")
# Apple's shared-stream servers: pNN-sharedstreams.icloud.com.
STREAM_HOST_RE = re.compile(r"^p\d{1,3}-sharedstreams\.icloud\.com$")
# Where the photo files themselves may be downloaded from.
DOWNLOAD_HOST_SUFFIXES = (".icloud.com", ".icloud-content.com")
# A guard that keeps removals back when a run would remove more than this many photos...
MAX_REMOVE_COUNT = 10
# ...or more than this share of the mirror.
MAX_REMOVE_FRACTION = 0.2
# A held removal that stays exactly the same this long is a real change, not a glitch: it goes ahead.
HOLD_RELEASE_SECONDS = 24 * 3600
# Largest accepted download.
MAX_DOWNLOAD_BYTES = 80 * 1024 * 1024
# Photo guids asked about per request.
URL_BATCH = 50
BASE62 = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
HEIC_BRANDS = (b"heic", b"heix", b"hevc", b"hevx", b"heim", b"heis", b"mif1", b"msf1", b"heif")


class AlbumUnreachable(Exception):
    """The album could not be read this time. Never carries the link."""


def parse_link(value: str) -> str:
    """The token of a public album link (or a bare token). Raises ValueError, without echoing the value."""
    token = (value or "").strip().rsplit("#", 1)[-1].strip()
    if not TOKEN_RE.match(token):
        raise ValueError("album link is not a shared album link")
    return token


def base_url(token: str) -> str:
    """The first server to ask: its number is encoded in the token (as the iCloud web page computes it)."""
    def num(s):
        n = 0
        for c in s:
            n = n * 62 + BASE62.index(c)
        return n
    partition = num(token[1]) if token[0] == "A" else num(token[1:3])
    return "https://p{:02d}-sharedstreams.icloud.com/{}/sharedstreams/".format(partition, token)


def sniff_extension(data: bytes):
    """The file extension for what the bytes are (jpg, png, heic), or None for anything else."""
    if data[:3] == b"\xff\xd8\xff":
        return "jpg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if data[4:8] == b"ftyp" and data[8:12] in HEIC_BRANDS:
        return "heic"
    return None


def parse_time(value) -> float:
    try:
        return datetime.strptime(str(value)[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc).timestamp()
    except ValueError:
        return time.time()


def stream_host_ok(url: str) -> bool:
    from urllib.parse import urlsplit
    p = urlsplit(url)
    return p.scheme == "https" and bool(p.hostname) and bool(STREAM_HOST_RE.match(p.hostname)) and p.port is None


def download_host_ok(url: str) -> bool:
    from urllib.parse import urlsplit
    p = urlsplit(url)
    host = p.hostname or ""
    return p.scheme == "https" and p.port is None and any(host.endswith(s) for s in DOWNLOAD_HOST_SUFFIXES)


class UrlLibFetcher:
    """The real network: two calls, nothing else. Errors never carry the URL."""

    HEADERS = {"Origin": "https://www.icloud.com", "Referer": "https://www.icloud.com/sharedalbum/",
               "Content-Type": "text/plain", "Accept": "*/*", "User-Agent": "Mozilla/5.0 SnapFrame"}

    def post_json(self, url, payload):
        """(status, parsed JSON body) of a POST. A 330 is data, not an error: it names the right server."""
        req = urllib.request.Request(url, data=json.dumps(payload).encode(), headers=self.HEADERS, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=30) as r:  # noqa: S310 (host checked by the caller)
                return r.status, json.loads(r.read(20 * 1024 * 1024) or b"{}")
        except urllib.error.HTTPError as e:
            try:
                return e.code, json.loads(e.read(1024 * 1024) or b"{}")
            except ValueError:
                return e.code, {}
        except (urllib.error.URLError, OSError, ValueError) as e:
            raise AlbumUnreachable(type(e).__name__) from None

    def get_bytes(self, url, limit):
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 SnapFrame"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:  # noqa: S310 (host checked by the caller)
                data = r.read(limit + 1)
        except (urllib.error.URLError, OSError) as e:
            raise AlbumUnreachable(type(e).__name__) from None
        if len(data) > limit:
            raise AlbumUnreachable("too large")
        return data


@dataclass
class Item:
    # Apple's id of the photo; the stored file is named after it
    guid: str
    # checksum of the chosen (largest) version: changes when the photo does
    checksum: str
    # bytes of that version
    size: int
    # when the photo was taken or added, as a Unix time; the frame orders by file time
    created: float


@dataclass
class State:
    # guid -> {"name": stored file name, "checksum": ...}: everything this sync made, and all it may remove
    files: dict = field(default_factory=dict)
    # removals being held back: {"since": unix time, "guids": [...]} or None
    hold: dict | None = None
    last_ok: float | None = None


def decide_removals(gone: set, mirror_size: int, hold, now: float):
    """(guids to remove now, new hold). The guard: a run that would remove more than MAX_REMOVE_COUNT photos or
    MAX_REMOVE_FRACTION of the mirror removes nothing, and holds the same set. It clears by itself: a later run
    within the limits (the album recovered) drops the hold; the identical set for HOLD_RELEASE_SECONDS goes ahead."""
    if not gone:
        return set(), None
    if len(gone) <= MAX_REMOVE_COUNT and len(gone) <= MAX_REMOVE_FRACTION * mirror_size:
        return set(gone), None
    if hold and set(hold.get("guids", [])) == gone:
        if now - hold["since"] >= HOLD_RELEASE_SECONDS:
            return set(gone), None
        return set(), hold
    return set(), {"since": now, "guids": sorted(gone)}


class AlbumSync:
    def __init__(self, link, photo_root, folder, state_path, fetcher=None, clock=time.time):
        link = (link or "").strip()
        self.token = parse_link(link) if link and link != "null" else None
        if not FOLDER_RE.match(folder):
            raise ValueError("bad sync folder name")
        self.root = Path(photo_root).resolve()
        self.folder = self.root / folder
        self.state_path = Path(state_path)
        self.fetcher = fetcher or UrlLibFetcher()
        self.clock = clock
        self._lock = threading.Lock()
        self._status = {"state": "disabled" if not self.token else "starting", "photos": 0,
                        "held_removals": 0, "last_ok": None, "last_attempt": None}
        self.state = self._load()
        if self.token:
            self._status["last_ok"] = self.state.last_ok
            self._status["photos"] = len(self.state.files)

    # ---- state ----
    def _load(self) -> State:
        try:
            raw = json.loads(self.state_path.read_text())
            files = {g: v for g, v in raw.get("files", {}).items()
                     if GUID_RE.match(g) and re.match(r"^[A-Za-z0-9-]+\.(jpg|png|heic)$", v.get("name", ""))}
            return State(files, raw.get("hold"), raw.get("last_ok"))
        except (OSError, ValueError, AttributeError):
            return State()

    def _save(self):
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.state_path.parent, suffix=".tmp")
        with os.fdopen(fd, "w") as f:
            json.dump({"files": self.state.files, "hold": self.state.hold, "last_ok": self.state.last_ok}, f)
        os.replace(tmp, self.state_path)

    def status(self) -> dict:
        """What /status shows: no link, no names."""
        return dict(self._status)

    # ---- the album ----
    def _read_stream(self):
        """(photos list from webstream, base url of the server that answered)."""
        base = base_url(self.token)
        for _ in range(2):
            if not stream_host_ok(base):
                raise AlbumUnreachable("unexpected host")
            status, body = self.fetcher.post_json(base + "webstream", {"streamCtag": None})
            if status == 330:
                host = str(body.get("X-Apple-MMe-Host", ""))
                base = "https://{}/{}/sharedstreams/".format(host, self.token)
                continue
            if status != 200 or not isinstance(body.get("photos"), list):
                raise AlbumUnreachable("status {}".format(status))
            return body["photos"], base
        raise AlbumUnreachable("redirect loop")

    def _items(self, photos) -> dict:
        """guid -> Item for the photos worth showing: the largest version of each; videos and odd ids skipped."""
        items = {}
        for p in photos:
            guid = str(p.get("photoGuid", ""))
            if not GUID_RE.match(guid) or p.get("mediaAssetType") == "video":
                continue
            best = None
            for d in (p.get("derivatives") or {}).values():
                try:
                    size, checksum = int(d["fileSize"]), str(d["checksum"])
                except (KeyError, TypeError, ValueError):
                    continue
                if best is None or size > best[0]:
                    best = (size, checksum)
            if best:
                items[guid] = Item(guid, best[1], best[0], parse_time(p.get("dateCreated") or p.get("batchDateCreated")))
        return items

    def _urls(self, base, guids_wanted) -> dict:
        """checksum -> https URL, for the photos asked about (Apple answers with one URL per checksum)."""
        out = {}
        wanted = sorted(set(guids_wanted))
        for i in range(0, len(wanted), URL_BATCH):
            guids = wanted[i:i + URL_BATCH]
            status, body = self.fetcher.post_json(base + "webasseturls", {"photoGuids": guids})
            if status != 200 or not isinstance(body.get("items"), dict):
                raise AlbumUnreachable("status {}".format(status))
            for checksum, v in body["items"].items():
                try:
                    out[checksum] = "https://{}{}".format(v["url_location"], v["url_path"])
                except (KeyError, TypeError):
                    continue
        return out

    # ---- files: only inside self.folder, only names made here ----
    def _inside(self, name: str) -> Path:
        path = self.folder / name
        if path.parent != self.folder or path.is_symlink() or name.startswith("."):
            raise ValueError("refusing a path outside the sync folder")
        return path

    def _store(self, item: Item, data: bytes, ext: str) -> str:
        name = "{}.{}".format(item.guid, ext)
        dest = self._inside(name)
        fd, tmp = tempfile.mkstemp(dir=self.folder, prefix=".tmp-")
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.utime(tmp, (item.created, item.created))
        os.replace(tmp, dest)
        return name

    def _remove(self, guid: str):
        entry = self.state.files.pop(guid, None)
        if not entry:
            return
        try:
            path = self._inside(entry["name"])
            if path.is_file():
                path.unlink()
        except (ValueError, OSError) as e:
            log.warning("could not remove a mirrored file: %s", type(e).__name__)

    # ---- one run ----
    def run_once(self):
        if not self.token:
            return
        with self._lock:
            self._status["last_attempt"] = self.clock()
            try:
                self._run()
            except AlbumUnreachable as e:
                # keep everything as it was; the frame is unaffected
                log.warning("album not reachable this time (%s); keeping the last state", e)
                if self._status["state"] != "holding":
                    self._status["state"] = "unreachable"

    def _run(self):
        now = self.clock()
        photos, base = self._read_stream()
        items = self._items(photos)
        self.folder.parent.mkdir(parents=True, exist_ok=True)
        if self.folder.is_symlink():
            raise AlbumUnreachable("sync folder is a link")
        self.folder.mkdir(exist_ok=True)

        need = [i for g, i in items.items() if self.state.files.get(g, {}).get("checksum") != i.checksum]
        urls = self._urls(base, [i.guid for i in need]) if need else {}
        added = failed = 0
        for item in need:
            url = urls.get(item.checksum)
            if not url or not download_host_ok(url):
                failed += 1
                continue
            try:
                data = self.fetcher.get_bytes(url, MAX_DOWNLOAD_BYTES)
            except AlbumUnreachable:
                failed += 1
                continue
            ext = sniff_extension(data)
            if not ext:
                failed += 1
                continue
            old = self.state.files.get(item.guid)
            name = self._store(item, data, ext)
            if old and old["name"] != name:
                try:
                    self._inside(old["name"]).unlink(missing_ok=True)
                except (ValueError, OSError):
                    pass
            self.state.files[item.guid] = {"name": name, "checksum": item.checksum}
            added += 1

        gone = set(self.state.files) - set(items)
        remove, self.state.hold = decide_removals(gone, len(self.state.files), self.state.hold, now)
        for guid in remove:
            self._remove(guid)
        self.state.last_ok = now
        self._save()
        held = len(self.state.hold["guids"]) if self.state.hold else 0
        self._status.update({"state": "holding" if held else "ok", "photos": len(self.state.files),
                             "held_removals": held, "last_ok": now})
        log.info("album sync: %d photos, %d added, %d removed, %d held, %d not fetched",
                 len(self.state.files), added, len(remove), held, failed)

    def run_forever(self, minutes: int):
        time.sleep(10)
        while True:
            try:
                self.run_once()
            except Exception:  # a bug must not end the thread
                log.exception("album sync failed")
            time.sleep(max(5, minutes) * 60)
