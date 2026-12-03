#!/usr/bin/env python3
"""
Skin Studio: a local web GUI for the skin library.

Shows every Android and iOS skin (local zips + manifest.json), checks each one against the R2 bucket, and runs
jobs from the browser:
  - Convert to iOS   scripts/convert_android_to_ios.py (needs UnityPy 1.25, see the launcher)
  - Upload           zip + image to R2, verified by size, recorded in a batch manifest (docs/skin-upload-manifest.md)
  - Normalize        scripts/normalize_android_zips.py / scripts/normalize_zip_folders.py
  - Sync to DB       writes a batch manifest for skins that are already on R2 and, when the backend is set up
                     (.env, see below), imports it into the database right away. Upload does the same.
  - Rename           changes the hero/skin name shown in the app (database only; zip, image and R2 keys stay)
  - Enable / Disable shows or hides skins in the app (database row only, files stay on R2)
  - Remove everywhere deletes the database row and the R2 zip + image (through the backend), then moves the
                     local files to the Trash
  - Add skin         imports a new zip (+ optional image) into android/ or ios/, normalized, into manifest.json
  - Match renames    runs automatically after each R2 listing: a skin renamed on R2 (same platform, hero and
                     byte size, only one candidate) gets the same name locally: zip, image and manifest.json
  - Download images  runs automatically after each R2 listing: images on R2 that are missing locally are
                     downloaded into images/<platform>/ (local images are never overwritten)
  - Open Extractor   starts the Extractor viewer (extractor/viewer/server.py) if it isn't running and opens it
  - Delete           moves the local zip + image to the macOS Trash (never touches R2: the backend deletes
                     skins together with their database row)

Jobs run one at a time in the background, so manifest.json is never written by two jobs at once.
The server only listens on 127.0.0.1.

Backend (database) sync needs a .env file next to manifest.json (see .env.example):
    NEVERLOSE_API=https://api.neverlosemods.store
    SKIN_SYNC_TOKEN=nlss_...      # the same value as SKIN_SYNC_TOKEN on the backend server
Without it, Skin Studio works as before: batch manifests are copied to the clipboard for the admin panel.

Usage:
    ./"Skin Studio.command"                      # creates .venv with UnityPy on first run, then starts
    .venv/bin/python scripts/skin_studio.py [--port 8765] [--no-browser]
"""
import argparse
import glob
import json
import mimetypes
import os
import queue
import re
import shutil
import ssl
import subprocess
import tempfile
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request
import uuid
import webbrowser
import zipfile
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

SCRIPTS = Path(__file__).resolve().parent
ROOT = SCRIPTS.parent
UI_FILE = SCRIPTS / "skin_studio" / "index.html"
BUCKET = "r2:mlbb-skins"
PLATFORMS = ("android", "ios")
IMAGE_EXTS = (".jpg", ".jpeg", ".png")
MANIFEST = "manifest.json"
ZIP_PATH = re.compile(r"^(android|ios)/[^/\\]+\.zip$")

os.chdir(ROOT)  # the skin scripts all use paths relative to the repo root
sys.path.insert(0, str(SCRIPTS))
import import_new_skins  # noqa: E402
import normalize_android_zips  # noqa: E402
import normalize_zip_folders  # noqa: E402

STAGING = Path(tempfile.mkdtemp(prefix="skin_studio_staging_"))
# The page is read from disk on every load, but this process keeps the Python code it started with. Track the
# code's timestamps so the page can ask for a restart instead of failing in confusing ways after an update.
CODE_FILES = [Path(__file__), SCRIPTS / "convert_android_to_ios.py", SCRIPTS / "import_new_skins.py",
              SCRIPTS / "normalize_android_zips.py", SCRIPTS / "normalize_zip_folders.py",
              SCRIPTS / "SkinConvertor" / "mlbb_ios_converter.py"]


def code_stamp():
    return max((p.stat().st_mtime for p in CODE_FILES if p.exists()), default=0)


STARTED_STAMP = code_stamp()
NAME_CHARS = re.compile(r"^[A-Za-z0-9 _\-'.]{1,64}$")
IMAGE_SIZE = (160, 260)
MAX_UPLOAD = 2 * 1024 ** 3


# ---------------------------------------------------------------- R2

class R2Index:
    """Cached listing of every object in the bucket: key -> size."""

    def __init__(self):
        self.objects = None
        self.error = None
        self.fetched_at = None
        self._lock = threading.Lock()

    def refresh(self):
        with self._lock:
            try:
                out = subprocess.run(["rclone", "lsjson", "-R", "--files-only", "--no-modtime", "--no-mimetype", BUCKET],
                                     capture_output=True, text=True, timeout=600)
                if out.returncode:
                    raise RuntimeError(rclone_error(out.stderr))
                self.objects = {o["Path"]: o["Size"] for o in json.loads(out.stdout)}
                self.error = None
            except Exception as exc:
                self.error = str(exc)
            self.fetched_at = time.time()

    def ensure(self):
        if self.fetched_at is None:
            self.refresh()

    def get(self, key):
        return (self.objects or {}).get(key)

    def put(self, key, size):
        if self.objects is not None:
            self.objects[key] = size

    def drop(self, key):
        if self.objects is not None:
            self.objects.pop(key, None)


def rclone_error(stderr):
    lines = [l for l in stderr.strip().splitlines() if l.strip()]
    for line in reversed(lines):
        m = re.search(r"api error (\w+): (.*)", line)
        if m:
            return f"{m.group(1)}: {m.group(2)}"
    return lines[-1] if lines else "rclone failed"


def rclone_upload(local, key):
    out = subprocess.run(["rclone", "copyto", "--s3-no-check-bucket", local, f"{BUCKET}/{key}"],
                         capture_output=True, text=True, timeout=1800)
    if out.returncode:
        raise RuntimeError(rclone_error(out.stderr))


def rclone_download(key, local):
    out = subprocess.run(["rclone", "copyto", f"{BUCKET}/{key}", local], capture_output=True, text=True, timeout=600)
    if out.returncode:
        raise RuntimeError(rclone_error(out.stderr))


def rclone_size(key):
    out = subprocess.run(["rclone", "lsjson", "--no-modtime", "--no-mimetype", f"{BUCKET}/{key}"], capture_output=True, text=True, timeout=120)
    if out.returncode:
        raise RuntimeError(rclone_error(out.stderr))
    found = json.loads(out.stdout or "[]")
    return found[0]["Size"] if found else None


def rclone_delete(key):
    out = subprocess.run(["rclone", "deletefile", f"{BUCKET}/{key}"], capture_output=True, text=True, timeout=120)
    if out.returncode and "not found" not in out.stderr.lower():
        raise RuntimeError(rclone_error(out.stderr))


r2 = R2Index()


# ---------------------------------------------------------------- backend (database)

def read_env_file(path):
    """KEY=VALUE lines of a .env file (no shell syntax). Environment variables win over the file."""
    values = {}
    try:
        for line in Path(path).read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, _, value = line.partition("=")
                values[key.strip()] = value.strip().strip('"').strip("'")
    except OSError:
        pass
    return {**values, **{k: v for k, v in os.environ.items() if k in ("NEVERLOSE_API", "SKIN_SYNC_TOKEN")}}


def tls_context():
    """python.org's Python ships without CA certificates until "Install Certificates.command" is run. Fall back to
    the certificates macOS itself uses, so HTTPS to the backend works either way."""
    ctx = ssl.create_default_context()
    if not ctx.get_ca_certs() and os.path.exists("/etc/ssl/cert.pem"):
        ctx.load_verify_locations("/etc/ssl/cert.pem")
    return ctx


TLS = tls_context()


class Backend:
    """The skins table on the NeverLose backend (/admin/v1/skins), reached with SKIN_SYNC_TOKEN.
    Keeps a cached copy of every row: zip_key -> row."""

    def __init__(self):
        cfg = read_env_file(ROOT / ".env")
        self.base = (cfg.get("NEVERLOSE_API") or "https://api.neverlosemods.store").rstrip("/")
        self.token = cfg.get("SKIN_SYNC_TOKEN", "")
        self.rows = None
        self.error = None if self.configured else "not set up"
        self.fetched_at = None
        self._lock = threading.Lock()

    @property
    def configured(self):
        return self.token.startswith("nlss_")

    def call(self, method, path="", body=None):
        data = json.dumps(body).encode() if body is not None else None
        headers = {"Authorization": f"Bearer {self.token}", "User-Agent": "SkinStudio/1.0"}
        if data is not None:  # Fastify rejects a JSON content type with an empty body (e.g. on DELETE)
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(f"{self.base}/admin/v1/skins{path}", data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=120, context=TLS) as res:
                return json.loads(res.read() or b"{}")
        except urllib.error.HTTPError as exc:
            try:
                err = json.loads(exc.read() or b"{}")
            except ValueError:
                err = {}
            raise RuntimeError(f"backend said HTTP {exc.code}: {err.get('message') or err.get('error') or exc.reason}")
        except urllib.error.URLError as exc:
            raise RuntimeError(f"can't reach {self.base}: {exc.reason}")

    def refresh(self):
        if not self.configured:
            return
        with self._lock:
            try:
                rows, page = {}, 1
                while True:
                    res = self.call("GET", f"?page={page}&page_size=200")
                    for r in res["skins"]:
                        rows[r["zipKey"]] = {"id": r["id"], "hero": r["hero"], "skin": r["skin"], "enabled": r["enabled"],
                                             "bytes": r["bytes"], "files": r["files"], "image_key": r["imageKey"]}
                    if page >= res.get("total_pages", 1):
                        break
                    page += 1
                self.rows = rows
                self.error = None
            except Exception as exc:
                self.error = str(exc)
            self.fetched_at = time.time()

    def ensure(self):
        if self.configured and self.fetched_at is None:
            self.refresh()

    def get(self, zip_key):
        return (self.rows or {}).get(zip_key)


backend = Backend()


# ---------------------------------------------------------------- Extractor viewer

EXTRACTOR = ROOT / "extractor"
EXTRACTOR_STATE = EXTRACTOR / ".cache" / "viewer.json"  # written by the viewer once it listens
EXTRACTOR_LOG = EXTRACTOR / ".cache" / "viewer.log"
extractor_lock = threading.Lock()


def running_extractor():
    """URL of the Extractor viewer if one is running (started here or with Extractor.command), else None."""
    try:
        info = json.loads(EXTRACTOR_STATE.read_text())
        os.kill(int(info["pid"]), 0)
        with urllib.request.urlopen(info["url"] + "/", timeout=3) as res:
            return info["url"] if res.status == 200 else None
    except Exception:
        return None


def start_extractor():
    """Returns the Extractor viewer's URL, starting it first when needed (from the same .venv, port 8766 or the
    next free one). It runs in this Terminal's process group, so Ctrl+C on Skin Studio stops it too."""
    with extractor_lock:
        url = running_extractor()
        if url:
            return url
        EXTRACTOR_LOG.parent.mkdir(parents=True, exist_ok=True)
        EXTRACTOR_STATE.unlink(missing_ok=True)
        log = open(EXTRACTOR_LOG, "w")
        proc = subprocess.Popen([sys.executable, "-u", "viewer/server.py"], cwd=EXTRACTOR, stdout=log,
                                stderr=subprocess.STDOUT, env={**os.environ, "PORT": os.environ.get("EXTRACTOR_PORT", "8766")})
        deadline = time.time() + 30
        while time.time() < deadline:
            if proc.poll() is not None:
                tail = EXTRACTOR_LOG.read_text().strip().splitlines()[-1:] or ["no output"]
                raise RuntimeError(f"the Extractor stopped: {tail[0]} (log: {EXTRACTOR_LOG.relative_to(ROOT)})")
            url = running_extractor()
            if url:
                return url
            time.sleep(0.3)
        raise RuntimeError(f"the Extractor didn't start in 30 seconds (log: {EXTRACTOR_LOG.relative_to(ROOT)})")


# ---------------------------------------------------------------- local library

_manifest_cache = []
_zip_cache = {}  # path -> (mtime, size, files, layout issues)


def load_manifest():
    """manifest.json, or the last good copy if a job is writing it right now."""
    global _manifest_cache
    try:
        _manifest_cache = json.load(open(MANIFEST))
    except (OSError, json.JSONDecodeError):
        pass
    return _manifest_cache


def save_manifest(m):
    tmp = MANIFEST + ".tmp"
    with open(tmp, "w") as f:
        json.dump(m, f, indent=2)
    os.replace(tmp, MANIFEST)


MANIFEST_BACKUPS = "manifests/manifest-backups"


def check_manifest_text(text):
    """Parses manifest.json text typed in the page. Returns (entries, None) or (None, error message)."""
    try:
        m = json.loads(text)
    except json.JSONDecodeError as exc:
        return None, f"Not valid JSON: {exc.msg} (line {exc.lineno}, column {exc.colno})"
    if not isinstance(m, list):
        return None, "manifest.json must be a list [ ... ] of skin entries"
    seen = {}
    for i, e in enumerate(m, 1):
        where = f"entry {i}" + (f" ({e.get('file')})" if isinstance(e, dict) and e.get("file") else "")
        if not isinstance(e, dict):
            return None, f"{where} is not an object {{ ... }}"
        for key in ("file", "platform", "hero", "skin"):
            if not isinstance(e.get(key), str) or not e[key].strip():
                return None, f'{where}: "{key}" must be a non-empty text value'
        if not ZIP_PATH.match(e["file"]):
            return None, f'{where}: "file" must look like android/Hero_Skin.zip or ios/Hero_Skin.zip'
        if e["platform"] != e["file"].split("/", 1)[0]:
            return None, f'{where}: "platform" is "{e["platform"]}" but the file is in {e["file"].split("/", 1)[0]}/'
        for key in ("files", "bytes"):
            if key in e and (not isinstance(e[key], int) or isinstance(e[key], bool) or e[key] < 0):
                return None, f'{where}: "{key}" must be a whole number'
        low = e["file"].lower()
        if low in seen:
            return None, f'{where} has the same file as entry {seen[low]} (names that differ only in capital letters are the same file on this Mac)'
        seen[low] = i
    return m, None


def zip_info(path, platform):
    st = os.stat(path)
    cached = _zip_cache.get(path)
    if cached and cached[:2] == (st.st_mtime, st.st_size):
        return cached[2], cached[3]
    try:
        with zipfile.ZipFile(path) as z:
            files = len([n for n in z.namelist() if not n.endswith("/")])
        checker = normalize_android_zips if platform == "android" else normalize_zip_folders
        issues = checker.reasons(path)
    except Exception as exc:
        files, issues = None, [f"unreadable zip: {exc}"]
    _zip_cache[path] = (st.st_mtime, st.st_size, files, issues)
    return files, issues


def local_image(platform, stem, entry):
    img = (entry or {}).get("image")
    if img and os.path.exists(img):
        return img
    for ext in IMAGE_EXTS:
        p = f"images/{platform}/{stem}{ext}"
        if os.path.exists(p):
            return p
    return None


def r2_image_key(platform, stem):
    for ext in IMAGE_EXTS:
        key = f"{platform}/images/{stem}{ext}"
        if r2.get(key) is not None:
            return key
    return None


def batch_listing():
    """zip_key -> bytes from the newest batch manifest that lists it."""
    listed = {}
    for p in sorted(glob.glob("manifests/batch-*.json")):
        try:
            for e in json.load(open(p)):
                listed[e["zip_key"]] = e.get("bytes")
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return listed


def split_stem(stem):
    hero, _, skin = stem.partition("_")
    return hero, skin


def inventory():
    manifest = load_manifest()
    by_file = {e["file"]: e for e in manifest}
    listed = batch_listing()
    files = set(by_file)
    for platform in PLATFORMS:
        files.update(f"{platform}/{os.path.basename(p)}" for p in glob.glob(f"{platform}/*.zip"))
    if r2.objects:
        for key in r2.objects:
            m = re.match(r"^(android|ios)/zip/([^/]+\.zip)$", key)
            if m:
                files.add(f"{m.group(1)}/{m.group(2)}")

    items = []
    for f in sorted(files, key=str.lower):
        platform, name = f.split("/", 1)
        stem = name[:-4]
        entry = by_file.get(f)
        hero, skin = (entry["hero"], entry["skin"]) if entry else split_stem(stem)
        row = backend.get(f"{platform}/zip/{name}")
        if row:  # the app shows the database name, which may have been renamed
            hero, skin = row["hero"], row["skin"]
        exists = os.path.exists(f)
        local_bytes = os.path.getsize(f) if exists else None
        mtime = os.path.getmtime(f) if exists else None
        nfiles, layout = zip_info(f, platform) if exists else (None, [])
        img = local_image(platform, stem, entry)
        zip_key = f"{platform}/zip/{name}"
        r2_bytes = r2.get(zip_key)
        r2_img = r2_image_key(platform, stem)

        if not exists:
            status = "r2_only" if r2_bytes is not None else "missing"
        elif r2_bytes is None:
            status = "not_uploaded"
        elif r2_bytes != local_bytes:
            status = "outdated"
        elif img and not r2_img:
            status = "image_missing"
        else:
            status = "synced"

        counterpart = f"{'ios' if platform == 'android' else 'android'}/{name}"
        items.append({
            "id": f,
            "platform": platform,
            "stem": stem,
            "hero": hero,
            "skin": skin,
            "exists": exists,
            "bytes": local_bytes,
            "files": nfiles,
            "mtime": mtime,
            "layout": layout,
            "image": img,
            "image_url": f"/media/{img[len('images/'):]}?v={int(os.path.getmtime(img))}" if img else None,
            "zip_key": zip_key,
            "r2_bytes": r2_bytes,
            "r2_image": r2_img,
            "status": status,
            "in_manifest": entry is not None,
            "listed": zip_key in listed,
            "listed_stale": zip_key in listed and r2_bytes is not None and listed[zip_key] != r2_bytes,
            "counterpart": counterpart if os.path.exists(counterpart) or by_file.get(counterpart) else None,
            "source": (entry or {}).get("source", ""),
            "db": backend.get(zip_key),
        })
    return {
        "items": items,
        "restart_needed": code_stamp() > STARTED_STAMP,
        "r2": {
            "ok": r2.error is None and r2.objects is not None,
            "error": r2.error,
            "objects": len(r2.objects or {}),
            "fetched_at": r2.fetched_at,
        },
        "db": {
            "configured": backend.configured,
            "ok": backend.configured and backend.error is None and backend.rows is not None,
            "error": backend.error,
            "rows": len(backend.rows or {}),
            "fetched_at": backend.fetched_at,
            "api": backend.base,
        },
    }


# ---------------------------------------------------------------- jobs

class Job:
    def __init__(self, kind, files, options):
        self.id = uuid.uuid4().hex[:8]
        self.kind = kind
        self.files = files
        self.options = options
        self.status = "queued"
        self.log = []
        self.percent = 0.0
        self.current = ""
        self.ok = 0
        self.failed = 0
        self.created = time.time()
        self.finished = None
        self.batch = None

    def write(self, msg):
        for line in str(msg).splitlines() or [""]:
            self.log.append(f"{time.strftime('%H:%M:%S')}  {line}")

    def to_json(self):
        return {
            "id": self.id, "kind": self.kind, "count": len(self.files), "status": self.status,
            "percent": round(self.percent, 1), "current": self.current, "ok": self.ok, "failed": self.failed,
            "created": self.created, "finished": self.finished, "batch": self.batch, "log": self.log[-400:],
        }


jobs = []
work_queue = queue.Queue()
# Held while a job runs, so a manifest.json edited in the page is never saved in the middle of a job.
job_lock = threading.Lock()
KIND_NAMES = {"pull_images": "Download images", "match_renames": "Match R2 renames", "import": "Add skin", "convert": "Convert to iOS", "upload": "Upload to R2",
              "normalize": "Normalize", "register": "Sync to DB", "delete": "Delete local files",
              "db_enable": "Enable in app", "db_disable": "Disable in app", "remove": "Remove everywhere",
              "rename": "Rename"}
DB_KINDS = ("db_enable", "db_disable", "remove", "rename")


def manifest_entry(m, f):
    entry = next((e for e in m if e["file"] == f), None)
    if entry is None:
        platform, name = f.split("/", 1)
        hero, skin = split_stem(name[:-4])
        entry = {"file": f, "platform": platform, "hero": hero, "skin": skin, "files": 0, "bytes": 0, "source": ""}
        m.append(entry)
    return entry


def write_batch(job, entries):
    """Appends entries to manifests/batch-<YYYYMMDD-HHMM>.json (merging if that minute's file exists)."""
    if not entries:
        return None
    os.makedirs("manifests", exist_ok=True)
    path = f"manifests/batch-{datetime.now():%Y%m%d-%H%M}.json"
    existing = []
    if os.path.exists(path):
        try:
            existing = json.load(open(path))
        except ValueError:
            existing = []
    keys = {e["zip_key"] for e in entries}
    merged = [e for e in existing if e["zip_key"] not in keys] + entries
    with open(path, "w") as f:
        json.dump(merged, f, indent=2)
    job.batch = path
    job.write(f"Batch manifest: {path} ({len(entries)} entr{'y' if len(entries) == 1 else 'ies'})")
    return path


def publish_batch(job, entries):
    """Writes the batch manifest, then imports it into the database (or, without a backend set up, copies it to
    the clipboard for the admin panel). A skin whose import fails counts as failed."""
    if not write_batch(job, entries):
        return
    if not backend.configured:
        copy_to_clipboard(job, json.dumps(entries, indent=2))
        job.write("Backend sync is not set up (.env), paste the JSON in the admin panel")
        return
    job.write(f"Importing {len(entries)} skin(s) into the database")
    try:
        res = backend.call("POST", "/import", {"entries": entries})
    except Exception as exc:
        job.failed += len(entries)
        job.ok = max(0, job.ok - len(entries))
        job.write(f"   database import FAILED: {exc}")
        job.write(f"   the batch manifest is saved, use Sync to DB to try again")
        return
    for r in res["results"]:
        what = {"new": "added to the app", "update": "updated (" + ", ".join(r.get("changes") or []) + ")",
                "unchanged": "already up to date"}.get(r["status"], f"FAILED: {r.get('error')}")
        job.write(f"   DB {r['platform']}/{r['hero']}_{r['skin']}: {what}")
        if r["status"] == "error":
            job.failed += 1
            job.ok = max(0, job.ok - 1)
    backend.refresh()


def batch_entry(entry, zip_key, image_key, files, size):
    return {
        "platform": entry["platform"], "hero": entry["hero"], "skin": entry["skin"],
        "zip_key": zip_key, "image_key": image_key, "files": files, "bytes": size,
        "source": entry.get("source", ""),
    }


def run_upload(job, files=None, start=0.0, span=100.0):
    files = files if files is not None else job.files
    entries = []
    for i, f in enumerate(files):
        job.current = f
        job.percent = start + span * i / max(len(files), 1)
        platform, name = f.split("/", 1)
        stem = name[:-4]
        try:
            if not os.path.exists(f):
                raise RuntimeError("local zip not found")
            local_bytes = os.path.getsize(f)
            zip_key = f"{platform}/zip/{name}"
            job.write(f"Uploading {f} ({local_bytes / 1e6:.1f} MB)")
            rclone_upload(f, zip_key)
            size = rclone_size(zip_key)
            if size != local_bytes:
                raise RuntimeError(f"R2 reports {size} bytes, local zip is {local_bytes}")
            r2.put(zip_key, size)

            m = load_manifest()
            entry = manifest_entry(m, f)
            img = local_image(platform, stem, entry)
            image_key = None
            if img:
                image_key = f"{platform}/images/{stem}{os.path.splitext(img)[1].lower()}"
                try:
                    rclone_upload(img, image_key)
                    img_size = rclone_size(image_key)
                    if img_size != os.path.getsize(img):
                        raise RuntimeError(f"R2 reports {img_size} bytes")
                    r2.put(image_key, img_size)
                except Exception as exc:
                    job.write(f"   image upload failed: {exc}")
                    image_key = None
            else:
                job.write("   no local image, uploaded without one")

            nfiles, _ = zip_info(f, platform)
            entry.update(files=nfiles, bytes=size)
            if img:
                entry["image"] = img
            save_manifest(m)
            entries.append(batch_entry(entry, zip_key, image_key, nfiles, size))
            job.ok += 1
            job.write(f"   done: {zip_key}" + (f" + {image_key}" if image_key else ""))
        except Exception as exc:
            job.failed += 1
            job.write(f"   FAILED {f}: {exc}")
    publish_batch(job, entries)
    return entries


def run_convert(job):
    try:
        import convert_android_to_ios
    except ImportError as exc:
        raise RuntimeError(
            f"Can't load the converter ({exc}). Start Skin Studio with \"Skin Studio.command\", "
            "which runs it from .venv with UnityPy installed.")
    upload_after = bool(job.options.get("upload"))
    share = 70.0 if upload_after else 100.0
    converted = []
    n = max(len(job.files), 1)
    for i, f in enumerate(job.files):
        job.current = f
        job.write(f"Converting {f}")

        def progress(value, message, i=i):
            job.percent = share * (i + value / 100.0) / n

        try:
            entry = convert_android_to_ios.convert(f, log=job.write, progress=progress)
            converted.append(entry["file"])
            job.ok += 1
        except Exception as exc:
            job.failed += 1
            job.write(f"   FAILED {f}: {exc}")
    if upload_after and converted:
        # From here on, "ok" counts skins that were converted and uploaded.
        convert_failed = job.failed
        job.ok = job.failed = 0
        run_upload(job, converted, start=share, span=100.0 - share)
        job.failed += convert_failed


def run_normalize(job):
    for i, f in enumerate(job.files):
        job.current = f
        job.percent = 100.0 * i / max(len(job.files), 1)
        platform = f.split("/", 1)[0]
        module = normalize_android_zips if platform == "android" else normalize_zip_folders
        try:
            issues = module.reasons(f)
            if not issues:
                job.write(f"{f}: already normalized")
                job.ok += 1
                continue
            job.write(f"{f}: {'; '.join(issues)}")
            module.fix_zip(f)
            nfiles, _ = zip_info(f, platform)
            m = load_manifest()
            entry = manifest_entry(m, f)
            entry.update(files=nfiles, bytes=os.path.getsize(f))
            save_manifest(m)
            job.ok += 1
            job.write("   fixed (upload it again to update R2)")
        except Exception as exc:
            job.failed += 1
            job.write(f"   FAILED {f}: {exc}")


def run_register(job):
    m = load_manifest()
    entries = []
    for f in job.files:
        job.current = f
        platform, name = f.split("/", 1)
        stem = name[:-4]
        zip_key = f"{platform}/zip/{name}"
        try:
            size = rclone_size(zip_key)
            if size is None:
                raise RuntimeError("not on R2, upload it first")
            r2.put(zip_key, size)
            entry = manifest_entry(m, f)
            image_key = r2_image_key(platform, stem)
            nfiles = zip_info(f, platform)[0] if os.path.exists(f) else entry.get("files")
            if os.path.exists(f) and os.path.getsize(f) != size:
                job.write(f"   note: {f} differs from R2, listing the R2 object ({size} bytes)")
            entries.append(batch_entry(entry, zip_key, image_key, nfiles, size))
            job.ok += 1
        except Exception as exc:
            job.failed += 1
            job.write(f"   FAILED {f}: {exc}")
    publish_batch(job, entries)


def copy_to_clipboard(job, text):
    """Puts text on the macOS clipboard. The job runs after the click, so the page itself can't."""
    try:
        subprocess.run(["pbcopy"], input=text, text=True, check=True, timeout=30)
        job.write("Copied the JSON to the clipboard")
    except Exception as exc:
        job.write(f"   couldn't copy to the clipboard: {exc}")


def move_to_trash(path):
    """Moves a file to the Trash with macOS's trash command, so it can be put back from Finder."""
    out = subprocess.run([shutil.which("trash") or "/usr/bin/trash", path], capture_output=True, text=True, timeout=60)
    if out.returncode or os.path.exists(path):
        raise RuntimeError(f"couldn't move {path} to the Trash: {out.stderr.strip() or 'unknown error'}")


def run_delete(job):
    """Moves local files to the Trash. This job never deletes from R2: Remove everywhere does, through the
    backend, together with the database row, otherwise the app would keep listing a skin whose files are gone."""
    for i, f in enumerate(job.files):
        job.current = f
        job.percent = 100.0 * i / max(len(job.files), 1)
        job.write(f"Removing local files of {f}")
        try:
            delete_local(job, f)
            job.ok += 1
        except Exception as exc:
            job.failed += 1
            job.write(f"   FAILED {f}: {exc}")


def delete_local(job, f):
    """Trash the local zip + image; drop the manifest.json entry once the zip is no longer on R2."""
    platform, name = f.split("/", 1)
    stem = name[:-4]
    m = load_manifest()
    entry = next((e for e in m if e["file"] == f), None)
    moved = 0
    for local in (f, local_image(platform, stem, entry)):
        if local and os.path.exists(local):
            move_to_trash(local)
            moved += 1
            job.write(f"   moved {local} to the Trash")
    if not moved:
        job.write("   no local files")
    if entry is not None and rclone_size(f"{platform}/zip/{name}") is None:
        save_manifest([e for e in m if e["file"] != f])
        job.write("   removed from manifest.json")
    elif entry is not None:
        job.write("   kept in manifest.json: the skin is still on R2 (use Remove everywhere)")


def run_db_enabled(job, enabled):
    for i, f in enumerate(job.files):
        job.current = f
        job.percent = 100.0 * i / max(len(job.files), 1)
        platform, name = f.split("/", 1)
        try:
            row = backend.get(f"{platform}/zip/{name}")
            if row is None:
                raise RuntimeError("not in the database, Sync to DB first")
            if row["enabled"] == enabled:
                job.write(f"{f}: already {'enabled' if enabled else 'disabled'}")
            else:
                backend.call("PATCH", f"/{row['id']}", {"enabled": enabled})
                row["enabled"] = enabled
                job.write(f"{f}: {'enabled, now shown in the app' if enabled else 'disabled, hidden from the app'}")
            job.ok += 1
        except Exception as exc:
            job.failed += 1
            job.write(f"   FAILED {f}: {exc}")


def run_rename(job):
    """Changes the hero/skin name the app shows. Only the database row changes: the zip, the image, their R2 keys
    and manifest.json keep their names, so nothing is re-uploaded."""
    hero, skin = job.options["hero"], job.options["skin"]
    for i, f in enumerate(job.files):
        job.current = f
        job.percent = 100.0 * i / max(len(job.files), 1)
        platform, name = f.split("/", 1)
        try:
            row = backend.get(f"{platform}/zip/{name}")
            if row is None:
                raise RuntimeError("not in the database, Sync to DB first")
            if (row["hero"], row["skin"]) == (hero, skin):
                job.write(f"{f}: already named {hero} / {skin}")
            else:
                backend.call("PATCH", f"/{row['id']}", {"hero": hero, "skin": skin, "rename_files": False})
                job.write(f"{f}: renamed {row['hero']} / {row['skin']} to {hero} / {skin}")
                row.update(hero=hero, skin=skin)
            job.ok += 1
        except Exception as exc:
            job.failed += 1
            job.write(f"   FAILED {f}: {exc}")


def run_remove(job):
    """Deletes a skin everywhere: the database row and its R2 files (the backend deletes both), R2 files that have
    no row (deleted here with rclone), then the local zip + image and the manifest.json entry."""
    for i, f in enumerate(job.files):
        job.current = f
        job.percent = 100.0 * i / max(len(job.files), 1)
        platform, name = f.split("/", 1)
        stem, zip_key = name[:-4], f"{platform}/zip/{name}"
        job.write(f"Removing {f} everywhere")
        try:
            row = backend.get(zip_key)
            if row is not None:
                backend.call("DELETE", f"/{row['id']}")
                backend.rows.pop(zip_key, None)
                job.write("   deleted the database row and its R2 files (backend)")
                r2.drop(zip_key)
                if row.get("image_key"):
                    r2.drop(row["image_key"])
            # Whatever is still on R2 (no row, or an image the row didn't point at).
            for key in [zip_key] + [f"{platform}/images/{stem}{ext}" for ext in IMAGE_EXTS]:
                if r2.get(key) is not None:
                    rclone_delete(key)
                    r2.drop(key)
                    job.write(f"   deleted {key} from R2")
            delete_local(job, f)
            job.ok += 1
        except Exception as exc:
            job.failed += 1
            job.write(f"   FAILED {f}: {exc}")


def slug(name):
    """Display name -> slug, per docs/skin-upload-manifest.md: drop spaces, ' and . and keep the case."""
    return re.sub(r"[ '.]", "", name)


def check_name(label, name):
    if not NAME_CHARS.match(name) or not re.search(r"[A-Za-z0-9]", name):
        raise ValueError(f"{label} may use letters, digits, space, _ - ' . (up to 64 characters)")


def import_android(archive, dest):
    """Copies the zip with anything above dragon2017/ stripped, then normalizes it to the game layout."""
    tmp = dest + ".tmp"
    with zipfile.ZipFile(archive) as src, zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as out:
        for info in src.infolist():
            if info.is_dir():
                continue
            parts = info.filename.split("/")
            if "dragon2017" in parts:
                parts = parts[parts.index("dragon2017"):]
            out.writestr(zipfile.ZipInfo("/".join(parts), info.date_time), src.read(info), zipfile.ZIP_DEFLATED)
    os.replace(tmp, dest)
    normalize_android_zips.fix_zip(dest)
    with zipfile.ZipFile(dest) as z:
        names = z.namelist()
    if not any(re.match(r"^dragon2017/assets/(Art|UI|Audio)/android/.+", n) for n in names):
        raise RuntimeError("no Art/UI/Audio files found: this doesn't look like a skin zip")


def save_image(src, dest):
    """Cover-crops to 160x260 (anchored at the top, where the character's face is) and saves a JPEG."""
    from PIL import Image, ImageOps
    with Image.open(src) as im:
        im = ImageOps.exif_transpose(im).convert("RGB")
        ImageOps.fit(im, IMAGE_SIZE, Image.LANCZOS, centering=(0.5, 0.0)).save(dest, "JPEG", quality=85)


def run_import(job):
    o = job.options
    platform, hero, skin = o["platform"], o["hero"], o["skin"]
    f = job.files[0]
    stem = f.split("/", 1)[1][:-4]
    archive = STAGING / o["zip_token"]
    job.current = f
    job.write(f"Adding {o['source']} as {f}")
    try:
        with zipfile.ZipFile(archive) as z:
            bad = z.testzip()
            names = z.namelist()
        if bad:
            raise RuntimeError(f"the zip is damaged at {bad}")
        android_layout = any(re.search(r"(^|/)(Art|UI|Audio)/android/", n, re.I) for n in names)
        # Build in staging and only move into android/ or ios/ once it's valid, so a failed
        # replace never damages the existing zip.
        out_dir = STAGING / f"{o['zip_token']}_out"
        out_dir.mkdir()
        built = str(out_dir / f"{stem}.zip")
        if platform == "android":
            import_android(str(archive), built)
        else:
            if android_layout:
                raise RuntimeError("this is an Android skin (it has android/ folders). Add it as Android, "
                                   "then use Convert to iOS")
            import_new_skins.import_skin(str(archive), o["hero_slug"], o["skin_slug"], str(out_dir))
            with zipfile.ZipFile(built) as z:
                roots = {n.split("/")[1] for n in z.namelist() if n.count("/") >= 2}
            if normalize_zip_folders.reasons(built) or not roots & {"Art", "UI", "Audio"}:
                raise RuntimeError("no Art/UI/Audio folders found: this doesn't look like a skin zip")
        shutil.move(built, f)
        shutil.rmtree(out_dir, ignore_errors=True)
        nfiles, issues = zip_info(f, platform)
        job.write(f"   saved {f} ({nfiles} files, {os.path.getsize(f) / 1e6:.1f} MB)")
        for issue in issues:
            job.write(f"   warning: {issue}")

        image = None
        if o.get("image_token"):
            try:
                image = f"images/{platform}/{stem}.jpg"
                os.makedirs(os.path.dirname(image), exist_ok=True)
                save_image(STAGING / o["image_token"], image)
                job.write(f"   saved image {image} (160x260)")
            except Exception as exc:
                image = None
                job.write(f"   warning: couldn't use the image ({exc}), added without one")

        m = load_manifest()
        old = next((e for e in m if e["file"] == f), {})
        entry = {"file": f, "platform": platform, "hero": hero, "skin": skin, "files": nfiles,
                 "bytes": os.path.getsize(f), "source": o["source"]}
        image = image or (old.get("image") if old.get("image") and os.path.exists(old["image"]) else None)
        if image:
            entry["image"] = image
        save_manifest([e for e in m if e["file"] != f] + [entry])
        job.write("   " + ("replaced in" if old else "added to") + " manifest.json")
        job.ok += 1
    except Exception as exc:
        job.failed += 1
        job.write(f"   FAILED: {exc}")
    finally:
        for token in (o.get("zip_token"), o.get("image_token")):
            if token:
                (STAGING / token).unlink(missing_ok=True)
                shutil.rmtree(STAGING / f"{token}_out", ignore_errors=True)
    if job.ok and o.get("upload"):
        job.ok = 0
        run_upload(job, [f], start=50.0, span=50.0)


def run_pull_images(job):
    for i, f in enumerate(job.files):
        job.current = f
        job.percent = 100.0 * i / max(len(job.files), 1)
        platform, name = f.split("/", 1)
        stem = name[:-4]
        try:
            m = load_manifest()
            entry = next((e for e in m if e["file"] == f), None)
            if local_image(platform, stem, entry):
                job.write(f"{f}: already has a local image")
                job.ok += 1
                continue
            key = r2_image_key(platform, stem)
            if key is None:
                raise RuntimeError("no image on R2")
            dest = f"images/{platform}/{stem}{os.path.splitext(key)[1]}"
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            rclone_download(key, dest + ".part")
            if os.path.getsize(dest + ".part") != r2.get(key):
                os.remove(dest + ".part")
                raise RuntimeError("downloaded size doesn't match R2")
            os.replace(dest + ".part", dest)
            if entry is not None:
                entry["image"] = dest
                save_manifest(m)
            job.write(f"{f}: downloaded {dest}")
            job.ok += 1
        except Exception as exc:
            job.failed += 1
            job.write(f"   FAILED {f}: {exc}")


def find_r2_renames():
    """Pairs of (local file, R2 file) where a skin was renamed on R2 but not on this Mac: the local zip is not on R2,
    and exactly one R2-only zip has the same platform, hero and byte size (and vice versa)."""
    if not r2.objects:
        return []
    manifest = load_manifest()
    names = {e["file"] for e in manifest}
    for platform in PLATFORMS:
        names.update(f"{platform}/{os.path.basename(p)}" for p in glob.glob(f"{platform}/*.zip"))
    hero_of = lambda f: f.split("/", 1)[1].split("_", 1)[0].lower()
    local_only, r2_only = [], []
    for f in names:
        if os.path.exists(f) and r2.get(f"{f.split('/', 1)[0]}/zip/{f.split('/', 1)[1]}") is None:
            local_only.append((f, os.path.getsize(f)))
    for key, size in r2.objects.items():
        m = re.match(r"^(android|ios)/zip/([^/]+\.zip)$", key)
        if m and not os.path.exists(f"{m.group(1)}/{m.group(2)}"):
            r2_only.append((f"{m.group(1)}/{m.group(2)}", size))
    pair = lambda a, b: a[0].split("/")[0] == b[0].split("/")[0] and hero_of(a[0]) == hero_of(b[0]) and a[1] == b[1]
    pairs = []
    for a in local_only:
        hits = [b for b in r2_only if pair(a, b)]
        if len(hits) == 1 and [x for x in local_only if pair(x, hits[0])] == [a]:
            pairs.append((a[0], hits[0][0]))
    return pairs


def run_match_renames(job):
    """Renames local zips, images and manifest entries to the names they were given on R2."""
    for i, (old, new) in enumerate(job.options["pairs"]):
        job.current = new
        job.percent = 100.0 * i / max(len(job.options["pairs"]), 1)
        platform = new.split("/", 1)[0]
        old_stem, new_stem = old.split("/", 1)[1][:-4], new.split("/", 1)[1][:-4]
        try:
            if not os.path.exists(old) or os.path.exists(new):
                raise RuntimeError("already changed, skipped")
            if r2.get(f"{platform}/zip/{new.split('/', 1)[1]}") != os.path.getsize(old):
                raise RuntimeError("R2 file changed since the listing, skipped")
            job.write(f"{old} was renamed on R2 to {new}")
            os.rename(old, new)
            job.write(f"   renamed the zip")
            m = load_manifest()
            entry = next((e for e in m if e["file"] == old), None)
            old_img = local_image(platform, old_stem, entry)
            new_img = local_image(platform, new_stem, None)
            if old_img and new_img:
                move_to_trash(old_img)
                job.write(f"   moved {old_img} to the Trash ({new_img} is already here)")
            elif old_img:
                new_img = f"images/{platform}/{new_stem}{os.path.splitext(old_img)[1]}"
                os.rename(old_img, new_img)
                job.write(f"   renamed {old_img} to {new_img}")
            if entry is not None:
                hero, skin = split_stem(new_stem)
                entry.update(file=new, hero=hero, skin=skin)
                if new_img:
                    entry["image"] = new_img
                else:
                    entry.pop("image", None)
                save_manifest(m)
                job.write("   updated manifest.json")
            job.ok += 1
        except Exception as exc:
            job.failed += 1
            job.write(f"   {old}: {exc}")


def queue_rename_sync():
    """Queues a rename of local skins that were renamed on R2 (skipped if one is already pending)."""
    if any(j.kind == "match_renames" and j.status in ("queued", "running") for j in jobs):
        return
    pairs = find_r2_renames()
    if pairs:
        job = Job("match_renames", [new for _, new in pairs], {"pairs": pairs})
        jobs.append(job)
        work_queue.put(job)


def queue_image_sync():
    """Queues a download of the images that are on R2 but not on this Mac (skipped if one is already pending)."""
    if not r2.objects or any(j.kind == "pull_images" and j.status in ("queued", "running") for j in jobs):
        return
    files = [s["id"] for s in inventory()["items"] if s["r2_image"] and not s["image"]]
    if files:
        job = Job("pull_images", files, {})
        jobs.append(job)
        work_queue.put(job)


RUNNERS = {
    "pull_images": run_pull_images,
    "match_renames": run_match_renames,
    "import": run_import,
    "convert": run_convert, "upload": run_upload, "normalize": run_normalize, "register": run_register,
    "delete": run_delete,
    "db_enable": lambda job: run_db_enabled(job, True),
    "db_disable": lambda job: run_db_enabled(job, False),
    "remove": run_remove,
    "rename": run_rename,
}


def worker():
    while True:
        job = work_queue.get()
        job.status = "running"
        job.write(f"Started {job.kind} for {len(job.files)} skin(s)")
        try:
            with job_lock:
                RUNNERS[job.kind](job)
            job.status = "done" if not job.failed else ("failed" if not job.ok else "partial")
        except Exception as exc:
            job.write(f"ERROR: {exc}")
            job.write(traceback.format_exc().strip().splitlines()[-1])
            job.status = "failed"
        job.current = ""
        job.percent = 100.0
        job.finished = time.time()
        job.write(f"Finished: {job.ok} ok, {job.failed} failed")


# ---------------------------------------------------------------- HTTP

class Handler(BaseHTTPRequestHandler):
    server_version = "SkinStudio/1.0"

    def log_message(self, *args):
        pass

    def send_json(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def send_file(self, path, content_type, cache=False):
        data = Path(path).read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "max-age=86400" if cache else "no-store")
        self.end_headers()
        self.wfile.write(data)

    def stage_upload(self):
        """Saves a raw request body (a zip or an image) to the staging folder and returns its token."""
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > MAX_UPLOAD:
            return self.send_json({"error": "file is empty or larger than 2 GB"}, 400)
        token = uuid.uuid4().hex
        with open(STAGING / token, "wb") as f:
            remaining = length
            while remaining:
                chunk = self.rfile.read(min(remaining, 1 << 20))
                if not chunk:
                    break
                f.write(chunk)
                remaining -= len(chunk)
        if remaining:
            (STAGING / token).unlink(missing_ok=True)
            return self.send_json({"error": "upload was interrupted"}, 400)
        self.send_json({"token": token})


    def start_import(self, body):
        platform = body.get("platform")
        hero, skin = str(body.get("hero", "")).strip(), str(body.get("skin", "")).strip()
        zip_token, image_token = body.get("zip_token"), body.get("image_token")
        try:
            if platform not in PLATFORMS:
                raise ValueError("platform must be android or ios")
            check_name("Hero", hero)
            check_name("Skin", skin)
            for token in filter(None, (zip_token, image_token)):
                if not re.fullmatch(r"[0-9a-f]{32}", str(token)) or not (STAGING / token).is_file():
                    raise ValueError("the uploaded file has expired, add it again")
            if not zip_token:
                raise ValueError("a zip file is required")
        except ValueError as exc:
            return self.send_json({"error": str(exc)}, 400)
        hero_slug, skin_slug = slug(hero), slug(skin)
        f = f"{platform}/{hero_slug}_{skin_slug}.zip"
        exists = os.path.exists(f) or any(e["file"] == f for e in load_manifest())
        if exists and not body.get("overwrite"):
            return self.send_json({"error": f"{f} already exists", "exists": True, "file": f}, 409)
        job = Job("import", [f], {
            "platform": platform, "hero": hero_slug, "skin": skin_slug, "hero_slug": hero_slug, "skin_slug": skin_slug,
            "zip_token": zip_token, "image_token": image_token, "source": os.path.basename(str(body.get("source") or "")),
            "overwrite": bool(body.get("overwrite")), "upload": bool(body.get("upload")),
        })
        jobs.append(job)
        work_queue.put(job)
        self.send_json(job.to_json())

    def save_manifest_text(self, body):
        """Saves manifest.json edited in the page, after a backup of the version it replaces."""
        text = body.get("text")
        if not isinstance(text, str):
            return self.send_json({"error": "no manifest text"}, 400)
        m, error = check_manifest_text(text)
        if error:
            return self.send_json({"error": error}, 400)
        busy = [j for j in jobs if j.status in ("queued", "running")]
        if busy or not job_lock.acquire(blocking=False):
            name = KIND_NAMES.get(busy[0].kind, busy[0].kind) if busy else "A job"
            return self.send_json({"error": f"{name} is running. Save again when it finishes."}, 409)
        try:
            if body.get("mtime") != os.path.getmtime(MANIFEST) and not body.get("force"):
                return self.send_json({"error": "manifest.json changed since you opened it", "stale": True}, 409)
            os.makedirs(MANIFEST_BACKUPS, exist_ok=True)
            backup = f"{MANIFEST_BACKUPS}/manifest-{datetime.now():%Y%m%d-%H%M%S}.json"
            shutil.copyfile(MANIFEST, backup)
            save_manifest(m)
            load_manifest()
        finally:
            job_lock.release()
        self.send_json({"ok": True, "entries": len(m), "backup": backup, "mtime": os.path.getmtime(MANIFEST)})

    def do_GET(self):
        url = urlparse(self.path)
        if url.path == "/":
            return self.send_file(UI_FILE, "text/html; charset=utf-8")
        if url.path == "/api/skins":
            if "refresh" in parse_qs(url.query):
                r2.refresh()
                backend.refresh()
                queue_rename_sync()
                queue_image_sync()
            else:
                r2.ensure()
                backend.ensure()
            return self.send_json(inventory())
        if url.path == "/api/jobs":
            return self.send_json([j.to_json() for j in reversed(jobs[-30:])])
        if url.path == "/api/manifest":
            return self.send_json({"text": Path(MANIFEST).read_text(), "mtime": os.path.getmtime(MANIFEST)})
        if url.path.startswith("/media/"):
            images = (ROOT / "images").resolve()
            path = (images / unquote(url.path[len("/media/"):])).resolve()
            if images in path.parents and path.is_file():
                return self.send_file(path, mimetypes.guess_type(path.name)[0] or "application/octet-stream", True)
        self.send_json({"error": "not found"}, 404)

    def do_POST(self):
        # Refuse requests from other websites open in the browser.
        origin = self.headers.get("Origin")
        if origin and urlparse(origin).netloc != self.headers.get("Host"):
            return self.send_json({"error": "forbidden"}, 403)
        url = urlparse(self.path)
        if url.path == "/api/stage":
            return self.stage_upload()
        try:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        except ValueError:
            return self.send_json({"error": "bad json"}, 400)
        if url.path == "/api/import":
            return self.start_import(body)
        if url.path == "/api/manifest":
            return self.save_manifest_text(body)
        if url.path == "/api/extractor":
            try:
                return self.send_json({"url": start_extractor()})
            except Exception as exc:
                return self.send_json({"error": str(exc)}, 500)
        files = body.get("files") or []
        if not isinstance(files, list) or not all(isinstance(f, str) and ZIP_PATH.match(f) for f in files):
            return self.send_json({"error": "files must be android/X.zip or ios/X.zip paths"}, 400)

        if url.path == "/api/jobs":
            kind = body.get("kind")
            if kind not in RUNNERS or not files:
                return self.send_json({"error": "unknown job or no files"}, 400)
            if kind == "convert" and any(not f.startswith("android/") for f in files):
                return self.send_json({"error": "only Android zips can be converted"}, 400)
            if kind in DB_KINDS and not backend.configured:
                return self.send_json({"error": "backend sync is not set up: add SKIN_SYNC_TOKEN to .env and restart"}, 400)
            if kind == "rename":
                o = body.get("options") or {}
                hero, skin = str(o.get("hero", "")).strip(), str(o.get("skin", "")).strip()
                try:
                    check_name("Hero", hero)
                    check_name("Skin", skin)
                except ValueError as exc:
                    return self.send_json({"error": str(exc)}, 400)
                if len({f.split("/", 1)[0] for f in files}) != len(files):
                    return self.send_json({"error": "rename one skin at a time (plus its other-platform version)"}, 400)
                body["options"] = {"hero": hero, "skin": skin}
            job = Job(kind, files, body.get("options") or {})
            jobs.append(job)
            work_queue.put(job)
            return self.send_json(job.to_json())
        if url.path == "/api/reveal" and files and os.path.exists(files[0]):
            subprocess.run(["open", "-R", files[0]])
            return self.send_json({"ok": True})
        self.send_json({"error": "not found"}, 404)


def main():
    parser = argparse.ArgumentParser(description="Skin Studio")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()

    server = None
    for port in range(args.port, args.port + 20):
        try:
            server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
            break
        except OSError:
            continue
    if server is None:
        sys.exit(f"No free port between {args.port} and {args.port + 19}")

    threading.Thread(target=worker, daemon=True).start()
    threading.Thread(target=lambda: (r2.ensure(), backend.ensure(), queue_rename_sync(), queue_image_sync()), daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}/"
    print(f"Skin Studio running at {url}  (Ctrl+C to stop)", flush=True)
    if not args.no_browser:
        threading.Timer(0.6, webbrowser.open, [url]).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        shutil.rmtree(STAGING, ignore_errors=True)


if __name__ == "__main__":
    main()
