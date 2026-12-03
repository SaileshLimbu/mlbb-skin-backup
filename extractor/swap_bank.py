#!/usr/bin/env python3
"""Make a Wwise soundbank answer to another skin's bank/event names.

Usage: swap_bank.py <src.bnk> <dst_bank_name> <out.bnk> <src_skin> <dst_skin> <name> [<name> ...]
  e.g. swap_bank.py sfx_1289.2021.bnk sfx_1281 out/sfx_1281.2021.bnk 1289 1281 \
           play_1281_Atk play_vo_1281_Dead ...

Wwise IDs are FNV-1 (lowercased) of the name. BKHD bank id is set to
fnv(dst_bank_name). Each <name> is an event the game posts for dst_skin; the src
event named name.replace(dst_skin, src_skin) gets its ID rewritten to fnv(name).
"""
import struct
import sys


def fnv(s):
    h = 2166136261
    for c in s.lower().encode():
        h = (h * 16777619) & 0xFFFFFFFF
        h ^= c
    return h


def hirc_events(data):
    """Return ({event_id: offset_of_id}, set_of_all_object_ids)."""
    events, ids = {}, set()
    o = 0
    while o + 8 <= len(data):
        tag = bytes(data[o:o + 4])
        size = struct.unpack_from("<I", data, o + 4)[0]
        if tag == b"HIRC":
            count = struct.unpack_from("<I", data, o + 8)[0]
            q = o + 12
            for _ in range(count):
                otype = data[q]
                osize, oid = struct.unpack_from("<II", data, q + 1)
                ids.add(oid)
                if otype == 4:
                    events[oid] = q + 5
                q += 5 + osize
        o += 8 + size
    return events, ids


def swap_bank(src, dst_bank, out, pairs):
    """pairs: [(default event name the game posts, target event name in src bank)]."""
    data = bytearray(open(src, "rb").read())
    o = 0
    while o + 8 <= len(data):
        size = struct.unpack_from("<I", data, o + 4)[0]
        if bytes(data[o:o + 4]) == b"BKHD":
            struct.pack_into("<I", data, o + 12, fnv(dst_bank))
        o += 8 + size

    events, ids = hirc_events(data)
    done = []
    for name, src_name in pairs:
        old, new = fnv(src_name), fnv(name)
        if old not in events:
            continue
        if new in ids and new != old:
            raise ValueError(f"id collision for {name}")
        struct.pack_into("<I", data, events[old], new)
        done.append(name)
    open(out, "wb").write(data)
    return done


def main():
    src, dst_bank, out, src_skin, dst_skin = sys.argv[1:6]
    names = sys.argv[6:]
    done = swap_bank(src, dst_bank, out, [(n, n.replace(dst_skin, src_skin)) for n in names])
    print(f"{out}: bank id {fnv(dst_bank)}, {len(done)}/{len(names)} events remapped")


if __name__ == "__main__":
    main()
