#!/usr/bin/env python3
"""
Normalizes Android skin zips to the game's own layout, the one most android/ zips already use:

    dragon2017/assets/Art/android/...
    dragon2017/assets/UI/android/...
    dragon2017/assets/Audio/android/...

Fixes applied to each zip in android/:
  1. iOS-style root ("<Zip_Name>/Art/...", "Art/...") is moved under "dragon2017/assets/".
  2. Misspelled root folders are fixed: "Ui" / "Ul" -> "UI", "audio" -> "Audio", "art" -> "Art".
  3. The platform folder is fixed: missing ("Audio/x.bnk") -> "Audio/android/x.bnk",
     wrong case or typo ("Android", "Aandroid", "Audio/Audio") -> "android".
  4. Junk entries are removed: hidden files and folders, __MACOSX, loose files sitting directly in
     "dragon2017/" or "dragon2017/assets/" (modder watermarks like xiroro.unity3d, nested zips), and known
     modder notes saved under game-like names (WATERMARK_NAMES).
Other game folders (Document/, AstcInPack/, mini_patch/) are left as they are.

Usage:
    python3 scripts/normalize_android_zips.py              # fix every zip in android/
    python3 scripts/normalize_android_zips.py path/to.zip  # fix specific zip(s) only
    python3 scripts/normalize_android_zips.py --check       # only report which zips need fixing, change nothing
"""
import sys
import os
import glob
import tempfile
import zipfile

PREFIX = ["dragon2017", "assets"]
# Modder notes and watermarks saved under game-like names. The game never loads them.
WATERMARK_NAMES = {"Ui_kenzo_moba.unity3d"}
ROOTS = {"art": "Art", "ui": "UI", "ul": "UI", "audio": "Audio"}
PLATFORM = "android"
PLATFORM_TYPOS = {"android", "aandroid"}


def is_junk(name):
    parts = [p for p in name.split("/") if p]
    if any(p.startswith(".") or p == "__MACOSX" for p in parts) or parts[-1] in WATERMARK_NAMES:
        return True
    # A loose file directly in dragon2017/ or dragon2017/assets/ is never skin content.
    return parts[:1] == PREFIX[:1] and (len(parts) == 2 or (len(parts) == 3 and parts[1] == PREFIX[1]))


def target(name, prefix=PREFIX):
    """Normalized path for one zip entry, or None if the entry should be dropped."""
    if is_junk(name):
        return None
    parts = [p for p in name.split("/") if p]
    if parts[:2] == PREFIX:
        rest = parts[2:]
    else:
        # iOS-style root: Art/... or <Zip_Name>/Art/...
        idx = next((i for i, p in enumerate(parts[:2]) if p.lower() in ROOTS), None)
        if idx is None or len(parts) - idx < 2:
            return name
        rest = parts[idx:]
    if len(rest) < 2 or rest[0].lower() not in ROOTS:
        return "/".join(prefix + rest)
    root = ROOTS[rest[0].lower()]
    tail = rest[1:]
    if len(tail) > 1 and (tail[0].lower() in PLATFORM_TYPOS or tail[0] == rest[0]):
        tail = tail[1:]
    return "/".join(prefix + [root, PLATFORM] + tail)


def plan(zip_path):
    """[(old, new)] for every file entry; new is None for dropped entries."""
    with zipfile.ZipFile(zip_path) as z:
        return [(n, target(n)) for n in z.namelist() if not n.endswith("/")]


def reasons(zip_path):
    moves = plan(zip_path)
    out = []
    moved = sum(1 for old, new in moves if new and new != old)
    dropped = [old for old, new in moves if new is None]
    if moved:
        out.append(f"{moved} file(s) moved into {'/'.join(PREFIX)}/<Art|UI|Audio>/{PLATFORM}/")
    if dropped:
        out.append(f"junk removed: {', '.join(dropped)}")
    return out


def fix_zip(zip_path):
    moves = plan(zip_path)
    seen = {}
    for old, new in moves:
        if new is None:
            continue
        # When two entries land on the same path, keep the one that was already in the right place.
        if new not in seen or old == new:
            seen[new] = old
    fd, tmp_path = tempfile.mkstemp(suffix=".zip", dir=os.path.dirname(zip_path))
    os.close(fd)
    try:
        with zipfile.ZipFile(zip_path) as src, zipfile.ZipFile(tmp_path, "w", zipfile.ZIP_DEFLATED) as dst:
            for new, old in sorted(seen.items()):
                info = src.getinfo(old)
                with src.open(info) as f:
                    dst.writestr(zipfile.ZipInfo(new, info.date_time), f.read(), info.compress_type)
        os.replace(tmp_path, zip_path)
    except Exception:
        os.remove(tmp_path)
        raise
    return len(moves) - len(seen) - sum(1 for _, new in moves if new is None)


def main():
    args = sys.argv[1:]
    check_only = "--check" in args
    args = [a for a in args if a != "--check"]

    candidates = args or sorted(glob.glob("android/*.zip"))
    to_fix = [(p, reasons(p)) for p in candidates]
    to_fix = [(p, r) for p, r in to_fix if r]

    if not to_fix:
        print("No zips need fixing.")
        return

    print(f"{len(to_fix)} zip(s) need fixing:")
    for p, r in to_fix:
        print(f" - {p}: {'; '.join(r)}")

    if check_only:
        return

    print()
    for p, _ in to_fix:
        collisions = fix_zip(p)
        note = f" ({collisions} duplicate path(s) merged)" if collisions else ""
        print(f"Fixed: {p}{note}")


if __name__ == "__main__":
    main()
