#!/usr/bin/env python3
"""Make a hero's default skin look and sound like another skin of the same hero.
Local study tool: works on the attached device's MLBB asset folder only.

  swap_skin.py apply <target_skin_id> [--onto <skin_id>] [--serial S] [--dry-run] [--no-audio] [--force]
                     [--icon-set SkinNN|none]
  swap_skin.py revert <base_skin_id> [--serial S]   (the skin that was swapped; default skin if no --onto)
  swap_skin.py status

apply:
  - finds the hero's default costume in all_skins.json (prefab without _skinNN)
  - pairs every <name>_skinNN* bundle of the target with the default bundle it
    replaces (same folder, incl. zzp1_/zzp2_), rebuilds it with swap_bundle
  - rewrites the target's sfx/vo/show/show_vo banks to answer the default's
    event names (names recovered with wwise_crack)
  - swaps the portrait bundle (m_SmallMap), paints the target's head icon (m_Head) and its
    custom skill icons (<sprite>_SkinNN, only some skins have them) into the shared atlases
    (see swap_ui.py)
  - backs up every original once (local + on device), restores files a previous
    swap touched that this one doesn't, pushes and md5-checks everything
Run with .venv/bin/python from the project folder. Restart MLBB fully afterwards.
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from swap_bank import fnv, hirc_events, swap_bank  # noqa: E402
from swap_bundle import container_paths, swap_bundle  # noqa: E402
import swap_ui  # noqa: E402
import gameres_alt  # noqa: E402

ALT_TABLE = "Document/android/GameResAlternative.unity3d"


def load_alt_table(adb):
    """The game's own per-skin swap lists (GameResAlternative<skinId>): {skinId: {default name: skin name}}.
    Bundle names, "Atlas/Sprite" icon names and Wwise event names (Play_/Stop_)."""
    local = os.path.join(WORK, swap_ui.SHARED, ALT_TABLE)
    adb.pull(f"{ASSETS}/{ALT_TABLE}", local)
    return gameres_alt.load(local)


def merge_rows(rows_base, rows_target, base_is_default):
    """{name the game loads for the base skin: name it should load instead (target's)}.
    For resource r the base loads rows_base.get(r, r) and the target rows_target.get(r, r).
    When the base falls back to the default r but the target customises it, changing r would also
    change the default skin, so those are skipped (counted)."""
    out, skipped = {}, 0
    for r in set(rows_base) | set(rows_target):
        if r not in rows_base and not base_is_default:
            skipped += 1
            continue
        dst, src = rows_base.get(r, r), rows_target.get(r, r)
        if dst != src:
            out[dst] = src
    return out, skipped


PACK = "Art/android/ArtResource.unity3d"


def load_pack_index(adb, files):
    """{prefab name lower: container path} of the in-pack bundle that ships many heroes' default
    effects/models (ArtResource). Those resources have no file of their own until the game
    downloads an override, so a swap creates that override file."""
    import UnityPy
    local = os.path.join(WORK, swap_ui.SHARED, PACK)
    meta = local + ".size"
    size = adb.shell(f"stat -c %s '{ASSETS}/{PACK}'", check=False).strip()
    if not os.path.exists(local) or not os.path.exists(meta) or open(meta).read() != size:
        adb.pull(f"{ASSETS}/{PACK}", local)
        open(meta, "w").write(size)
    cache = local + ".index.json"
    if os.path.exists(cache) and os.path.getmtime(cache) >= os.path.getmtime(local):
        return json.load(open(cache))
    idx = {os.path.basename(p)[:-7].lower(): p for p in UnityPy.load(local).container if p.endswith(".prefab")}
    json.dump(idx, open(cache, "w"))
    return idx


def table_pairs(rows, files, pack=None):
    """Bundle pairs from the table: (src rel, dst rel), incl. zzp1_/zzp2_ copies. When the
    default only exists inside the pack, dst is a new file next to the target's file."""
    by_name = {}
    for rel in files:
        if rel.startswith("Art/android/") and rel.endswith(".unity3d"):
            by_name.setdefault(rel.rsplit("/", 1)[1][:-8].lower(), []).append(rel)
    out = []
    for dflt, tgt in rows.items():
        if "/" in dflt or re.match(r"(play|stop)_", dflt, re.I):
            continue
        for pfx in ("", "zzp1_", "zzp2_"):
            srcs, dsts = by_name.get((pfx + tgt).lower(), []), by_name.get((pfx + dflt).lower(), [])
            if srcs and dsts:
                out.append((srcs[0], dsts[0]))
            elif srcs and pack and (pfx + dflt).lower() in pack:
                out.append((srcs[0], f"{srcs[0].rsplit('/', 1)[0]}/{pfx + dflt}.unity3d"))
    return out

ASSETS = ("/storage/emulated/0/Android/obb/com.powersoft/scopedStorage/com.mobile.legends/"
          "Android/data/com.mobile.legends/files/dragon2017/assets")
DEV_BACKUP = "/storage/emulated/0/Android/obb/com.powersoft/scopedStorage/nl_swap_backup"
BACKUP = os.path.join(HERE, "swap_backup")
WORK = os.path.join(HERE, "swap_work")
BANK_KINDS = ("sfx", "vo", "show", "show_vo")


class Adb:
    def __init__(self, serial):
        self.base = ["adb"] + (["-s", serial] if serial else [])

    def run(self, *args, check=True):
        r = subprocess.run(self.base + list(args), stdin=subprocess.DEVNULL,
                           capture_output=True, text=True)
        if check and r.returncode != 0:
            raise RuntimeError(f"adb {' '.join(args)}: {r.stderr.strip() or r.stdout.strip()}")
        return r.stdout

    def shell(self, cmd, check=True):
        return self.run("shell", cmd, check=check)

    def pull(self, remote, local):
        os.makedirs(os.path.dirname(local), exist_ok=True)
        self.run("pull", "-q", remote, local)

    def push(self, local, remote):
        self.run("push", "-q", local, remote)

    def md5(self, base, rels):
        out = {}
        for i in range(0, len(rels), 50):
            chunk = " ".join(f"'{r}'" for r in rels[i:i + 50])
            for line in self.shell(f"cd '{base}' && md5sum {chunk}", check=False).splitlines():
                parts = line.split(None, 1)
                if len(parts) == 2:
                    out[parts[1].strip()] = parts[0]
        return out


def md5_file(path):
    return hashlib.md5(open(path, "rb").read()).hexdigest()


def load_skins():
    return json.load(open(os.path.join(HERE, "all_skins.json")))["skins"]


def find_default(skins, hero_id):
    defs = [r for r in skins if r.get("m_HeroId") == hero_id
            and not re.search(r"_skin\d+", r.get("m_Prefabs", ""), re.I)]
    return min(defs, key=lambda r: r["m_ID"]) if defs else None


def state_path(default_id):
    return os.path.join(BACKUP, str(default_id), "state.json")


def load_state(default_id):
    p = state_path(default_id)
    return json.load(open(p)) if os.path.exists(p) else None


def backup(adb, default_id, rel, device=True):
    """Keep the first-seen original of rel, locally and on device. Never overwritten.
    device=False (build-only) keeps the local copy only and writes nothing to the phone."""
    local = os.path.join(BACKUP, str(default_id), rel)
    if not os.path.exists(local):
        adb.pull(f"{ASSETS}/{rel}", local)
    if not device:
        return local
    dev = f"{DEV_BACKUP}/{default_id}/{rel}"
    adb.shell(f"[ -e '{dev}' ] || (mkdir -p '{os.path.dirname(dev)}' && cp -p '{ASSETS}/{rel}' '{dev}')")
    return local


def restore(adb, default_id, rels):
    for rel in rels:
        local = os.path.join(BACKUP, str(default_id), rel)
        if os.path.exists(local):
            adb.push(local, f"{ASSETS}/{rel}")
            print("  restored", rel)
        else:
            print("  NO BACKUP for", rel)


def list_device(adb):
    out = adb.shell(f"cd '{ASSETS}' && find Art/android Audio/android UI/android AstcInPack/UI/android -type f")
    return [l.strip() for l in out.splitlines() if l.strip()]


def hero_aliases(hero, hero_id):
    """Internal model name plus display name: effect files may use either (hero_Gusin_skin vs
    next_Gusion_skill1). Other heroes' files that slip through are dropped by the container check."""
    names = {hero.lower()}
    try:
        disp = json.load(open(os.path.join(HERE, "heroes.json"))).get(str(hero_id))
        if disp:
            names.add(re.sub(r"[^a-z0-9]", "", disp.lower()))
    except (OSError, ValueError):
        pass
    return names


def work_name(target):
    """swap_work folder name: <Hero>_<Skin name>, e.g. Gusion_Minato_Namikaze."""
    try:
        hero = json.load(open(os.path.join(HERE, "heroes.json"))).get(str(target["m_HeroId"]))
    except (OSError, ValueError):
        hero = None
    clean = lambda x: re.sub(r"[^A-Za-z0-9]+", "_", x or "").strip("_")  # noqa: E731
    return f"{clean(hero) or 'Hero' + str(target['m_HeroId'])}_{clean(target.get('m_mName')) or target['m_ID']}"


def pair_bundles(files, token, aliases, cityaction, base_token=None):
    """Name-rule pairs (target file -> file it replaces). With base_token the target's skinNN is
    renamed to the base skin's skinNN; without it, onto the hero's default (no skin number)."""
    tok = re.compile(token + r"(?!\d)", re.I)
    by_dir = {}
    for rel in files:
        if rel.endswith(".unity3d"):
            d, n = rel.rsplit("/", 1)
            by_dir.setdefault(d, {})[n[:-8].lower()] = n[:-8]
    pairs, taken, unmatched = [], set(), []
    for rel in sorted(files):
        if not rel.startswith("Art/android/") or not rel.endswith(".unity3d"):
            continue
        d, n = rel.rsplit("/", 1)
        base = n[:-8]
        low = base.lower()
        if not tok.search(base) or not any(a in low for a in aliases):
            continue
        if "cityaction" in low and not cityaction:
            continue
        b1 = tok.sub(base_token or "skin", base)
        b2 = re.sub("_" + token + r"(?!\d)", "", base, flags=re.I)
        strip = lambda b: b[:-4] if b.lower().endswith("_add") else b  # noqa: E731
        cands = [b1] if base_token else [b1, strip(b1), b2, strip(b2), b2 + "_add"]
        # Some skins carry a doubled effect prefix (Gusion K': nextnext_Gusion_X_skin06_add -> next_Gusion_X).
        if not base_token and re.match(r"(zzp\d_)?nextnext_", b2, re.I):
            b3 = re.sub(r"nextnext_", "next_", b2, count=1, flags=re.I)
            cands += [b3, strip(b3), b3 + "_add"]
        names = by_dir.get(d, {})
        for c in cands:
            real = names.get(c.lower())
            ok = re.search(re.escape(base_token) + r"(?!\d)", real, re.I) if base_token and real else \
                (real and not re.search(r"skin\d", real, re.I))
            if real and real.lower() != low and ok:
                dst = f"{d}/{real}.unity3d"
                if dst not in taken:
                    taken.add(dst)
                    pairs.append((rel, dst))
                break
        else:
            unmatched.append(rel)
    return pairs, unmatched


def crack_names(default_id, target_id, default_ids, target_ids, work):
    cache = os.path.join(work, "event_names.txt")
    if not os.path.exists(cache):
        exe = os.path.join(HERE, ".build", "wwise_crack")
        src = os.path.join(HERE, "wwise_crack.c")
        if not os.path.exists(exe) or os.path.getmtime(exe) < os.path.getmtime(src):
            os.makedirs(os.path.dirname(exe), exist_ok=True)
            subprocess.run(["cc", "-O2", "-o", exe, src], check=True)
        tw, df = os.path.join(work, "target_ids.txt"), os.path.join(work, "default_ids.txt")
        open(tw, "w").write("\n".join(map(str, sorted(target_ids))))
        open(df, "w").write("\n".join(map(str, sorted(default_ids))))
        print("  cracking event names (about a minute)...")
        out = subprocess.run([exe, os.path.join(HERE, "wwise_words.txt"), tw, df,
                              str(default_id), str(target_id)],
                             capture_output=True, text=True, check=True).stdout
        names = sorted({l.split(None, 1)[1] for l in out.splitlines() if " " in l})
        open(cache, "w").write("\n".join(names))
    names = set(filter(None, open(cache).read().split("\n")))
    for t in ("play_show_{}", "play_show_vo_{}", "play_{}", "play_vo_{}"):
        n = t.format(default_id)
        if fnv(n) in default_ids and fnv(t.format(target_id)) in target_ids:
            names.add(n)
    return sorted(names)


def apply(args):
    skins = load_skins()
    target = next((r for r in skins if r["m_ID"] == args.target), None)
    if not target:
        sys.exit(f"skin {args.target} not in all_skins.json")
    default = find_default(skins, target["m_HeroId"])
    if not default or default["m_ID"] == target["m_ID"]:
        sys.exit("no default skin found for that hero, or target is the default")
    base = default
    if args.onto:
        base = next((r for r in skins if r["m_ID"] == args.onto), None)
        if not base or base.get("m_HeroId") != target["m_HeroId"]:
            sys.exit(f"--onto {args.onto}: not a skin of the same hero")
        if base["m_ID"] == target["m_ID"]:
            sys.exit("--onto is the target itself")
    on_default = base["m_ID"] == default["m_ID"]
    # D = the skin whose files get replaced (the base); the hero default only names the hero.
    D, T = base["m_ID"], target["m_ID"]
    m = re.search(r"_(skin\d+)", target["m_Prefabs"], re.I)
    token = m.group(1)
    base_token = None if on_default else re.search(r"_(skin\d+)", base["m_Prefabs"], re.I).group(1)
    hm = re.match(r"hero_(.+?)_skin", default["m_Prefabs"], re.I) or \
        re.match(r"hero_(.+?)_skin\d+", target["m_Prefabs"], re.I)
    hero = hm.group(1)
    print(f"hero {target['m_HeroId']} ({hero}): base {D} {base['m_Prefabs']} [{base.get('m_mName', '')}]"
          f"{' (default)' if on_default else ''}  <-  target {T} {target['m_Prefabs']} [{target.get('m_mName', '')}]")

    adb = Adb(args.serial)
    files = list_device(adb)
    table = load_alt_table(adb)
    rows, skipped_shared = merge_rows({} if on_default else table.get(D, {}), table.get(T, {}), on_default)
    if skipped_shared:
        print(f"  {skipped_shared} resources the target customises but the base uses from the default skin:"
              " left alone (changing them would change the default skin too)")
    aliases = hero_aliases(hero, target["m_HeroId"])
    pack = load_pack_index(adb, files) if on_default else {}
    tpairs = table_pairs(rows, files, pack)
    guessed, unmatched = pair_bundles(files, token, aliases, True, base_token)
    # Default model / effects that only exist inside the pack: create an override file next to the target.
    if pack:
        still = []
        for u in unmatched:
            d, n = u.rsplit("/", 1)
            stem = n[:-8]
            cands = [re.sub(token + r"(?!\d)", "skin", stem, flags=re.I)]
            cands += [c[:-4] for c in cands if c.lower().endswith("_add")]
            hit = next((c for c in cands if c.lower() in pack), None)
            if hit:
                guessed.append((u, f"{d}/{hit}.unity3d"))
            else:
                still.append(u)
        unmatched = still
    # The table is authoritative; name rules only add what it doesn't cover (the model, mostly).
    tsrc, tdst = {s for s, _ in tpairs}, {d for _, d in tpairs}
    pairs = tpairs + [(s, d) for s, d in guessed if s not in tsrc and d not in tdst]
    unmatched = [u for u in unmatched if u not in tsrc]
    print(f"  game table: {len(rows)} rows to change, {len(tpairs)} bundle pairs on device")
    # Only report unmatched files that are clearly this hero's (hero name as a whole _-segment
    # after an optional "next"/"next_war2"-style prefix is too fuzzy; use the model + same-prefix rule).
    mine = [u for u in unmatched if re.search(rf"(^|[_/]){re.escape(hero)}(_|$)|hero_{re.escape(hero)}_",
                                              u.rsplit("/", 1)[1][:-8], re.I)]
    model = [u for u in unmatched if re.search(rf"/hero_{re.escape(hero)}_{token}", u, re.I)]
    if model:
        print(f"WARNING: base model bundle(s) not on device for: {', '.join(os.path.basename(m) for m in model)}")
        print("  The game downloads skins on demand. Preview the base skin in the"
              " hero menu (or play a match with it), then rerun.")
        if not args.dry_run and not args.force:
            sys.exit("  Stopping (partial swap would mix models). Use --force to swap the rest anyway.")
    if mine:
        print(f"{len(mine)} target bundles have no counterpart on the base skin (skipped), e.g. "
              + ", ".join(os.path.basename(m) for m in mine[:4]))
    names_on_dev = {f.rsplit("/", 1)[1]: f for f in files}
    banks = []
    if not args.no_audio:
        # Same suffix on both sides only: sfx_D.2021.bnk <- sfx_T.2021.bnk. Legacy sfx_D.bnk and
        # language variants (vo_D_m_id.2021.bnk) stay untouched unless the target has them too.
        for k in BANK_KINDS:
            for n, d in names_on_dev.items():
                if n.startswith(f"{k}_{D}") and n.endswith(".bnk"):
                    suffix = n[len(f"{k}_{D}"):]
                    if not (suffix.startswith(".") or suffix.startswith("_m_")):
                        continue
                    s = names_on_dev.get(f"{k}_{T}{suffix}")
                    if s:
                        banks.append((k, s, d))
    fileset = set(files)
    stage_pairs, blank = [], []
    if True:  # lobby stage + showcase are always part of a swap
        by_base = {f.rsplit("/", 1)[1][:-8].lower(): f for f in files
                   if f.startswith("Art/android/") and f.endswith(".unity3d") and "/zzp" not in f}
        sb, stg = base.get("m_SceneChange"), target.get("m_SceneChange")
        if sb and stg and sb.lower() != stg.lower() and sb.lower() in by_base and stg.lower() in by_base:
            stage_pairs.append((by_base[stg.lower()], by_base[sb.lower()]))
            others = [r["m_ID"] for r in skins if r.get("m_SceneChange") == sb and r["m_ID"] != D]
            print(f"  lobby stage {stg} -> {sb} (shared: also the stage of {len(others)} other skins, e.g. {others[:6]})")
        elif sb != stg:
            print(f"  lobby stage {stg!r} -> {sb!r} not possible (missing on device)")
        for e in base.get("m_Effect") or []:
            rel = by_base.get(str(e).split("/")[0].lower())
            if rel and rel not in {d for _, d in pairs}:  # a piece the target replaces stays visible
                blank.append(rel)
    portraits = swap_ui.portrait_pairs(base, target, fileset)
    head = swap_ui.head_entry(base, target)
    if head and not swap_ui.ui_rels(head["atlas"], fileset):
        print(f"  head atlas {head['atlas']} not on device, head icon skipped")
        head = None
    sets = {}
    if args.icon_set and args.icon_set.lower() != "none":
        index = swap_ui.build_sprite_index(adb, fileset, os.path.join(WORK, swap_ui.SHARED), ASSETS)
        skills = swap_ui.skill_entries(target["m_HeroId"], args.icon_set.lower(), index, T)
    elif args.icon_set:
        skills = []
    else:
        skills = []
        for dflt, tgt in sorted(rows.items()):
            if "/" not in dflt or "/" not in tgt:
                continue
            da, dn = dflt.split("/", 1)
            sa, sn = tgt.split("/", 1)
            if swap_ui.ui_rels(da, fileset) and swap_ui.ui_rels(sa, fileset):
                skills.append({"kind": "sprite", "atlas": da, "name": dn, "src_atlas": sa, "src": sn, "target": T})
            else:
                print(f"  icon {tgt} or its atlas not on device, skipped")
    paints = ([head] if head else []) + skills
    print(f"{len(pairs)} bundle pairs (before hero check), {len(banks)} sound banks, "
          f"{len(portraits)} portrait bundles, head icon: {'yes' if head else 'no'}, "
          f"skill icons: {len(skills) or 'none'}")
    if args.dry_run:
        for s, d in pairs + portraits:
            print(f"  {s}  ->  {d}")
        for k, s, d in banks:
            print(f"  {s}  ->  {d}")
        for s, d in stage_pairs:
            print(f"  {s}  ->  {d}   [lobby stage, shared]")
        for d in blank:
            print(f"  (hidden) {d}")
        for p in paints:
            print(f"  {p['src_atlas']}/{p['src']}  ->  {p['atlas']}/{p['name']}")
        return

    work = os.path.join(WORK, work_name(target) + ("" if on_default else "_on_" + work_name(base).split("_", 1)[1]))
    os.makedirs(work, exist_ok=True)
    build_only = args.build_only
    if build_only:  # fresh out/: drop files left by an earlier apply (e.g. atlases with other heroes' icons)
        shutil.rmtree(os.path.join(work, "out"), ignore_errors=True)

    def bk(key, rel):
        return backup(adb, key, rel, device=not build_only)
    pushed = {}

    hero_dir = re.compile(rf"/{target['m_HeroId']}_|_{re.escape(hero.lower())}/")
    skipped = []
    tset = set(tpairs)
    created = []
    for s, d in pairs:
        src_local = os.path.join(work, "src", s)
        if not os.path.exists(src_local):
            adb.pull(f"{ASSETS}/{s}", src_local)
        _, paths = container_paths(src_local)
        # Hero folder in the prefab path, or the hero name as a whole _-segment of the file name
        # (trails live in a common folder; "mechwarrior" must not match "warrior").
        in_name = bool(aliases & set(os.path.basename(s).lower()[:-8].split("_")))
        if (s, d) not in tset and not in_name and not any(hero_dir.search(p.lower()) for p in paths):
            skipped.append(s)
            continue
        stem = os.path.basename(d)[:-8]
        if d in fileset:
            ref, cont = bk(D, d), None
        else:  # resource only inside the pack: new override file, deleted again on revert
            ref, cont = None, [pack[stem.lower()]]
            created.append(d)
        out = os.path.join(work, "out", d)
        try:
            swap_bundle(src_local, stem, out, ref, cont)
        except Exception as e:  # keep going; report at the end
            print(f"  FAIL {s}: {e}")
            continue
        pushed[d] = out
    if skipped:
        print(f"  skipped {len(skipped)} bundles of another hero (name clash)")

    if banks:
        bank_ids = {}
        for k, s, d in banks:
            for rel in (s, d):
                loc = os.path.join(work, "src", rel)
                if rel == d:
                    loc = bk(D, d)
                elif not os.path.exists(loc):
                    adb.pull(f"{ASSETS}/{rel}", loc)
                bank_ids[rel] = (loc, set(hirc_events(open(loc, "rb").read())[0]))
        target_ids = set().union(*(bank_ids[s][1] for _, s, _ in banks))
        default_ids = set().union(*(bank_ids[d][1] for _, _, d in banks))
        # Table event pairs first (names can differ: Play_1561_atk01 -> Play_1567_atk_01),
        # then cracked names for events the table doesn't list.
        ev = {dflt: tgt for dflt, tgt in rows.items() if re.match(r"(play|stop)_", dflt, re.I)}
        for n in crack_names(D, T, default_ids, target_ids, work):
            ev.setdefault(n, n.replace(str(D), str(T)))
        for k, s, d in banks:
            mine = [(n, src) for n, src in ev.items() if fnv(src) in bank_ids[s][1]]
            out = os.path.join(work, "out", d)
            os.makedirs(os.path.dirname(out), exist_ok=True)
            done = swap_bank(bank_ids[s][0], f"{k}_{D}", out, mine)
            print(f"  {os.path.basename(d)}: {len(done)}/{len(bank_ids[d][1])} base events now play target audio")
            pushed[d] = out

    # Lobby stage (m_SceneChange) + hide the base's own showcase pieces (m_Effect).
    shared_files = []
    if stage_pairs or blank:
        for s, d in stage_pairs:
            src_local = os.path.join(work, "src", s)
            if not os.path.exists(src_local):
                adb.pull(f"{ASSETS}/{s}", src_local)
            out = os.path.join(work, "out", d)
            swap_bundle(src_local, os.path.basename(d)[:-8], out, backup(adb, swap_ui.SHARED, d))
            pushed[d] = out
            shared_files.append(d)
        for d in blank:
            out = os.path.join(work, "out", d)
            make_inactive(backup(adb, D, d), out)
            pushed[d] = out
        print(f"  lobby stage: {len(stage_pairs)} swapped, {len(blank)} base showcase pieces hidden")

    for s, d in portraits:
        src_local = os.path.join(work, "src", s)
        if not os.path.exists(src_local):
            adb.pull(f"{ASSETS}/{s}", src_local)
        out = os.path.join(work, "out", d)
        try:
            swap_bundle(src_local, os.path.basename(d)[:-8], out, bk(D, d))
            pushed[d] = out
        except Exception as e:
            print(f"  FAIL portrait {s}: {e}")

    if created:
        print(f"  {len(created)} override files created for resources that only exist inside {PACK}")
    if build_only:
        # Shared atlases: original + this skin's icons only. Registry, phone and state untouched.
        if paints:
            shared = swap_ui.rebuild_ui(adb, fileset, lambda rel: bk(swap_ui.SHARED, rel),
                                        os.path.join(WORK, swap_ui.SHARED), ASSETS, BACKUP,
                                        out_dir=os.path.join(work, "out"), paints=paints, push=False)
            pushed.update(shared)
        print(f"built {len(pushed)} files in {os.path.relpath(os.path.join(work, 'out'), HERE)} (phone not changed)")
        return
    prev = load_state(D)
    if prev:
        stale = sorted(set(prev["files"]) - set(pushed))
        gone = [r for r in prev.get("created", []) if r not in pushed]
        sh = [r for r in prev.get("shared_files", []) if r not in pushed]
        if stale or gone or sh:
            print(f"restoring {len(stale) + len(sh)} files / removing {len(gone)} created files from previous swap ({prev['target']})")
            restore(adb, D, [r for r in stale if r not in gone])
            remove_created(adb, gone)
            restore(adb, swap_ui.SHARED, sh)
    for rel, out in pushed.items():
        adb.push(out, f"{ASSETS}/{rel}")

    reg = swap_ui.load_registry(BACKUP)
    old = reg.pop(str(D), [])
    if paints:
        reg[str(D)] = paints
    swap_ui.save_registry(BACKUP, reg)
    touched = {p["atlas"] for p in old + paints}
    if touched:
        # Painted shared atlases go into this skin's own out/ so one folder holds every file pushed.
        shared = swap_ui.rebuild_ui(adb, fileset, lambda rel: backup(adb, swap_ui.SHARED, rel),
                                    os.path.join(WORK, swap_ui.SHARED), ASSETS, BACKUP, touched,
                                    out_dir=os.path.join(work, "out"))
        pushed.update(shared)
    dev = adb.md5(ASSETS, sorted(pushed))
    bad = [r for r, o in pushed.items() if dev.get(r) != md5_file(o)]
    own = sorted(r for r in pushed if not os.path.exists(os.path.join(BACKUP, swap_ui.SHARED, r)))
    json.dump({"default": D, "base": D, "hero_default": default["m_ID"], "target": T, "files": own,
               "created": sorted(created), "shared_files": sorted(shared_files),
               "head": bool(head), "skill_icons": len(skills)},
              open(state_path(D), "w"), indent=1)
    print(f"pushed {len(pushed)} files, md5 mismatches: {len(bad)}")
    for r in bad:
        print("  MISMATCH", r)
    print("Close MLBB fully and reopen it.")


def make_inactive(src, out):
    """Copy of a bundle whose root GameObject is inactive: the effect loads but shows nothing."""
    import UnityPy
    env = UnityPy.load(src)
    stem = os.path.basename(out)[:-8]
    for o in env.objects:
        if o.type.name == "GameObject":
            t = o.read_typetree()
            if t.get("m_Name") == stem or t.get("m_Name", "").lower() == stem.lower():
                t["m_IsActive"] = False
                o.save_typetree(t)
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "wb") as fh:
        fh.write(list(env.files.values())[0].save(packer="original"))


def remove_created(adb, rels):
    for rel in rels:
        adb.shell(f"rm -f '{ASSETS}/{rel}'", check=False)
        print("  removed", rel)


def revert(args):
    st = load_state(args.default)
    root = os.path.join(BACKUP, str(args.default))
    if not os.path.isdir(root):
        sys.exit(f"no backup for {args.default}")
    rels = sorted(os.path.relpath(os.path.join(dp, f), root)
                  for dp, _, fs in os.walk(root) for f in fs if f != "state.json")
    adb = Adb(args.serial)
    restore(adb, args.default, rels)
    if st and st.get("created"):
        remove_created(adb, st["created"])
    if st and st.get("shared_files"):
        in_use = set()
        for d in os.listdir(BACKUP):
            o = load_state(d) if d.isdigit() and d != str(args.default) else None
            in_use |= set((o or {}).get("shared_files", []))
        restore(adb, swap_ui.SHARED, [r for r in st["shared_files"] if r not in in_use])
    dev = adb.md5(ASSETS, rels)
    bad = [r for r in rels if dev.get(r) != md5_file(os.path.join(root, r))]
    reg = swap_ui.load_registry(BACKUP)
    old = reg.pop(str(args.default), [])
    if old:
        swap_ui.save_registry(BACKUP, reg)
        tmp = os.path.join(WORK, swap_ui.SHARED, "revert_tmp")
        shared = swap_ui.rebuild_ui(adb, set(list_device(adb)), lambda rel: backup(adb, swap_ui.SHARED, rel),
                                    os.path.join(WORK, swap_ui.SHARED), ASSETS, BACKUP, {p["atlas"] for p in old},
                                    out_dir=tmp)
        dev = adb.md5(ASSETS, sorted(shared))
        bad += [r for r, o in shared.items() if dev.get(r) != md5_file(o)]
        shutil.rmtree(tmp, ignore_errors=True)
    if st:
        os.remove(state_path(args.default))
    print(f"restored {len(rels)} files, md5 mismatches: {len(bad)}. Close MLBB fully and reopen it.")


def status(_args):
    if not os.path.isdir(BACKUP):
        print("no swaps")
        return
    reg = swap_ui.load_registry(BACKUP)
    for d in sorted(os.listdir(BACKUP)):
        if d.startswith("_"):
            continue
        st = load_state(d)
        ps = reg.get(d, [])
        nh, ns = sum(p["kind"] in ("tex", "auto") for p in ps), sum(p["kind"] == "sprite" for p in ps)
        head = (", head icon" if nh else "") + (f", {ns} skill icons" if ns else "")
        print(f"skin {d}: " + (f"showing {st['target']} ({len(st['files'])} files{head})" if st else "original"))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("apply")
    a.add_argument("target", type=int)
    a.add_argument("--serial", default=os.environ.get("SERIAL", "R5CR127LJ0F"))
    a.add_argument("--dry-run", action="store_true")
    a.add_argument("--build-only", action="store_true",
                   help="build swap_work/<Hero>_<Skin>/out/ without changing anything on the phone")
    a.add_argument("--no-audio", action="store_true")
    a.add_argument("--force", action="store_true", help="swap even if the default model is missing")
    a.add_argument("--onto", type=int, help="skin id whose files get replaced (default: the hero's default skin)")
    a.add_argument("--icon-set", help="skill icon set suffix to use, e.g. Skin01 (default: the model's skinNN); 'none' to skip")
    r = sub.add_parser("revert")
    r.add_argument("default", type=int)
    r.add_argument("--serial", default=os.environ.get("SERIAL", "R5CR127LJ0F"))
    sub.add_parser("status")
    args = ap.parse_args()
    {"apply": apply, "revert": revert, "status": status}[args.cmd](args)


if __name__ == "__main__":
    main()
