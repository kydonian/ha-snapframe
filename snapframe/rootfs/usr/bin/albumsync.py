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

# The id in an older public link: https://www.icloud.com/sharedalbum/#<id> (the web stream API)
TOKEN_RE = re.compile(r"^[A-Za-z0-9]{5,64}$")
# The id in a newer link (albums made on iOS 27): https://photos.icloud.com/shared/album/<id> (the CloudKit API)
SHORT_GUID_RE = re.compile(r"^[A-Za-z0-9_-]{20,40}$")
# Apple's CloudKit servers: the first call goes to ckdatabasews.icloud.com, which names a partition pNNN-ckdatabasews.
CLOUDKIT_HOST = "ckdatabasews.icloud.com"
CLOUDKIT_PARTITION_RE = re.compile(r"^p\d{1,4}-ckdatabasews\.icloud\.com$")
CLOUDKIT_DB = "/database/1/com.apple.photos.cloud/production"
CLOUDKIT_QUERY = "CPLAssetAndMasterByAssetDateWithoutHiddenOrDeleted"
CLOUDKIT_PAGE = 200
CLOUDKIT_MAX_PAGES = 60
# Where CloudKit photo files are downloaded from: cvws-h2.icloud-content.com in the one real album seen.
CONTENT_HOST_RE = re.compile(r"^[a-z0-9-]+\.icloud-content\.com$")
# CloudKit file types the frame shows (HEIC is decoded by the add-on's resize route), and the stored extension.
CLOUDKIT_IMAGE_TYPES = {"public.jpeg": "jpg", "public.png": "png", "public.heic": "heic", "public.heif": "heic"}
# A photo id from Apple becomes a file name, so it may hold nothing but these.
GUID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,63}$")
# The folder name of the sync inside the photo library (the album the page shows).
FOLDER_RE = re.compile(r"^[^\W_][\w\- ().]{0,63}$")
# Apple's shared-stream servers: pNN-sharedstreams.icloud.com.
STREAM_HOST_RE = re.compile(r"^p\d{1,3}-sharedstreams\.icloud\.com$")
# Where the older web stream's photo files may be downloaded from.
DOWNLOAD_HOST_SUFFIXES = (".icloud.com", ".icloud-content.com")
# A guard that keeps removals back when a run would remove more than this many photos...
MAX_REMOVE_COUNT = 10
# ...or more than this share of the mirror.
MAX_REMOVE_FRACTION = 0.2
# A held removal that stays exactly the same this long is a real change, not a glitch: it goes ahead.
HOLD_RELEASE_SECONDS = 24 * 3600
# Largest accepted download. A download goes to disk in chunks, never into memory whole.
MAX_DOWNLOAD_BYTES = 40 * 1024 * 1024
DOWNLOAD_CHUNK = 64 * 1024
# The frame decodes HEIC and PNG whole, and that takes about 20 bytes a pixel: pictures above this many pixels are not
# taken (a 12 MP phone photo is 12.2 M). JPEG is decoded at reduced size and has no limit.
MAX_DECODE_PIXELS = 16_000_000
# A JPEG version whose long edge is at least this is shown instead of a HEIC original: 2048 px is what the page asks for.
SHOWN_EDGE = 2000
MIN_SHOWN_EDGE = 1600
# Photo guids asked about per request.
URL_BATCH = 50
BASE62 = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
HEIC_BRANDS = (b"heic", b"heix", b"hevc", b"hevx", b"heim", b"heis", b"mif1", b"msf1", b"heif")


class AlbumUnreachable(Exception):
    """The album could not be read this time. Never carries the link."""


def parse_link(value: str):
    """(kind, id) of a public album link: ("cloudkit", id) for https://photos.icloud.com/shared/album/<id>,
    ("stream", id) for https://www.icloud.com/sharedalbum/#<id> or a bare id. Raises ValueError that says which part
    is not supported, never the value."""
    from urllib.parse import urlsplit
    text = (value or "").strip()
    if "/" not in text and "#" not in text:  # a bare id
        if TOKEN_RE.match(text):
            return "stream", text
        raise ValueError("album link: not a link, and not an album id")
    parts = urlsplit(text)
    if parts.scheme != "https":
        raise ValueError("album link: the scheme is not https")
    if parts.username or parts.password or parts.port:
        raise ValueError("album link: it has a user, password or port")
    host = (parts.hostname or "").lower()
    if host not in ("photos.icloud.com", "www.icloud.com", "icloud.com"):
        raise ValueError("album link: the host is not photos.icloud.com or www.icloud.com")
    path = parts.path.rstrip("/").split("/")
    if len(path) == 4 and path[:3] == ["", "shared", "album"]:
        if SHORT_GUID_RE.match(path[3]):
            return "cloudkit", path[3]
        raise ValueError("album link: the id after /shared/album/ has an unexpected length or characters")
    if path == ["", "sharedalbum"]:
        if TOKEN_RE.match(parts.fragment):
            return "stream", parts.fragment
        raise ValueError("album link: the id after # has an unexpected length or characters")
    raise ValueError("album link: the path is not /shared/album/<id> or /sharedalbum/#<id>")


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


def content_host_ok(url: str) -> bool:
    from urllib.parse import urlsplit
    p = urlsplit(url)
    return p.scheme == "https" and p.port is None and not p.username and bool(CONTENT_HOST_RE.match(p.hostname or ""))


class UrlLibFetcher:
    """The real network: two calls, nothing else. Errors never carry the URL."""

    HEADERS = {"Origin": "https://www.icloud.com", "Referer": "https://www.icloud.com/sharedalbum/",
               "Content-Type": "text/plain", "Accept": "*/*", "User-Agent": "Mozilla/5.0 SnapFrame"}
    CLOUDKIT_HEADERS = {"Origin": "https://photos.icloud.com", "Content-Type": "text/plain", "Accept": "*/*",
                        "User-Agent": "Mozilla/5.0 SnapFrame"}

    def post_json(self, url, payload, cloudkit=False):
        """(status, parsed JSON body) of a POST. A 330 is data, not an error: it names the right server."""
        req = urllib.request.Request(url, data=json.dumps(payload).encode(), method="POST",
                                     headers=self.CLOUDKIT_HEADERS if cloudkit else self.HEADERS)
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

    def download(self, url, limit, out):
        """Copy the response body into the open file `out`, in chunks; refuse more than `limit` bytes."""
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 SnapFrame"})
        total = 0
        try:
            with urllib.request.urlopen(req, timeout=60) as r:  # noqa: S310 (host checked by the caller)
                while True:
                    chunk = r.read(DOWNLOAD_CHUNK)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > limit:
                        raise AlbumUnreachable("too large")
                    out.write(chunk)
        except (urllib.error.URLError, OSError) as e:
            raise AlbumUnreachable(type(e).__name__) from None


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
    # where to download it, when the listing already says (CloudKit); empty for the web stream, which asks separately
    url: str = ""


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


def _field(fields, name):
    v = (fields or {}).get(name)
    return v.get("value") if isinstance(v, dict) else None


def ck_choose(fields):
    """(file type, extension, download URL, size, checksum, pixel area) of the version of a CloudKit record to show, or
    None. A JPEG version is preferred to the original: the smallest one whose long edge is at least SHOWN_EDGE (else the
    largest of at least MIN_SHOWN_EDGE), because the page shows 2048 px at most and a JPEG is decoded cheaply. Failing
    that, the largest HEIC/PNG version with at most MAX_DECODE_PIXELS pixels and a long edge of at least MIN_SHOWN_EDGE (a
    thumbnail is never shown in place of a photo that is too big to decode)."""
    cands = []
    for key, v in (fields or {}).items():
        m = re.match(r"^res(.+)Res$", key)
        value = v.get("value") if isinstance(v, dict) else None
        if not m or not isinstance(value, dict) or not isinstance(value.get("downloadURL"), str):
            continue
        name = m.group(1)
        ftype = str(_field(fields, "res{}FileType".format(name)) or "").lower()
        ext = CLOUDKIT_IMAGE_TYPES.get(ftype)
        w, h = _field(fields, "res{}Width".format(name)), _field(fields, "res{}Height".format(name))
        if not ext or not isinstance(w, int) or not isinstance(h, int) or w <= 0 or h <= 0:
            continue
        size = value.get("size") if isinstance(value.get("size"), int) else 0
        url = value["downloadURL"].replace("${f}", "photo." + ext)
        cands.append((ftype, ext, url, size, str(value.get("fileChecksum") or ""), w * h, max(w, h)))
    jpegs = sorted((c for c in cands if c[1] == "jpg" and c[6] >= MIN_SHOWN_EDGE), key=lambda c: c[5])
    enough = [c for c in jpegs if c[6] >= SHOWN_EDGE]
    pick = enough[0] if enough else (jpegs[-1] if jpegs else None)
    if pick is None:
        small = [c for c in cands if c[5] <= MAX_DECODE_PIXELS and c[6] >= MIN_SHOWN_EDGE]
        pick = max(small, key=lambda c: c[5]) if small else None
    return pick[:6] if pick else None


def ck_items(records, into=None):
    """(guid -> Item, the records left over) for the still photos among a CloudKit album's records (a CPLAsset and its
    CPLMaster each). An edited photo's own versions win over the original's. Videos are skipped; the file name is a hash
    of Apple's record name. Records are taken a page at a time: the left-over ones (an asset whose master has not come
    yet, a master not yet used) are passed in again with the next page, so a long album is never held whole."""
    import hashlib
    used, matched = set(), set()
    masters = {r["recordName"]: r for r in records
               if isinstance(r, dict) and r.get("recordType") == "CPLMaster" and isinstance(r.get("recordName"), str)}
    items = into if into is not None else {}
    for r in records:
        if not isinstance(r, dict) or r.get("recordType") != "CPLAsset" or not isinstance(r.get("recordName"), str):
            continue
        fields = r.get("fields") or {}
        ref = _field(fields, "masterRef")
        master = masters.get(ref.get("recordName")) if isinstance(ref, dict) else None
        if not master:
            continue
        matched.add(r["recordName"])
        used.add(master["recordName"])
        mf = master.get("fields") or {}
        duration = _field(fields, "duration")
        if (isinstance(duration, (int, float)) and duration > 0) or "movie" in str(_field(mf, "resOriginalFileType") or ""):
            continue
        chosen = ck_choose(fields) or ck_choose(mf)
        if not chosen:
            continue
        _, _, url, size, checksum, _ = chosen
        guid = "ck-" + hashlib.sha256(r["recordName"].encode()).hexdigest()[:32]
        date = _field(fields, "assetDate")
        created = date / 1000 if isinstance(date, (int, float)) and date > 0 else time.time()
        tag = checksum or str(r.get("recordChangeTag") or "") + str(master.get("recordChangeTag") or "") or str(size)
        items[guid] = Item(guid, tag, size, created, url)
    left = [r for r in records if isinstance(r, dict) and r.get("recordName") not in matched | used]
    return items, left


class AlbumSync:
    def __init__(self, link, photo_root, folder, state_path, fetcher=None, clock=time.time):
        link = (link or "").strip()
        self.kind, self.token = parse_link(link) if link and link != "null" else (None, None)
        if not FOLDER_RE.match(folder):
            raise ValueError("bad sync folder name")
        self.root = Path(photo_root).resolve()
        self.folder = self.root / folder
        self.state_path = Path(state_path)
        self.fetcher = fetcher or UrlLibFetcher()
        self.clock = clock
        self._lock = threading.Lock()
        # called after every successful run (the page's picture cache is brought up to date there)
        self.after_run = None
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

    # ---- the newer link: CloudKit ----
    def _ck_post(self, url, payload):
        status, body = self.fetcher.post_json(url, payload, cloudkit=True)
        if status != 200 or not isinstance(body, dict):
            raise AlbumUnreachable("status {}".format(status))
        return body

    def _read_cloudkit(self) -> dict:
        """guid -> Item (with its download URL) for every still photo of a CloudKit album."""
        from urllib.parse import quote, urlsplit
        body = self._ck_post("https://{}{}/public/records/resolve?remapEnums=true".format(CLOUDKIT_HOST, CLOUDKIT_DB),
                             {"shortGUIDs": [{"value": self.token}]})
        result = (body.get("results") or [{}])[0]
        access = result.get("anonymousPublicAccess") or {}
        if (not isinstance(result, dict) or result.get("serverErrorCode") or result.get("requireAppleLogin")
                or not access.get("token") or not isinstance(result.get("zoneID"), dict)):
            raise AlbumUnreachable("album is not public or not found")
        partition = urlsplit(str(access.get("databasePartition", "")))
        if partition.scheme != "https" or not CLOUDKIT_PARTITION_RE.match(partition.hostname or "") or partition.port not in (None, 443):
            raise AlbumUnreachable("unexpected partition host")
        url = "https://{}{}/shared/records/query?remapEnums=true&publicAccessAuthToken={}".format(
            partition.hostname, CLOUDKIT_DB, quote(str(access["token"]), safe=""))
        items, left, marker = {}, [], ""
        for _ in range(CLOUDKIT_MAX_PAGES):
            payload = {"query": {"recordType": CLOUDKIT_QUERY, "filterBy": [{
                "fieldName": "direction", "comparator": "EQUALS", "fieldValue": {"value": "ASCENDING", "type": "STRING"}}]},
                "zoneID": result["zoneID"], "resultsLimit": CLOUDKIT_PAGE}
            if marker:
                payload["continuationMarker"] = marker
            page = self._ck_post(url, payload)
            batch = page.get("records")
            items, left = ck_items(left + (batch if isinstance(batch, list) else []), items)
            left = left[-CLOUDKIT_PAGE * 2:]  # only what a later page can still pair up
            nxt = page.get("continuationMarker") or ""
            if not nxt or not batch or nxt == marker:
                break
            marker = nxt
        else:
            raise AlbumUnreachable("album listing too long")
        return items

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

    def _fetch(self, item: Item, url: str):
        """Download to a temporary file in the folder, never into memory; (path, extension) or None."""
        fd, tmp = tempfile.mkstemp(dir=self.folder, prefix=".tmp-")
        try:
            with os.fdopen(fd, "wb") as f:
                self.fetcher.download(url, MAX_DOWNLOAD_BYTES, f)
            with open(tmp, "rb") as f:
                ext = sniff_extension(f.read(16))
            if ext:
                return tmp, ext
        except AlbumUnreachable:
            pass
        except OSError as e:
            log.warning("could not write a download: %s", type(e).__name__)
        try:
            os.unlink(tmp)
        except OSError:
            pass
        return None

    def _store(self, item: Item, tmp: str, ext: str) -> str:
        name = "{}.{}".format(item.guid, ext)
        dest = self._inside(name)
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
        if self.kind == "cloudkit":
            items = self._read_cloudkit()
        else:
            photos, base = self._read_stream()
            items = self._items(photos)
        self.folder.parent.mkdir(parents=True, exist_ok=True)
        if self.folder.is_symlink():
            raise AlbumUnreachable("sync folder is a link")
        self.folder.mkdir(exist_ok=True)

        need = [i for g, i in items.items() if self.state.files.get(g, {}).get("checksum") != i.checksum]
        urls = self._urls(base, [i.guid for i in need]) if need and self.kind != "cloudkit" else {}
        added = failed = 0
        for item in need:
            url = item.url if self.kind == "cloudkit" else urls.get(item.checksum)
            if not url or not (content_host_ok(url) if self.kind == "cloudkit" else download_host_ok(url)):
                failed += 1
                continue
            got = self._fetch(item, url)
            if not got:
                failed += 1
                continue
            old = self.state.files.get(item.guid)
            name = self._store(item, got[0], got[1])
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
        if self.after_run:
            try:
                self.after_run()
            except Exception:  # a failed follow-up must not fail the sync
                log.exception("after-sync step failed")

    def run_forever(self, minutes: int):
        time.sleep(10)
        while True:
            try:
                self.run_once()
            except Exception:  # a bug must not end the thread
                log.exception("album sync failed")
            time.sleep(max(5, minutes) * 60)
