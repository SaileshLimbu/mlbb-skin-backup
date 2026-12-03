#!/usr/bin/env python3
"""Parse the game's per-skin resource alternative table (Document/android/GameResAlternative.unity3d).

Each TextAsset GameResAlternative<skinId> is "$mulonggame_table_1\\0" '0', u32 rows, u32 cols(3),
then rows of (7-bit-length string ResName, u32 SkinId, string NewResName): the game loads
NewResName instead of ResName when that skin is used (effects, sounds, skill icons...).

  gameres_alt.py <bundle> [skinId ...]   -> print rows (all skins when no id given)
"""
import struct
import sys


def _str(b, o):
    n, shift = 0, 0
    while True:
        c = b[o]; o += 1
        n |= (c & 0x7F) << shift
        if c < 0x80:
            break
        shift += 7
    return b[o:o + n].decode("utf-8", "replace"), o + n


def parse_part(data):
    head = b"$mulonggame_table_1\x00"
    if not data.startswith(head):
        return []
    o = len(head) + 1  # '0'
    rows, cols = struct.unpack_from("<II", data, o)
    o += 8
    out = []
    for _ in range(rows):
        res, o = _str(data, o)
        sid = struct.unpack_from("<I", data, o)[0]; o += 4
        new, o = _str(data, o)
        out.append((res, sid, new))
    return out


def load(bundle_path):
    """{skinId: {ResName: NewResName}}"""
    import UnityPy
    table = {}
    for obj in UnityPy.load(bundle_path).objects:
        if obj.type.name != "TextAsset":
            continue
        t = obj.read()
        data = t.m_Script if isinstance(t.m_Script, bytes) else t.m_Script.encode("utf-8", "surrogateescape")
        for res, sid, new in parse_part(data):
            table.setdefault(sid, {})[res] = new
    return table


if __name__ == "__main__":
    tab = load(sys.argv[1])
    ids = [int(x) for x in sys.argv[2:]] or sorted(tab)
    for sid in ids:
        for res, new in sorted(tab.get(sid, {}).items()):
            print(sid, res, "->", new)
