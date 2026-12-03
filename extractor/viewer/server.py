#!/usr/bin/env python3
"""MLBB Skin Extractor: local skin browser.

  .venv/bin/python viewer/server.py   ->  http://127.0.0.1:8765

Lists every skin in all_skins.json with its portrait from images/<Hero>/. "Pull" copies the
skin's game files from the phone (adb) into skins/<Hero>/<id>_<model>_<name>/raw/ and, if the
portrait is missing, extracts it too. "Use as default" runs ../swap_skin.py so the hero's default
skin shows that skin on the phone; "Revert" restores the originals.
Local study only: nothing here is uploaded anywhere.
"""
import io
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlparse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # project root
IMAGES = os.path.join(ROOT, "images")
SKINS = os.path.join(ROOT, "skins")
CACHE = os.path.join(ROOT, ".cache")
DEVICE = os.environ.get("ADB_SERIAL", "R5CR127LJ0F")
ASSETS = ("/storage/emulated/0/Android/obb/com.powersoft/scopedStorage/com.mobile.legends/"
          "Android/data/com.mobile.legends/files/dragon2017/assets")
PORT = int(os.environ.get("PORT", "8765"))

HEROES = json.load(open(os.path.join(ROOT, "heroes.json")))
SKIN_ROWS = json.load(open(os.path.join(ROOT, "all_skins.json")))["skins"]
BY_ID = {r["m_ID"]: r for r in SKIN_ROWS}

_device_files = None
_device_lock = threading.Lock()
_jobs = {}  # skin id -> {"state": "running"|"done"|"error", "msg": str}
_jobs_lock = threading.Lock()
SWAP_SCRIPT = os.path.join(ROOT, "swap_skin.py")
SWAP_BACKUP = os.path.join(ROOT, "swap_backup")
SWAP_WORK = os.path.join(ROOT, "swap_work")
# The Extractor lives in "mlbb skins/extractor/": built zips go straight to Skin Studio's android/ folder
# as <HeroSlug>_<SkinSlug>.zip, and the portrait becomes the preview in images/android/ if none is there yet.
STUDIO = os.path.dirname(ROOT)
ZIPS = os.path.join(STUDIO, "android")
PREVIEWS = os.path.join(STUDIO, "images", "android")
_swap_jobs = {}  # base skin id (the skin whose files are replaced) -> {"state", "msg", "log", "target"}
_swap_busy = threading.Lock()  # one swap/revert at a time (adb + game files)


def slug(s):
    return re.sub(r"[^a-z0-9]+", "_", s.lower()).strip("_")


def hero_folder(row):
    h = row.get("m_HeroId")
    name = HEROES.get(str(h)) if h is not None else None
    return re.sub(r"[^A-Za-z0-9]+", "_", name or f"hero_{h}").strip("_")


def image_path(row):
    return os.path.join(IMAGES, hero_folder(row), f"{row['m_ID']}_{slug(row.get('m_mName', ''))}.png")


def model_token(row):
    """(model token, "skinNN") from m_Prefabs; skinNN is None for a default skin
    ("hero_alucard_skin", whose files carry no skin number)."""
    pref = row.get("m_Prefabs", "")
    m = re.match(r"hero_(.+?)_(skin\d+)_add$", pref, re.I)
    if m:
        return m.group(1).lower(), m.group(2).lower()
    m = re.match(r"hero_(.+?)_skin$", pref, re.I)
    return (m.group(1).lower(), None) if m else (None, None)


def skin_dir(row):
    tok, _ = model_token(row)
    name = f"{row['m_ID']}_{tok or 'skin'}_{row.get('m_mName', '')}"
    return os.path.join(SKINS, hero_folder(row), slug(name))


def adb(*args, binary=False, timeout=600):
    p = subprocess.run(["adb", "-s", DEVICE, *args], capture_output=True, timeout=timeout)
    if p.returncode != 0:
        raise RuntimeError((p.stderr or p.stdout).decode(errors="ignore").strip() or "adb failed")
    return p.stdout if binary else p.stdout.decode(errors="ignore")


def device_files(refresh=False):
    global _device_files
    with _device_lock:
        if _device_files is None or refresh:
            out = adb("shell", f"find {ASSETS} -type f", timeout=300)
            _device_files = [l.strip() for l in out.splitlines() if l.strip()]
        return _device_files


_skill_index = None
_skill_lock = threading.Lock()


def skill_icon_index():
    """{device path: [sprite names]} for every skill-icon atlas on the phone (UI + AstcInPack).
    Built once from cached copies under .cache/skillicon/."""
    global _skill_index
    with _skill_lock:
        if _skill_index is not None:
            return _skill_index
        import UnityPy
        idx = {}
        for p in device_files():
            b = os.path.basename(p).lower()
            if "/UI/android/" not in p or not ("skillicon" in b or "skinskill" in b):
                continue
            rel = p[len(ASSETS) + 1:]
            local = os.path.join(CACHE, "skillicon", rel)
            if not os.path.exists(local):
                os.makedirs(os.path.dirname(local), exist_ok=True)
                adb("pull", p, local)
            names = []
            try:
                for o in UnityPy.load(local).objects:
                    if o.type.name == "MonoBehaviour":
                        try:
                            t = o.read_typetree()
                        except Exception:
                            continue
                        names += [sp["name"] for sp in t.get("mSprites") or [] if isinstance(sp, dict)]
            except Exception:
                traceback.print_exc()
            idx[p] = names
        _skill_index = idx
        return idx


def files_for_skin(row):
    """Model token + skinNN in the name, the config's effect list, the skin id's sound banks,
    the head-icon atlas, the portrait (m_SmallMap), the hero's skill-icon atlases, and the
    AstcInPack copy of every UI file picked."""
    tok, sk = model_token(row)
    if not tok:
        return []
    sid = row["m_ID"]
    toks = {tok} | ({"gusion"} if tok == "gusin" else set())
    tokre = re.compile(r"(^|_|war2|next|zzp\d_)(" + "|".join(map(re.escape, toks)) + r")(_|\d|$)")
    if sk:
        skre = re.compile(re.escape(sk) + r"(?!\d)")
    else:
        # Default skin: the hero's base files, i.e. ones with no skin number in the name
        # (hero_alucard_skin_high_add, next_war2alucard_skill01_add).
        numbered = re.compile(r"skin\d")
        skre = type("NoSkinNumber", (), {"search": staticmethod(lambda b: not numbered.search(b))})()
    effs = {e.split("/")[0].lower() for e in row.get("m_Effect", []) if isinstance(e, str)}
    head = (row.get("m_Head") or "").split("/")[0].lower()
    portrait = (row.get("m_SmallMap") or "").lower()
    audio = re.compile(r"(sfx|vo|show|show_vo|battleani)_" + str(sid) + r"[._]")
    sel = []
    files = device_files()
    for p in files:
        b = os.path.basename(p).lower()
        stem = b.rsplit(".", 1)[0]
        if (tokre.search(b) and skre.search(b)) or stem in effs or audio.match(b) \
                or (head and stem == head) or (portrait and stem == portrait):
            sel.append(p)
    # Skill icons are per hero: S<heroId><skill><variant>, e.g. S5610..S5640 for Gusion (56).
    hid = row.get("m_HeroId")
    if hid is not None:
        sre = re.compile(rf"^[SB]{hid}[1-6]\d(_|$)")
        sel += [p for p, names in skill_icon_index().items() if any(sre.match(n) for n in names)]
    have = set(files)
    for p in list(sel):
        if "/UI/android/" in p and "/AstcInPack/" not in p:
            twin = p.replace(ASSETS + "/UI/android/", ASSETS + "/AstcInPack/UI/android/")
            if twin in have:
                sel.append(twin)
    return sorted(set(sel))


def pull_files(paths, dest):
    """Streams `paths` from the device with one tar and writes them under dest, keeping the
    path below assets/."""
    os.makedirs(dest, exist_ok=True)
    listing = "\n".join(paths) + "\n"
    tmp_list = "/data/local/tmp/skinviewer.list"
    local_list = os.path.join(CACHE, "pull.list")
    os.makedirs(CACHE, exist_ok=True)
    with open(local_list, "w") as f:
        f.write(listing)
    adb("push", local_list, tmp_list)
    data = adb("exec-out", f"tar -cf - -T {tmp_list} 2>/dev/null", binary=True, timeout=1800)
    import tarfile
    prefix = ASSETS.lstrip("/") + "/"
    n = 0
    with tarfile.open(fileobj=io.BytesIO(data)) as tf:
        for m in tf.getmembers():
            if not m.isfile():
                continue
            rel = m.name[len(prefix):] if m.name.startswith(prefix) else os.path.basename(m.name)
            out = os.path.join(dest, rel)
            if not os.path.realpath(out).startswith(os.path.realpath(dest)):
                continue
            os.makedirs(os.path.dirname(out), exist_ok=True)
            with open(out, "wb") as f:
                f.write(tf.extractfile(m).read())
            n += 1
    return n


# --- portrait export (UnityPy) --------------------------------------------------------------

def _cached_ui_bundle(name):
    path = os.path.join(CACHE, "ui", name + ".unity3d")
    if not os.path.exists(path):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        src = f"{ASSETS}/UI/android/{name}.unity3d"
        if src not in set(device_files()):
            return None
        adb("pull", src, path)
    return path


def _atlas_sprite(spec):
    import UnityPy
    from PIL import Image
    atlas_name, sprite = spec.split("/", 1)
    path = _cached_ui_bundle(atlas_name)
    if not path:
        return None
    env = UnityPy.load(path)
    tex, sprites = {}, {}
    for o in env.objects:
        if o.type.name == "Texture2D":
            d = o.read()
            tex[d.m_Name] = d
        elif o.type.name == "MonoBehaviour":
            try:
                t = o.read_typetree()
            except Exception:
                continue
            for sp in t.get("mSprites", []) or []:
                if isinstance(sp, dict) and "name" in sp:
                    sprites[sp["name"]] = sp
    sp = sprites.get(sprite)
    main = next((v for k, v in tex.items() if not k.lower().endswith(("_mask", "_a", "_alpha"))), None)
    if not sp or not main:
        return None
    img = main.image.convert("RGBA")
    mask = next((v for k, v in tex.items() if k.lower().endswith(("_mask", "_a", "_alpha"))), None)
    if mask:
        img.putalpha(mask.image.convert("L").resize(img.size))
    return img.crop((sp["x"], sp["y"], sp["x"] + sp["width"], sp["y"] + sp["height"]))


def export_portrait(row):
    import UnityPy
    from PIL import Image
    sm = row.get("m_SmallMap")
    if not sm:
        return "no portrait in the skin table"
    path = _cached_ui_bundle(sm)
    if not path:
        return "portrait not downloaded on the phone"
    env = UnityPy.load(path)
    tex, aspect = {}, None
    for o in env.objects:
        if o.type.name == "Texture2D":
            d = o.read()
            tex[d.m_Name] = d
        elif o.type.name == "MonoBehaviour" and aspect is None:
            try:
                t = o.read_typetree()
            except Exception:
                continue
            if t.get("mWidth") and t.get("mHeight") and "mMat" in t:
                aspect = t["mWidth"] / t["mHeight"]
    key = sm[:-4] if sm.endswith("_add") else sm
    t = tex.get(key) or tex.get(sm)
    if not t:
        return "portrait texture not found"
    img = t.image.convert("RGBA")
    if aspect:
        img = img.resize((max(1, round(img.height * aspect)), img.height), Image.LANCZOS)
    si = row.get("m_SortImage")
    badge = _atlas_sprite(si) if si and "/" in si else None
    if badge:
        k = img.height / 260.0
        b = badge.resize((max(1, round(badge.width * k)), max(1, round(badge.height * k))), Image.LANCZOS)
        img.paste(b, (img.width - b.width - round(2 * k), round(2 * k)), b)
    out = image_path(row)
    os.makedirs(os.path.dirname(out), exist_ok=True)
    img.save(out)
    return None


# --- jobs ---------------------------------------------------------------------------------

def run_pull(sid):
    row = BY_ID[sid]
    msgs = []
    try:
        paths = files_for_skin(row)
        if paths:
            n = pull_files(paths, os.path.join(skin_dir(row), "raw"))
            msgs.append(f"{n} files")
        else:
            msgs.append("no skin files on the phone (not downloaded?)")
        if not os.path.exists(image_path(row)):
            err = export_portrait(row)
            msgs.append(err or "portrait extracted")
        state = "done" if paths or os.path.exists(image_path(row)) else "error"
    except Exception as e:
        traceback.print_exc()
        state, msgs = "error", [str(e)]
    with _jobs_lock:
        _jobs[sid] = {"state": state, "msg": "; ".join(msgs)}


def icon_sets_for(sid):
    """Skin skill-icon sets of the skin's hero with small PNG previews (base64)."""
    import base64
    sys.path.insert(0, ROOT)
    import swap_ui
    row = BY_ID[sid]
    hid = row.get("m_HeroId")
    idx = skill_icon_index()
    by_atlas = {os.path.basename(p)[:-8]: p for p in idx if "/AstcInPack/" not in p}
    sets = swap_ui.icon_sets(hid, {a: idx[p] for a, p in by_atlas.items()})
    _, sk = model_token(row)
    out = []
    for name, members in sorted(sets.items()):
        icons = []
        for atlas in {a for a, _ in members.values()}:
            local = os.path.join(CACHE, "skillicon", by_atlas[atlas][len(ASSETS) + 1:])
            want = [n for a, n in members.values() if a == atlas]
            try:
                imgs = swap_ui.extract_sprites(local, want)
            except Exception:
                imgs = {}
            for n, im in imgs.items():
                buf = io.BytesIO()
                im.convert("RGBA").resize((48, 48)).save(buf, "PNG")
                icons.append({"name": n, "png": base64.b64encode(buf.getvalue()).decode()})
        icons.sort(key=lambda x: x["name"])
        out.append({"set": name, "count": len(members), "matches_model": name == (sk or ""), "icons": icons})
    return {"model_set": sk, "sets": out}


def work_name(row):
    """Same as swap_skin.work_name: swap_work folder <Hero>_<Skin name>."""
    clean = lambda x: re.sub(r"[^A-Za-z0-9]+", "_", x or "").strip("_")  # noqa: E731
    hero = HEROES.get(str(row.get("m_HeroId")))
    return f"{clean(hero) or 'Hero' + str(row['m_HeroId'])}_{clean(row.get('m_mName')) or row['m_ID']}"


def builds_for(row):
    """swap_work folders built for this target skin that have a non-empty out/."""
    if not os.path.isdir(SWAP_WORK):
        return []
    w = work_name(row)
    res = []
    for d in sorted(os.listdir(SWAP_WORK)):
        if d == w or d.startswith(w + "_on_"):
            out = os.path.join(SWAP_WORK, d, "out")
            if os.path.isdir(out) and any(f for _, _, fs in os.walk(out) for f in fs):
                res.append(d)
    return res


def studio_stem(row):
    """<HeroSlug>_<SkinSlug> as Skin Studio names it (docs/skin-upload-manifest.md): the display name with
    spaces, ' and . removed, case kept. Other characters the manifest does not allow are dropped too."""
    clean = lambda x: re.sub(r"[^A-Za-z0-9_-]", "", x or "")  # noqa: E731
    hero = clean(HEROES.get(str(row.get("m_HeroId")))) or f"Hero{row['m_HeroId']}"
    return f"{studio_hero(hero)}_{clean(row.get('m_mName')) or row['m_ID']}"


def studio_hero(hero):
    """Reuses the hero spelling Skin Studio already has in manifest.json ("Lapu-Lapu" -> "LapuLapu",
    "PopolandKupa" -> "PopolKupa"), so a new zip lands next to the hero's other skins."""
    key = lambda x: re.sub(r"[^a-z0-9]", "", x.lower()).replace("and", "")  # noqa: E731
    try:
        with open(os.path.join(STUDIO, "manifest.json")) as f:
            known = {os.path.basename(e["file"]).split("_", 1)[0] for e in json.load(f)}
    except (OSError, ValueError, KeyError):
        return hero
    return next((k for k in sorted(known) if key(k) == key(hero)), hero)


def zip_build(name, row):
    """Zip swap_work/<name>/out/ as dragon2017/assets/... into android/<HeroSlug>_<SkinSlug>.zip of Skin Studio
    (a rebuild, or a build onto another base, overwrites the same zip). Also copies the skin's portrait to
    images/android/<stem>.png when the skin has no preview image yet."""
    import zipfile
    out = os.path.join(SWAP_WORK, name, "out")
    os.makedirs(ZIPS, exist_ok=True)
    stem = studio_stem(row)
    dest = os.path.join(ZIPS, stem + ".zip")
    tmp = dest + ".part"
    n = 0
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
        for dirpath, _, files in os.walk(out):
            for f in sorted(files):
                if f.startswith("."):
                    continue
                full = os.path.join(dirpath, f)
                z.write(full, "dragon2017/assets/" + os.path.relpath(full, out).replace(os.sep, "/"))
                n += 1
    os.replace(tmp, dest)
    portrait = image_path(row)
    if os.path.isfile(portrait) and not any(os.path.exists(os.path.join(PREVIEWS, stem + e)) for e in (".jpg", ".jpeg", ".png")):
        os.makedirs(PREVIEWS, exist_ok=True)
        shutil.copyfile(portrait, os.path.join(PREVIEWS, stem + ".png"))
    return {"zip": os.path.relpath(dest, STUDIO), "files": n, "bytes": os.path.getsize(dest)}


def run_build(sid, args, name):
    """swap_skin.py apply --build-only, then zip swap_work/<name>/out/. Progress in _jobs[sid]."""
    log = []
    try:
        p = subprocess.Popen([sys.executable, "-u", "-I", SWAP_SCRIPT, *args], cwd=ROOT,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                             env={**os.environ, "SERIAL": DEVICE})
        for line in p.stdout:
            line = line.rstrip()
            if not line or "Warning" in line or "warn(" in line:
                continue
            log.append(line)
            with _jobs_lock:
                _jobs[sid].update(msg=line.strip(), log="\n".join(log))
        rc = p.wait()
        if rc != 0:
            state, msg = "error", (log[-1].strip() if log else f"exit {rc}")
        else:
            with _jobs_lock:
                _jobs[sid].update(msg="zipping…")
            z = zip_build(name, BY_ID[sid])
            state, msg = "done", f"saved {z['zip']} ({z['files']} files, {z['bytes'] / 1048576:.1f} MB)"
    except Exception as e:
        traceback.print_exc()
        state, msg = "error", str(e)
    finally:
        _swap_busy.release()
    with _jobs_lock:
        _jobs[sid].update(state=state, msg=msg, log="\n".join(log))


def default_of(hero_id):
    defs = [r["m_ID"] for r in SKIN_ROWS if r.get("m_HeroId") == hero_id
            and not re.search(r"_skin\d+", r.get("m_Prefabs", ""), re.I)]
    return min(defs) if defs else None


DEFAULTS = {r.get("m_HeroId"): default_of(r.get("m_HeroId")) for r in SKIN_ROWS}


def swap_state(default_id):
    p = os.path.join(SWAP_BACKUP, str(default_id), "state.json")
    try:
        return json.load(open(p))
    except (OSError, ValueError):
        return None


def run_swap(default_id, args, target):
    log = []
    try:
        p = subprocess.Popen([sys.executable, "-u", "-I", SWAP_SCRIPT, *args], cwd=ROOT,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                             env={**os.environ, "SERIAL": DEVICE})
        for line in p.stdout:
            line = line.rstrip()
            if not line or "Warning" in line or "warn(" in line:
                continue
            log.append(line)
            with _jobs_lock:
                _swap_jobs[default_id].update(msg=line.strip(), log="\n".join(log))
        rc = p.wait()
        bad = [int(m.group(1)) for l in log for m in [re.search(r"md5 mismatches: (\d+)", l)] if m]
        ok = rc == 0 and not any(bad)
        last = next((l.strip() for l in reversed(log) if l.strip() and not l.startswith("Close MLBB")), "")
        state = "done" if ok else "error"
        msg = ("done, restart MLBB fully" if ok else last) or f"exit {rc}"
    except Exception as e:
        traceback.print_exc()
        state, msg = "error", str(e)
    finally:
        _swap_busy.release()
    with _jobs_lock:
        _swap_jobs[default_id].update(state=state, msg=msg, log="\n".join(log))


def start_swap(default_id, args, target):
    if not _swap_busy.acquire(blocking=False):
        return False
    with _jobs_lock:
        _swap_jobs[default_id] = {"state": "running", "msg": "starting…", "log": "", "target": target}
    threading.Thread(target=run_swap, args=(default_id, args, target), daemon=True).start()
    return True


def skin_list():
    out = []
    # Every active swap: base skin id -> target shown on it (base = hero default unless --onto was used).
    states = {}
    if os.path.isdir(SWAP_BACKUP):
        for d in os.listdir(SWAP_BACKUP):
            if d.isdigit():
                st = swap_state(int(d))
                if st:
                    states[int(d)] = st["target"]
    shown_on = {}
    for b, t in states.items():
        shown_on.setdefault(t, []).append(b)
    for r in SKIN_ROWS:
        img = image_path(r)
        raw = os.path.join(skin_dir(r), "raw")
        out.append({
            "id": r["m_ID"],
            "name": r.get("m_mName", ""),
            "hero": hero_folder(r),
            "quality": r.get("collectionQuality"),
            "badge": (r.get("m_SortImage") or "").split("/")[-1],
            "image": os.path.relpath(img, ROOT) if os.path.exists(img) else None,
            "pulled": os.path.isdir(raw) and any(os.scandir(raw)),
            "job": _jobs.get(r["m_ID"]),
            "default": DEFAULTS.get(r.get("m_HeroId")),
            "builds": builds_for(r),
        })
        sid = r["m_ID"]
        out[-1]["showing"] = states.get(sid)          # target this skin currently shows (it is a base)
        out[-1]["shown_on"] = sorted(shown_on.get(sid, []))  # bases currently showing this skin
        out[-1]["swap_job"] = _swap_jobs.get(sid)     # job replacing this skin's files
        tj = [j for j in _swap_jobs.values() if j.get("target") == sid]
        out[-1]["target_job"] = tj[-1] if tj else None
    return out


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="application/json"):
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = unquote(urlparse(self.path).path)
        if path == "/":
            with open(os.path.join(os.path.dirname(__file__), "index.html"), "rb") as f:
                return self._send(200, f.read(), "text/html; charset=utf-8")
        if path == "/api/skins":
            return self._send(200, skin_list())
        m = re.match(r"^/api/iconsets/(\d+)$", path)
        if m and int(m.group(1)) in BY_ID:
            try:
                return self._send(200, icon_sets_for(int(m.group(1))))
            except Exception as e:
                traceback.print_exc()
                return self._send(500, {"error": str(e)})
        if path.startswith("/images/"):
            full = os.path.realpath(os.path.join(ROOT, path.lstrip("/")))
            if full.startswith(os.path.realpath(IMAGES)) and os.path.isfile(full):
                with open(full, "rb") as f:
                    return self._send(200, f.read(), "image/png")
        return self._send(404, {"error": "not found"})

    def do_POST(self):
        path = urlparse(self.path).path
        m = re.match(r"^/api/pull/(\d+)$", path)
        if m:
            sid = int(m.group(1))
            if sid not in BY_ID:
                return self._send(404, {"error": "unknown skin"})
            with _jobs_lock:
                if _jobs.get(sid, {}).get("state") == "running":
                    return self._send(409, {"error": "already running"})
                _jobs[sid] = {"state": "running", "msg": "pulling…"}
            threading.Thread(target=run_pull, args=(sid,), daemon=True).start()
            return self._send(202, {"ok": True})
        m = re.match(r"^/api/(swap|revert)/(\d+)$", path)
        if m:
            kind, sid = m.group(1), int(m.group(2))
            if sid not in BY_ID:
                return self._send(404, {"error": "unknown skin"})
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0) or 0)
            opts = json.loads(body or b"{}")
            hid = BY_ID[sid].get("m_HeroId")
            d = DEFAULTS.get(hid)
            if d is None:
                return self._send(400, {"error": "hero has no default skin"})
            if kind == "swap":
                base = int(opts.get("onto") or d)
                if sid == d:
                    return self._send(400, {"error": "the default skin can't be the target"})
                if base == sid or base not in BY_ID or BY_ID[base].get("m_HeroId") != hid:
                    return self._send(400, {"error": "base must be another skin of the same hero"})
                args = ["apply", str(sid)] + (["--onto", str(base)] if base != d else []) + \
                       (["--force"] if opts.get("force") else []) + \
                       (["--icon-set", str(opts["icon_set"])] if opts.get("icon_set") else [])
            else:
                base = sid if swap_state(sid) else d   # revert the clicked skin, or its hero default
                args = ["revert", str(base)]
            if not start_swap(base, args, sid if kind == "swap" else None):
                return self._send(409, {"error": "another swap is running"})
            return self._send(202, {"ok": True})
        m = re.match(r"^/api/build/(\d+)$", path)
        if m:
            sid = int(m.group(1))
            if sid not in BY_ID:
                return self._send(404, {"error": "unknown skin"})
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0) or 0)
            opts = json.loads(body or b"{}")
            hid = BY_ID[sid].get("m_HeroId")
            d = DEFAULTS.get(hid)
            if d is None or sid == d:
                return self._send(400, {"error": "needs a non-default skin of a hero with a default skin"})
            base = int(opts.get("onto") or d)
            if base == sid or base not in BY_ID or BY_ID[base].get("m_HeroId") != hid:
                return self._send(400, {"error": "base must be another skin of the same hero"})
            args = ["apply", str(sid), "--build-only"] + (["--onto", str(base)] if base != d else []) + \
                   (["--force"] if opts.get("force") else []) + \
                   (["--cityaction"] if opts.get("cityaction") else []) + \
                   (["--icon-set", str(opts["icon_set"])] if opts.get("icon_set") else [])
            name = work_name(BY_ID[sid]) + ("" if base == d else "_on_" + work_name(BY_ID[base]).split("_", 1)[1])
            if not _swap_busy.acquire(blocking=False):
                return self._send(409, {"error": "a swap or build is running"})
            with _jobs_lock:
                _jobs[sid] = {"state": "running", "msg": "building…", "log": ""}
            threading.Thread(target=run_build, args=(sid, args, name), daemon=True).start()
            return self._send(202, {"ok": True})
        m = re.match(r"^/api/zip/(\d+)$", path)
        if m:
            sid = int(m.group(1))
            if sid not in BY_ID:
                return self._send(404, {"error": "unknown skin"})
            builds = builds_for(BY_ID[sid])
            if not builds:
                return self._send(400, {"error": "no swap_work/<Hero>_<Skin>/out/ for this skin; Apply it first"})
            try:
                # One zip per skin: take the most recently built out/ when there are several bases.
                newest = max(builds, key=lambda b: os.path.getmtime(os.path.join(SWAP_WORK, b, "out")))
                return self._send(200, {"zips": [zip_build(newest, BY_ID[sid])], "dir": ZIPS})
            except Exception as e:
                traceback.print_exc()
                return self._send(500, {"error": str(e)})
        if path == "/api/refresh":
            try:
                n = len(device_files(refresh=True))
                return self._send(200, {"files": n})
            except Exception as e:
                return self._send(500, {"error": str(e)})
        return self._send(404, {"error": "not found"})


if __name__ == "__main__":
    # PORT is taken (e.g. by Skin Studio)? Use the next free one instead of failing.
    server = None
    for port in range(PORT, PORT + 20):
        try:
            server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
            break
        except OSError:
            continue
    if server is None:
        sys.exit(f"No free port between {PORT} and {PORT + 19}")
    url = f"http://127.0.0.1:{server.server_port}"
    print(f"MLBB Skin Extractor on {url}  (device {DEVICE})", flush=True)
    # Lets Skin Studio's "Open Extractor" button find this viewer instead of starting a second one.
    os.makedirs(CACHE, exist_ok=True)
    with open(os.path.join(CACHE, "viewer.json"), "w") as f:
        json.dump({"pid": os.getpid(), "url": url}, f)
    if os.environ.get("OPEN_BROWSER"):
        threading.Timer(0.8, subprocess.run, [["open", url]]).start()
    server.serve_forever()
