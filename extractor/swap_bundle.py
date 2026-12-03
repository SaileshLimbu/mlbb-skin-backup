#!/usr/bin/env python3
"""Rewrite a skin AssetBundle so it loads under another bundle's name.

Usage: swap_bundle.py <src.unity3d> <dst_stem> <out_dir> [ref.unity3d]
  e.g. swap_bundle.py hero_warrior_skin08_add.unity3d hero_warrior_skin out/
  ref = original target bundle; its container path is copied exactly
  (needed when the source prefab lives in another folder, e.g. skin08/).

Rewrites: AssetBundle m_Name/m_AssetBundleName, m_Container prefab path,
prefab root GameObject name, inner CAB name (+ every archive:/CAB stream path),
and MonoBehaviour string fields equal to the source stem (ParticleSysMgr.m_strName).
m_Dependencies is kept so the source skin's shader bundles still load.
"""
import hashlib
import os
import sys

import UnityPy

AB_PREFIX = "assets/res_version/android/art/android/"


def replace_strings(node, old, new):
    changed = False
    if isinstance(node, dict):
        for k, v in node.items():
            if isinstance(v, str) and old in v:
                node[k] = v.replace(old, new)
                changed = True
            elif isinstance(v, (dict, list)):
                changed |= replace_strings(v, old, new)
    elif isinstance(node, list):
        for i, v in enumerate(node):
            if isinstance(v, str) and old in v:
                node[i] = v.replace(old, new)
                changed = True
            elif isinstance(v, (dict, list)):
                changed |= replace_strings(v, old, new)
    return changed


def container_paths(path):
    for o in UnityPy.load(path).objects:
        if o.type.name == "AssetBundle":
            t = o.read_typetree()
            return t["m_Name"], [p for p, _ in t["m_Container"]]
    return None, []


def swap_bundle(src, dst_stem, out_path, ref=None, container=None):
    """ref: the original bundle being replaced (its name + container paths are copied).
    container: container paths to use when there is no original file (resource only in a pack)."""
    src_stem = os.path.basename(src).rsplit(".unity3d", 1)[0]
    dst_ab = AB_PREFIX + dst_stem + ".unity3d"
    ref_paths = list(container) if container else None
    if ref:
        dst_ab, ref_paths = container_paths(ref)

    env = UnityPy.load(src)
    bundle = list(env.files.values())[0]
    old_cab = next(n for n in bundle.files if not n.endswith(".resS"))
    # Unique CAB so the original source bundle can stay loaded alongside.
    new_cab = "CAB-" + hashlib.md5(f"{dst_ab}|{src_stem}".encode()).hexdigest()

    for obj in env.objects:
        name = obj.type.name
        if name in ("Transform", "MonoScript"):
            continue
        try:
            tree = obj.read_typetree()
        except Exception:
            continue
        changed = replace_strings(tree, old_cab, new_cab)
        # Effect pool keys by ParticleSysMgr.m_strName; must match the requested name.
        if name == "MonoBehaviour":
            for k, v in tree.items():
                if v == src_stem:
                    tree[k] = dst_stem
                    changed = True
        if name == "AssetBundle":
            tree["m_Name"] = dst_ab
            tree["m_AssetBundleName"] = dst_ab
            cont = tree["m_Container"]
            if ref_paths and len(ref_paths) == len(cont):
                tree["m_Container"] = [(ref_paths[i], info) for i, (_, info) in enumerate(cont)]
            else:
                tree["m_Container"] = [(p.replace(src_stem, dst_stem), info) for p, info in cont]
            changed = True
        elif name == "GameObject" and tree.get("m_Name") == src_stem:
            tree["m_Name"] = dst_stem
            changed = True
        if changed:
            obj.save_typetree(tree)

    bundle.files = {n.replace(old_cab, new_cab): f for n, f in bundle.files.items()}
    for n, f in bundle.files.items():
        if hasattr(f, "name"):
            f.name = n

    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    with open(out_path, "wb") as fh:
        fh.write(bundle.save(packer="original"))
    return old_cab, new_cab


def main():
    src, dst_stem, out_dir = sys.argv[1:4]
    ref = sys.argv[4] if len(sys.argv) > 4 else None
    out = os.path.join(out_dir, dst_stem + ".unity3d")
    old_cab, new_cab = swap_bundle(src, dst_stem, out, ref)
    print(f"{os.path.basename(src)} -> {dst_stem}  {old_cab} -> {new_cab}  {out}")


if __name__ == "__main__":
    main()
