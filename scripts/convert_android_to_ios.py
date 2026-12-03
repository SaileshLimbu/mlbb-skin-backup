#!/usr/bin/env python3
"""
Converts Android skin zips to iOS with SkinConvertor/mlbb_ios_converter.py, then normalizes the result to the
iOS layout used in ios/:

    <Zip_Name>/Art/...
    <Zip_Name>/Audio/...
    <Zip_Name>/UI/...

Steps for each zip:
  0. Strips the stray leading zero byte some Android mods put before "UnityFS" (the converter can't open those
     bundles and would copy them over unconverted).
  1. Runs the converter (iOS build target, Metal shaders from SkinConvertor/ShaderVariants*.unity3d, RGBA32 textures).
  2. Repacks "dragon2017/assets/<Art|UI|Audio>/ios/..." as "<Zip_Name>/<Art|UI|Audio>/...".
     AstcInPack/UI files go into UI/ (skipped when UI/ already has an identical copy). Anything else
     (Document/, mini_patch/, the converter's conversion_report.json) is left out.
  3. Writes ios/<Zip_Name>.zip, adds or replaces its manifest.json entry, and reuses the Android preview image
     as images/ios/<Zip_Name>.jpg.

Needs UnityPy 1.25 (pip install "UnityPy>=1.25,<1.26").

Usage:
    python3 scripts/convert_android_to_ios.py android/Kimmy_Star.zip [more.zip ...]
"""
import sys
import os
import json
import shutil
import tempfile
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "SkinConvertor"))
from mlbb_ios_converter import Converter, ConvertOptions, safe_extract_zip  # noqa: E402

SHADERS = Path(__file__).resolve().parent / "SkinConvertor"
ROOTS = {"Art", "UI", "Audio"}
MANIFEST = "manifest.json"


def repack(converted_zip, dst, stem):
    """Returns (file count, skipped entries)."""
    src = zipfile.ZipFile(converted_zip)
    out, skipped = {}, []
    names = [n for n in src.namelist() if not n.endswith("/")]
    for n in names:
        p = n.split("/")
        if p[:2] == ["dragon2017", "assets"] and len(p) > 4 and p[2] in ROOTS and p[3] == "ios":
            out.setdefault(f"{stem}/{p[2]}/" + "/".join(p[4:]), n)
        else:
            skipped.append(n)
    # AstcInPack/UI holds UI atlases; keep them unless UI/ already has the same file.
    for n in list(skipped):
        p = n.split("/")
        if p[:4] == ["dragon2017", "assets", "AstcInPack", "UI"] and len(p) > 5 and p[4] == "ios":
            key = f"{stem}/UI/" + "/".join(p[5:])
            if key not in out or src.read(out[key]) != src.read(n):
                out.setdefault(key, n)
            skipped.remove(n)
    tmp = dst + ".tmp"
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as w:
        for new, old in sorted(out.items()):
            w.writestr(zipfile.ZipInfo(new, src.getinfo(old).date_time), src.read(old), zipfile.ZIP_DEFLATED)
    with zipfile.ZipFile(tmp) as check:
        bad = check.testzip()
        if bad:
            os.remove(tmp)
            raise RuntimeError(f"CRC failed at {bad}")
    os.replace(tmp, dst)
    return len(out), [s for s in skipped if s != "conversion_report.json"]


def update_manifest(android_zip, ios_zip, files):
    m = json.load(open(MANIFEST))
    src = next((e for e in m if e["file"] == android_zip), {})
    stem = os.path.basename(ios_zip)[:-4]
    hero, _, skin = stem.partition("_")
    entry = {
        "file": ios_zip,
        "platform": "ios",
        "hero": src.get("hero", hero),
        "skin": src.get("skin", skin),
        "files": files,
        "bytes": os.path.getsize(ios_zip),
        "source": src.get("source", ""),
    }
    android_image = src.get("image")
    if android_image and os.path.exists(android_image):
        image = f"images/ios/{stem}.jpg"
        os.makedirs(os.path.dirname(image), exist_ok=True)
        shutil.copyfile(android_image, image)
        entry["image"] = image
    m = [e for e in m if e["file"] != ios_zip] + [entry]
    json.dump(m, open(MANIFEST, "w"), indent=2)
    return entry


def strip_null_prefix(root):
    """Count of bundles fixed. Some mods prefix bundles with one zero byte ("\\0UnityFS")."""
    fixed = 0
    for path in root.rglob("*.unity3d"):
        with open(path, "rb") as f:
            head = f.read(8)
        if head == b"\0UnityFS":
            path.write_bytes(path.read_bytes()[1:])
            fixed += 1
    return fixed


def convert(android_zip, log=print, progress=None):
    """Converts one Android zip; returns its manifest entry. progress(percent, message) is optional."""
    stem = os.path.basename(android_zip)[:-4]
    ios_zip = f"ios/{stem}.zip"
    with tempfile.TemporaryDirectory(prefix="ios_convert_") as tmp:
        source = Path(tmp) / stem
        source.mkdir()
        safe_extract_zip(Path(android_zip), source)
        prefixed = strip_null_prefix(source)
        out = Path(tmp) / "out"
        converter = Converter(source, SHADERS, out, ConvertOptions(), logger=lambda msg: None, progress=progress)
        _, converted_zip, _ = converter.convert()
        files, skipped = repack(str(converted_zip), ios_zip, stem)
    entry = update_manifest(android_zip, ios_zip, files)
    s = converter.stats
    log(f"Converted: {android_zip} -> {ios_zip} ({files} files, {s.bundles} bundles, {s.materials} materials: "
        f"{s.exact_shaders} exact, {s.fallback_shaders} fallback; {s.textures} textures re-encoded, {s.kept_textures} kept; "
        f"{s.external_material_remaps} shared material(s) remapped; {s.shader_reference_remaps} shader references moved to iOS; {s.shared_reference_remaps} shared references moved to iOS)"
        + ("" if "image" in entry else " [no image]"))
    if prefixed:
        log(f"   fixed {prefixed} bundle(s) with a stray zero byte before UnityFS")
    for w in s.warnings:
        log(f"   warning: {w}")
    for n in skipped:
        log(f"   left out: {n}")
    return entry


def main():
    args = sys.argv[1:]
    if not args:
        print(__doc__)
        sys.exit(2)
    failed = []
    for a in args:
        try:
            convert(a)
        except Exception as exc:
            failed.append(a)
            print(f"FAILED: {a}: {exc}")
    if failed:
        sys.exit(1)


if __name__ == "__main__":
    main()
