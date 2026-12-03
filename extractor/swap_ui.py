"""UI part of a skin swap: portrait (m_SmallMap), head icon (m_Head) and custom skill icons.

The portrait is one bundle per skin, swapped like any other bundle. Head icons and skill icons
live in atlases shared by many heroes:
  - head icon: Atlas_Hero_Head holds one Texture2D per hero ("tex" paint)
  - skill icons: packed NGUI atlases (main + mask texture, sprite rects); a few skins ship their
    own icons named <default sprite>_SkinNN (S910_Skin07), painted over S910 ("sprite" paint)
Shared atlases are always rebuilt from their ORIGINAL plus every registered paint, so several
swapped heroes coexist. Registry: swap_backup/_shared/heads.json = {default_id: [paint, ...]}.
"""
import json
import os
import re

import UnityPy
from PIL import Image

UI_DIRS = ("UI/android", "AstcInPack/UI/android")
SHARED = "_shared"
NO_ALPHA_FORMATS = {3, 7, 10, 28, 34, 45, 64}  # RGB24, RGB565, DXT1, DXT1Crunched, ETC_RGB4, ETC2_RGB, ETC_RGB4Crunched


def _is_mask(name):
    return name.lower().endswith(("_mask", "_a", "_alpha"))


def ui_rels(name, files):
    """Device paths of bundle `name` in the UI folders, normal and ASTC copies."""
    return [f"{d}/{name}.unity3d" for d in UI_DIRS if f"{d}/{name}.unity3d" in files]


def portrait_pairs(default, target, files):
    """[(src_rel, dst_rel)] for m_SmallMap, matching folder by folder."""
    d, t = default.get("m_SmallMap"), target.get("m_SmallMap")
    if not d or not t or d == t:
        return []
    out = []
    for folder in UI_DIRS:
        s, dd = f"{folder}/{t}.unity3d", f"{folder}/{d}.unity3d"
        if s in files and dd in files:
            out.append((s, dd))
    return out


def _atlas_parts(env):
    """(textures {name: (obj, data)}, sprites {name: rect dict}) of a UI bundle."""
    tex, sprites = {}, {}
    for o in env.objects:
        if o.type.name == "Texture2D":
            t = o.read()
            tex[t.m_Name] = t
        elif o.type.name == "MonoBehaviour":
            try:
                tree = o.read_typetree()
            except Exception:
                continue
            for sp in tree.get("mSprites") or []:
                if isinstance(sp, dict) and "name" in sp:
                    sprites[sp["name"]] = sp
    return tex, sprites


def extract_sprites(bundle_path, names):
    """{name: RGBA image} for names that are a whole Texture2D or a sprite of a packed atlas."""
    tex, sprites = _atlas_parts(UnityPy.load(bundle_path))
    out, sheet = {}, None
    for name in names:
        if name in tex:
            out[name] = tex[name].image.convert("RGBA")
            continue
        sp = sprites.get(name)
        if not sp:
            continue
        if sheet is None:
            main = next((v for k, v in tex.items() if not _is_mask(k)), None)
            mask = next((v for k, v in tex.items() if _is_mask(k)), None)
            sheet = main.image.convert("RGBA")
            if mask:
                sheet.putalpha(mask.image.convert("L").resize(sheet.size))
        x, y, w, h = sp["x"], sp["y"], sp["width"], sp["height"]
        out[name] = sheet.crop((x, y, x + w, y + h))
    return out


def extract_sprite(bundle_path, name):
    return extract_sprites(bundle_path, [name]).get(name)


def _fit(img, tex):
    """Resize the icon to the texture's size; flatten on black when the format has no alpha
    (the game masks those heads into a circle itself)."""
    img = img.resize((tex.m_Width, tex.m_Height), Image.LANCZOS)
    if int(tex.m_TextureFormat) in NO_ALPHA_FORMATS:
        bg = Image.new("RGBA", img.size, (0, 0, 0, 255))
        bg.alpha_composite(img)
        img = bg
    return img


# --- registry -------------------------------------------------------------------------------

def registry_path(backup_root):
    return os.path.join(backup_root, SHARED, "heads.json")


def load_registry(backup_root):
    try:
        reg = json.load(open(registry_path(backup_root)))
    except (OSError, ValueError):
        return {}
    for k, v in list(reg.items()):  # first format: one head dict per default
        if isinstance(v, dict):
            reg[k] = [{"kind": "tex", "atlas": v["atlas"], "name": v["tex"], "src_atlas": v["src_atlas"],
                       "src": v["src"], "target": v.get("target")}]
    return reg


def save_registry(backup_root, reg):
    os.makedirs(os.path.join(backup_root, SHARED), exist_ok=True)
    json.dump(reg, open(registry_path(backup_root), "w"), indent=1)


# --- what to paint --------------------------------------------------------------------------

def head_entry(default, target):
    """Paint showing target's head icon on default, or None."""
    dh, th = default.get("m_Head") or "", target.get("m_Head") or ""
    if "/" not in dh or "/" not in th:
        return None
    da, dt = dh.split("/", 1)
    ta, ts = th.split("/", 1)
    # "auto": a whole Texture2D in Atlas_Hero_Head for default skins, a packed sprite for other skins.
    return {"kind": "auto", "atlas": da, "name": dt, "src_atlas": ta, "src": ts, "target": target["m_ID"]}


def is_skill_atlas(rel):
    """Skill icons live in Atlas_SkillIcon*.unity3d (defaults + some skin sets) and
    Atlas_SkinSkill*.unity3d (most skin sets, e.g. Gusion K' = S5610_Skin01)."""
    b = os.path.basename(rel).lower()
    return b.endswith(".unity3d") and ("skillicon" in b or "skinskill" in b)


def build_sprite_index(adb, files, cache_dir, assets):
    """{atlas name: [sprite names]} for every skill-icon atlas on the phone (UI/android copy)."""
    idx = {}
    for rel in sorted(files):
        if not rel.startswith("UI/android/") or not is_skill_atlas(rel):
            continue
        local = os.path.join(cache_dir, rel)
        if not os.path.exists(local):
            adb.pull(f"{assets}/{rel}", local)
        _, sprites = _atlas_parts(UnityPy.load(local))
        idx[os.path.basename(rel)[:-8]] = list(sprites)
    return idx


def icon_sets(hero_id, index):
    """{suffix: {base: (atlas, sprite)}} of the hero's skin icon sets, e.g. {"skin01": {"S5610": ...}}.
    The suffix is NOT always the model's skinNN (Gusion K' = model skin06, icons _Skin01)."""
    pat = re.compile(rf"^([SB]{hero_id}\d+)_(skin\d+)(_special)?$", re.I)
    sets = {}
    for atlas, names in index.items():
        for n in names:
            m = pat.match(n)
            if m and not (m.group(3) and m.group(1) in sets.get(m.group(2).lower(), {})):
                sets.setdefault(m.group(2).lower(), {})[m.group(1)] = (atlas, n)
    return sets


def skill_entries(hero_id, token, index, target_id):
    """Paints for target-skin skill icons: <base>_<token>[_Special] over <base> (S910_Skin07 -> S910).
    The plain variant wins over _Special when both exist."""
    where = {}
    for atlas, names in index.items():
        for n in names:
            where.setdefault(n, atlas)
    pat = re.compile(rf"^([SB]{hero_id}\d+)_{re.escape(token)}(_special)?$", re.I)
    picks = {}
    for n, atlas in where.items():
        m = pat.match(n)
        if not m:
            continue
        base = m.group(1)
        if base not in where or (base in picks and m.group(2)):
            continue
        picks[base] = {"kind": "sprite", "atlas": where[base], "name": base, "src_atlas": atlas,
                       "src": n, "target": target_id}
    return [picks[b] for b in sorted(picks)]


# --- rebuild --------------------------------------------------------------------------------

def _paint_packed(env, paints, icons):
    """Paste icons over sprite rects of a packed atlas (main RGB + optional mask alpha)."""
    tex, sprites = _atlas_parts(env)
    main = next((v for k, v in tex.items() if not _is_mask(k)), None)
    mask = next((v for k, v in tex.items() if _is_mask(k)), None)
    if main is None:
        return 0
    mimg = main.image.convert("RGBA")
    kimg = mask.image.convert("L") if mask else None
    done = 0
    for p in paints:
        sp, icon = sprites.get(p["name"]), icons.get((p["src_atlas"], p["src"]))
        if not sp or icon is None:
            continue
        x, y, w, h = sp["x"], sp["y"], sp["width"], sp["height"]
        icon = icon.resize((w, h), Image.LANCZOS)
        if kimg is not None:
            mimg.paste(icon.convert("RGB"), (x, y))
            sx, sy = kimg.width / mimg.width, kimg.height / mimg.height
            a = icon.getchannel("A").resize((max(1, round(w * sx)), max(1, round(h * sy))), Image.LANCZOS)
            kimg.paste(a, (round(x * sx), round(y * sy)))
        else:
            mimg.paste(icon, (x, y))
        done += 1
    if done:
        main.set_image(mimg)
        main.save()
        if kimg is not None:
            mask.set_image(kimg.convert("RGBA"))
            mask.save()
    return done


def rebuild_ui(adb, files, backup_fn, cache_dir, assets, backup_root, atlases=None, out_dir=None,
               paints=None, push=True):
    """Rebuild every touched shared atlas from its original plus all registered paints, push it.
    backup_fn(rel) returns the local path of the original (taking the backup if needed).
    paints: use these instead of the registry. push=False: only write out_dir, never the phone.
    Returns {rel: local path pushed} (the original itself when nothing is painted any more)."""
    if paints is None:
        reg = load_registry(backup_root)
        paints = [p for lst in reg.values() for p in lst]
    wanted = {p["atlas"] for p in paints} | set(atlases or ())
    pushed = {}
    for atlas in sorted(wanted):
        mine = [p for p in paints if p["atlas"] == atlas]
        icons = {}
        for src_atlas in {p["src_atlas"] for p in mine}:
            src_rel = next(iter(ui_rels(src_atlas, files)), None)
            if not src_rel:
                print(f"  icon source {src_atlas} not on device")
                continue
            # Read icons from the untouched original when this atlas is itself painted by some swap
            # (e.g. Atlas_SkinSkill_add holds both K' and Cosmic Gleam icons).
            local = os.path.join(backup_root, SHARED, src_rel)
            if not os.path.exists(local):
                local = os.path.join(cache_dir, src_rel)
                if not os.path.exists(local):
                    adb.pull(f"{assets}/{src_rel}", local)
            got = extract_sprites(local, [p["src"] for p in mine if p["src_atlas"] == src_atlas])
            icons.update({(src_atlas, n): img for n, img in got.items()})
        for rel in ui_rels(atlas, files):
            original = backup_fn(rel)
            if not mine:
                if not push:
                    continue
                adb.push(original, f"{assets}/{rel}")
                pushed[rel] = original
                print(f"  {rel}: restored original")
                continue
            env = UnityPy.load(original)
            done = 0
            tnames = set()
            for o in env.objects:
                if o.type.name == "Texture2D":
                    try:
                        tnames.add(o.peek_name())
                    except Exception:
                        pass
            tex_paints = {p["name"]: p for p in mine
                          if p["kind"] == "tex" or (p["kind"] == "auto" and p["name"] in tnames)}
            if tex_paints:
                for o in env.objects:
                    if o.type.name != "Texture2D":
                        continue
                    t = o.read()
                    p = tex_paints.get(t.m_Name)
                    icon = icons.get((p["src_atlas"], p["src"])) if p else None
                    if icon is not None:
                        t.set_image(_fit(icon, t))
                        t.save()
                        done += 1
            sprite_paints = [p for p in mine if p["kind"] == "sprite" or (p["kind"] == "auto" and p["name"] not in tnames)]
            if sprite_paints:
                done += _paint_packed(env, sprite_paints, icons)
            out = os.path.join(out_dir or os.path.join(cache_dir, "out"), rel)
            os.makedirs(os.path.dirname(out), exist_ok=True)
            with open(out, "wb") as fh:
                fh.write(env.file.save(packer="original"))
            if push:
                adb.push(out, f"{assets}/{rel}")
            pushed[rel] = out
            print(f"  {rel}: {done}/{len(mine)} icon(s) painted")
    return pushed
