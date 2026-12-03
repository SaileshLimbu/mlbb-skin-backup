# MLBB Skin Extractor

A local research toolkit for Mobile Legends: Bang Bang (MLBB) skin assets. It can:

- **browse** every skin the game knows about (portraits, quality, files on the phone),
- **pull** a skin's game files from an attached Android phone for inspection,
- **swap** a hero's *default* skin so it looks and sounds like another skin of the same hero
  (model, effects, sounds, portrait, head icon, skill icons) — on **your own phone only** —
  with automatic backups and one-click revert.

It works directly on the game files of the MLBB copy that runs inside the Powersoft/Mundo virtual
box on the phone. Nothing is uploaded anywhere.

---

## Contents

1. [Quick start](#1-quick-start)
2. [Moving this folder to another project](#2-moving-this-folder-to-another-project)
3. [Folder layout](#3-folder-layout)
4. [How MLBB stores skins (what we learned)](#4-how-mlbb-stores-skins-what-we-learned)
5. [The tools](#5-the-tools)
6. [How a swap works, step by step](#6-how-a-swap-works-step-by-step)
7. [Backups, state and revert](#7-backups-state-and-revert)
8. [What is verified on device](#8-what-is-verified-on-device)
9. [Known limits and things that do not work](#9-known-limits-and-things-that-do-not-work)
10. [Gotchas and lessons learned](#10-gotchas-and-lessons-learned)
11. [Troubleshooting](#11-troubleshooting)

---

## 1. Quick start

Requirements:

- macOS or Linux, Python 3.11+ (developed on 3.14), a C compiler (`cc`), `adb` on `PATH`.
- An Android phone over adb with MLBB installed **inside the Powersoft virtual box** and the game
  having downloaded the skins you care about (open them once in-game if unsure).
- Optional, only to refresh `all_skins.json`: a NeverLose **debug** build (provides the Lua runner).

Setup:

```sh
cd "MLBB Skin Extractor"
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
adb devices                       # note your serial
export SERIAL=<serial>            # used by swap_skin.py   (default R5CR127LJ0F)
export ADB_SERIAL=<serial>        # used by viewer/server.py (default R5CR127LJ0F)
```

Run the viewer (recommended way to use everything):

```sh
.venv/bin/python viewer/server.py         # http://127.0.0.1:8765  (PORT=... to change)
```

Or use the CLI directly:

```sh
.venv/bin/python swap_skin.py apply 1567 --dry-run   # show what would change (Gusion -> K')
.venv/bin/python swap_skin.py apply 1567             # do it, then fully close and reopen MLBB
.venv/bin/python swap_skin.py status                 # what is swapped right now
.venv/bin/python swap_skin.py revert 1561            # restore Gusion's default skin files
```

Skin ids come from `all_skins.json` (field `m_ID`); the viewer shows them as `#1567`.

---

## 2. Moving this folder to another project

The folder is self-contained: no script imports anything outside it. To move it:

1. Copy the folder, **excluding** these (they are machine-specific or regenerable):
   - `.venv/` — virtualenvs contain absolute paths and break when moved. Recreate with
     `python3 -m venv .venv && .venv/bin/pip install -r requirements.txt`.
   - `__pycache__/`, `viewer/__pycache__/`, `.build/` (compiled `wwise_crack`, rebuilt on demand).
   - `.cache/` (viewer download cache, rebuilt on demand).
2. Decide what to do with the **data** folders (all optional, large):
   - `images/` (~300 MB) — extracted skin portraits used by the viewer. Keep, or let the viewer
     re-extract them on Pull.
   - `skins/` (~360 MB) — files you pulled for study. Keep or drop.
   - `swap_work/` (~180 MB) — per-swap scratch output. Safe to drop.
   - `swap_backup/` — **original game files** for every swap that is or was active. Do **not**
     drop it while any swap is still applied on the phone (see `swap_skin.py status`), or you lose
     the ability to revert.
3. Keep `all_skins.json`, `heroes.json`, `wwise_words.txt` and all `.py` / `.c` / `.sh` / `.tpl` files.

External things it still depends on:

| Dependency | Used by | Notes |
|---|---|---|
| Phone over adb | everything that touches the game | serial via `SERIAL` / `ADB_SERIAL` |
| Powersoft virtual-box asset path | `swap_skin.py`, `viewer/server.py` (`ASSETS` constant) | `/storage/emulated/0/Android/obb/com.powersoft/scopedStorage/com.mobile.legends/Android/data/com.mobile.legends/files/dragon2017/assets` — change `ASSETS` (and `DEV_BACKUP`) to target a different install, e.g. the phone's own `/sdcard/Android/data/com.mobile.legends/files/dragon2017/assets` |
| NeverLose debug build (Lua runner) | `dump_all_skins.sh` only | writes `nl_run.lua` into the guest files dir via `run-as com.powersoft` and reads `nl_run.out`; refuses to run during a match. A known-good copy is saved in `neverlose_debug_build/` (private: contains the app and its keys) |

---

## 3. Folder layout

```
MLBB Skin Extractor/
  README.md               this file
  requirements.txt        pinned Python deps (UnityPy 1.25.4, Pillow, etcpak, astc_encoder_py, ...)

  all_skins.json          every costume row from the game (CData_HeroCostume), 1269 skins
  heroes.json             hero id -> display name ("56": "Gusion")
  dump_all_skins.sh       re-dumps all_skins.json from the running game (Lua runner)
  dump_all_skins.lua.tpl  the Lua that dump_all_skins.sh runs in chunks

  swap_skin.py            main tool: apply / revert / status of a default-skin swap
  swap_bundle.py          rewrites one Unity AssetBundle so it loads under another name
  swap_bank.py            rewrites one Wwise sound bank to answer another skin's events
  swap_ui.py              portrait, head icon and skill-icon painting (shared atlases)
  gameres_alt.py          parser for the game's per-skin swap table (GameResAlternative)
  wwise_crack.c           recovers Wwise event names from their hashes (gap filler)
  wwise_words.txt         word list used by wwise_crack

  viewer/server.py        local web server: browse, Pull, Use as default, Revert
  viewer/index.html       the page

  images/<Hero>/<id>_<name>.png       portraits (viewer)
  skins/<Hero>/<id>_<model>_<name>/   pulled game files (raw/ mirrors dragon2017/assets)
  swap_work/<Hero>_<Skin>[_on_<Base>]/ one folder per swap (src/, out/, event_names.txt, id lists)
  swap_work/_shared/                  downloaded sources: skill/head atlases, game table
  swap_backup/<default_id>/           original files of a hero's default skin + state.json
  swap_backup/_shared/                originals of shared atlases + heads.json (paint registry)
  previews/                           ad-hoc renders (empty by default)
  neverlose_debug_build/              saved NeverLose 4.1.0 debug APK + guest modules (Lua runner), see its README
  .cache/                             viewer caches (portraits, skill-icon atlases)
  .build/                             compiled wwise_crack
```

`swap_work/<Hero>_<Skin>/out/` mirrors `dragon2017/assets/` exactly
(`Art/android/...`, `Audio/android/...`, `UI/android/...`, `AstcInPack/UI/android/...`) and holds
every file that swap pushed, including the painted shared atlases.

---

## 4. How MLBB stores skins (what we learned)

### 4.1 Where the files are

- The game running inside NeverLose (Powersoft/Mundo virtual box) reads
  `/storage/emulated/0/Android/obb/com.powersoft/scopedStorage/com.mobile.legends/Android/data/com.mobile.legends/files/dragon2017/assets`
  (~112k files). This is the one all tools use.
- The phone's own MLBB install is `/sdcard/Android/data/com.mobile.legends/files/dragon2017/assets`.
  It is a separate copy with its own downloads.
- Main asset folders: `Art/android/<letter>/` (models, effects; one folder per first letter, plus
  numbered ones like `111/`), `Audio/android/` (Wwise banks), `UI/android/` (atlases, portraits),
  `AstcInPack/` (ASTC copies of some base UI/Art), `Document/android/` (data tables), `TextAsset/`.
- `zzp1_<dir>/` and `zzp2_<dir>/` hold lower-quality variants of the same bundles
  (`zzp1_nextwarrior_beidong.unity3d`).
- Skins are downloaded on demand. A skin's files may be missing until you open/preview it in-game.
- **Many heroes' default resources are not separate files at all**: they ship inside the combined
  in-pack bundle `Art/android/ArtResource.unity3d` (~1636 prefabs; a `VeryHighInPack/` copy exists
  too), e.g. `assets/art/prefabs/effect/hero/85_diyasi/85_nextdiyasi_attack_1.prefab` and
  `assets/art/prefabs/hero/85_diyasi/hero_diyasi_skin.prefab`. When the game updates one of them it
  downloads a separate override file with the same name (e.g. `Art/android/111/85_nextdiyasi_attack_4.unity3d`).
  A swap does the same: it creates override files for pack-only defaults (see section 6).
- On high quality the game uses the `_high_add` model; the plain `hero_<hero>_skin.unity3d` may
  only exist inside the pack.

### 4.2 Bundles

- Every `.unity3d` is a UnityFS AssetBundle (Unity 2019.4.33f1). Inside: an internal file named
  `CAB-<32 hex>` (+ `.resS` stream data), an `AssetBundle` object with `m_Name`,
  `m_AssetBundleName`, `m_Container` (prefab path) and `m_Dependencies`.
- The game loads a bundle by file name, then the prefab by container path. Renaming the file is
  not enough; the internal names must match too (see `swap_bundle.py`).
- Cross-bundle references use CAB names. Shared dependencies seen:
  `cab-f2f4…` = `Art/android/ShaderVariants.unity3d`, `cab-7b2a…` = `Art/android/BaseDepend.unity3d`,
  `cab-5f26…` = `Art/android/s/ShaderVariants_add.unity3d` (add-on shaders), and a hero's base
  model bundle (e.g. `h/hero_warrior.unity3d`).
- Naming: model `h/hero_<hero>_skin.unity3d` (default) vs `h/hero_<hero>_skinNN_add.unity3d`,
  with `_high_add` / `_shadow_high_add` variants. Effects are usually `<name>_skinNN_add`, but not
  always (Gusion K' uses `nextnext_Gusion_*_skin06_add` for the default's `next_Gusion_*`).
- Effect prefabs carry a `ParticleSysMgr` component whose `m_strName` must equal the bundle stem
  the game asked for, or the effect silently never renders.

### 4.3 Data tables

- **`CData_HeroCostume`** (dumped to `all_skins.json`): one row per skin. Useful fields:
  `m_ID`, `m_HeroId`, `m_mName`, `m_Prefabs` (model), `m_Effect` (lobby showcase list),
  `m_SmallMap` (portrait bundle, `Hero281_add`), `m_Head` (`Atlas_Hero_Head/HeroHead028`),
  `m_ShowSound` / `m_ShowVoice`. A hero's **default skin** is the row whose `m_Prefabs` has no
  `_skinNN`. In Lua the rows are C# userdata; there are no hidden extra fields.
- **`GameResAlternative`** (`Document/android/GameResAlternative.unity3d`) — the key discovery.
  One TextAsset per skin (`GameResAlternative<skinId>`) listing exactly what the game loads
  instead of the default when that skin is used:
  - effect bundles: `next_Gusion_attack1 -> nextnext_Gusion_attack1_skin06_add`
  - skill icons as `Atlas/Sprite`: `Atlas_SkillIconAdd13_add/S5610 -> Atlas_SkinSkill_add/S5610_Skin01`
  - sound events: `Play_1561_atk01 -> Play_1567_atk_01` (names can differ, and can even be
    crossed, e.g. K' swaps `ReleaseSkill` and `ReleaseSkill02`)
  - misc: `jianglin_end -> landing_effect_1289_1_add`

  2010 skins, 50 399 rows, 152 skins with custom skill icons. The game only loads it in battle
  (`LoadFightRes`), so lobby Lua lookups (`UIDataUtil.GetSkillIconFile`) return the default; read
  the file directly with `gameres_alt.py` instead.
- **`CData_BattlebuttonSkin`** (C#-side): battle **button skins** (HUD frames, joystick, effects),
  e.g. id `68002` for Alpha 1289 using atlas `Altas_ButtonSkin_Warrior_Skin08_add`. Which button
  skin is shown comes from the server (`iButtonSkin`), so it cannot be swapped with files.

### 4.4 Sound (Wwise)

- Banks: `Audio/android/{sfx,vo,show,show_vo}_<skinId>.2021.bnk` (also legacy `.bnk` and
  language variants `vo_<id>_m_id.2021.bnk`). Chunks `BKHD`, `DIDX`, `DATA`, `HIRC`.
- Every id is FNV-1 32-bit of the lower-cased name: the bank id is `fnv("sfx_1281")`, events are
  `fnv("play_1281_Skill01_Hit")`. Events are HIRC objects of type 4.
- To make bank B answer skin A's events: set B's BKHD bank id to `fnv(A's bank name)` and rewrite
  each needed event id to `fnv(A's event name)`. The audio data stays untouched.

### 4.5 UI

- **Portrait** (`m_SmallMap`): one bundle per skin, `UI/android/Hero<NNN>_add.unity3d`, a prefab.
  Swapped like any bundle.
- **Head icon** (`m_Head`): the default skin's head is a 128×128 `Texture2D` named
  `HeroHead<hero>` inside the **shared** `Atlas_Hero_Head` (square ETC in `UI/android`, round ASTC
  in `AstcInPack/UI/android`). Skin heads are sprites in packed atlases like
  `Atlas_SkinHeadIcon10_add`.
- **Skill icons**: packed NGUI atlases (a `_main` colour texture + `_mask` alpha texture + a sprite
  list) shared by several heroes. Defaults are `S<hero><skill><variant>` (Gusion `S5610`–`S5640`
  in `Atlas_SkillIconAdd13_add`) and buff icons `B…` (`B564000` in `Atlas_SkillIcon`). Skin
  icons live in `Atlas_SkillIcon*` **and** `Atlas_SkinSkill*` atlases, named
  `<base>_SkinNN[_Special]`. The `SkinNN` suffix is **not** the model's skin number
  (K' model `skin06`, icons `_Skin01`); only the game table says which set a skin uses.
- **Button skins**: `UI/android/Altas_ButtonSkin_<Hero>_SkinNN_add.unity3d` (server-driven, see 4.3).

---

## 5. The tools

### `swap_skin.py` — the swap

```
swap_skin.py apply <target_skin_id> [--onto <base_skin_id>] [--serial S] [--dry-run] [--no-audio]
                     [--force] [--icon-set SkinNN|none]
swap_skin.py revert <base_skin_id> [--serial S]
swap_skin.py status
```

- `apply` makes a **base skin** of the same hero show the target. The base is the hero's default
  skin unless `--onto <skin id>` names another one (e.g. a skin you own:
  `apply 1567 --onto 1568` = Cosmic Gleam shows K'). Always takes a fresh copy of the game table
  and file list from the phone.
- With a non-default base, the rows of both skins are merged: for every resource `r`, the base
  loads `base_rows.get(r, r)` and gets the target's `target_rows.get(r, r)`. Resources the target
  customises but the base takes from the default skin are **skipped** (changing them would change
  the default skin too); the count is printed. Model, banks (`{kind}_{base}`), portrait and head
  icon are the base's own files.
- `revert <id>` takes the base skin id (the default skin's id when `--onto` was not used).
- `--dry-run` prints every pair, bank, portrait and icon paint without changing anything.
- `--force` swaps even when the default model bundle is not on the phone (would mix models).
- The lobby is always part of a swap:
  - showcase pieces (`cityaction` bundles) are paired by name like other bundles;
  - the lobby **stage** (`m_SceneChange`, the background scene, e.g. Raiko's
    `heroshow_63aspirants_add` onto Selena's `heroshow_ip03_add`) is swapped;
  - the base skin's own showcase pieces (`m_Effect`) that the target does not replace are hidden
    (root object set inactive).

  Stage files are **shared** by several heroes' skins (the output lists them); they are backed up
  under `swap_backup/_shared/`, recorded as `shared_files` and restored on revert when no other
  active swap uses them.
- `--icon-set SkinNN` overrides the game table and paints that `<base>_SkinNN` set;
  `--icon-set none` leaves skill icons alone. Normally leave it out.
- Output folder: `swap_work/<Hero>_<Skin>/`.

### `swap_bundle.py` — one bundle

`swap_bundle.py <src.unity3d> <dst_stem> <out_dir> [ref.unity3d]`. Rewrites `AssetBundle.m_Name`
and `m_AssetBundleName`, the container path (copied exactly from `ref`, the original default
bundle, when given), the root GameObject name, every `archive:/CAB-…` path (all object types,
including `Cubemap`), any MonoBehaviour string equal to the source stem (`ParticleSysMgr.m_strName`),
and gives the bundle a **new unique CAB** (`md5(dst name | src stem)`) so the original source
bundle can still be loaded at the same time (e.g. an enemy using that skin). `m_Dependencies` is
kept so the source skin's shader bundles still load. Saved with `packer="original"`.

### `swap_bank.py` — one sound bank

`swap_bank(src, dst_bank_name, out, pairs)` where `pairs = [(default event name, target event name)]`.
Sets the BKHD bank id and rewrites matching event ids; refuses id collisions.

### `swap_ui.py` — portrait, head icon, skill icons

- `portrait_pairs()` pairs `m_SmallMap` bundles folder by folder (`UI/android`, `AstcInPack/UI/android`).
- `head_entry()` / table icon rows produce **paints**: `{kind: tex|sprite, atlas, name, src_atlas, src}`.
- `rebuild_ui()` rebuilds each touched shared atlas **from its original** plus every registered
  paint of every hero, re-encodes the textures in their original format (ETC_RGB4 / ASTC via
  `etcpak` / `astc_encoder_py`), saves and pushes it. Re-encode drift on untouched sprites is
  below 1/255.

### `gameres_alt.py` — the game's swap table

`gameres_alt.load(bundle) -> {skinId: {default name: target name}}`. CLI:
`gameres_alt.py <GameResAlternative.unity3d> [skinId ...]` prints rows. Format: header
`$mulonggame_table_1\0`, `'0'`, u32 rows, u32 cols (3), then rows of
(7-bit-length string, u32 skin id, string).

### `wwise_crack.c` — event names from hashes

Only fills events the game table does not list. Meet-in-the-middle over `wwise_words.txt`: forward
hashes of 9 prefixes (`play_<D>_`, `stop_<D>_`, `play_vo_<D>_`, …) + up to 3 tokens (~55M
entries), backward FNV inversion by up to 2 tokens from each default event id, and a hit only
counts if the same name with the target id exists in the target's banks. Compiled to
`.build/wwise_crack` automatically; ~70 s per skin pair, cached as `event_names.txt`.

### `viewer/` — the web UI

`viewer/server.py` serves `index.html` and these endpoints:

| Endpoint | Does |
|---|---|
| `GET /api/skins` | all skins with portrait, pull state, default id, what the default currently shows, job status |
| `POST /api/pull/<id>` | copies the skin's files from the phone to `skins/<Hero>/…/raw/` (model token + `skinNN`, `m_Effect`, sound banks, head atlas, portrait, the hero's skill-icon atlases, AstcInPack twins) and extracts a missing portrait |
| `POST /api/swap/<id>` | runs `swap_skin.py apply` in the background (body: `onto`, `force`, `icon_set`) |
| `POST /api/revert/<id>` | runs `swap_skin.py revert` for that skin if it is a swapped base, else for the hero default |
| `GET /api/iconsets/<id>` | the hero's skin icon sets with previews (for the manual override picker) |
| `POST /api/refresh` | re-lists the phone's files |

Only one swap/revert runs at a time. The page shows a swaps panel (one row per swapped base skin)
with live progress and logs, per-card **Apply / Re-apply / Revert**, an Apply dialog (**Show on**:
the base skin, default preselected; icon set: **Auto** = game table, or a manual set / default
icons) and toasts. Cards show "shows #T" on a swapped base and "On #B" on a target.

### `dump_all_skins.sh` — refresh `all_skins.json`

Needs the NeverLose debug build and the game in the **lobby**. Runs
`dump_all_skins.lua.tpl` in chunks of 450 rows through the Lua runner and filters out Magic Chess
commanders, minions and special hero versions.

---

## 6. How a swap works, step by step

`swap_skin.py apply <T>`:

1. Look up target `T` in `all_skins.json`, find the hero's default (prefab without `_skinNN`). The
   base `D` is that default, or the `--onto` skin.
2. List the phone's `Art/android`, `Audio/android`, `UI/android`, `AstcInPack/UI/android`.
3. Pull `Document/android/GameResAlternative.unity3d` and read `T`'s rows.
4. **Bundles**: pairs from the table (`default name -> target name`, also `zzp1_` / `zzp2_`
   copies), plus name-rule pairs for whatever the table does not cover (mainly the model:
   `hero_X_skinNN_add -> hero_X_skin`). Name-rule pairs must belong to the hero (hero folder in the
   prefab path or the hero's internal/display name as a whole `_`-segment), which drops look-alikes
   such as `mechwarrior` for `warrior`. Stops if the default model is missing (unless `--force`).
5. **Banks**: `{kind}_{T}<suffix>` -> `{kind}_{D}<suffix>` for `sfx`, `vo`, `show`, `show_vo`,
   only when both sides have the same suffix (`.2021.bnk`, `_m_id.2021.bnk`, …).
6. **Portrait** pairs, **head icon** paint, **skill icon** paints from the table.
7. Back up every default file about to be replaced (once, never overwritten). Defaults that only
   exist inside `ArtResource.unity3d` get a **new override file** next to the target's file, with
   the pack's container path; these are listed as `created` in `state.json` and deleted on revert.
8. Rebuild bundles (`swap_bundle`) and banks (`swap_bank`, table event pairs + cracked names).
9. Restore files a previous swap of the same default touched but this one does not.
10. Push everything, update the paint registry, rebuild and push the touched shared atlases into
    the same `out/`, md5-check every pushed file on the phone, write `state.json`.
11. You fully close MLBB and reopen it (Unity caches loaded bundles).

---

## 7. Backups, state and revert

- `swap_backup/<D>/<rel path>`: first-seen original of every file of base skin `D` a swap replaced,
  plus a copy on the phone in `nl_swap_backup/<D>/`. `D` is the base skin id (default or `--onto`).
- `swap_backup/<D>/state.json`: `{default, target, files, head, skill_icons}` of the active swap.
- `swap_backup/_shared/<rel path>`: originals of shared atlases (`Atlas_Hero_Head`,
  `Atlas_SkillIcon*`, …); phone copy in `nl_swap_backup/_shared/`.
- `swap_backup/_shared/heads.json`: paint registry `{default_id: [paint, …]}`. Shared atlases are
  always rebuilt from the original + every hero's paints, so several heroes' swaps coexist and a
  revert only removes that hero's icons.
- `revert <D>` pushes every backed-up file of `D`, removes `D`'s paints and rebuilds the shared
  atlases (pushing the original when nothing is painted any more), md5-checks, deletes `state.json`.

**Caveat:** a backup is "whatever was on the phone the first time". If something else had already
modified those files (e.g. the NeverLose app's Skins feature), that is what gets restored.

---

## 8. What is verified on device

| Swap | Result |
|---|---|
| Alpha 1281 ← Revenant of Roses 1289 | model, effects, sound confirmed in-game; logcat clean |
| Akai 1091 ← Kung Fu Panda 1098 | model, effects, sound, head icon, custom skill icons confirmed in-game; logcat clean |
| Gusion 1561 ← K' 1567 (`Skin01` icons) | K' skill buttons confirmed in-game; logcat clean |

The table-driven pipeline (section 6) was dry-run checked against all three: it reproduces the
Kung Fu Panda icons exactly and adds the icons the earlier name rules missed (K' `B564000`,
Alpha `S2810`–`S2840`). Run `swap_skin.py status` for what is applied right now.

---

## 9. Known limits and things that do not work

- **Battle button skins** (HUD frames/joystick, `Altas_ButtonSkin_*`) are server-driven
  (`iButtonSkin`); file swaps cannot enable them. Painting them into the default HUD atlas would
  change every hero and would not bring their effects. Not done on purpose.
- **Lobby showcase**: the target's showcase plays only through the pieces the base skin's config
  asks for (plus the swapped stage); extra pieces or `m_SceneAnim` the base never requests are not used.
- **Extras only the target has** (taunts, transform effects, second-stage effects with no default
  counterpart) are never loaded by the game for the default skin.
- **Sound**: events the table does not list and the cracker cannot name stay silent.
- **Missing downloads**: if a base model exists neither as a file nor inside `ArtResource`, the
  swap stops (or is partial with `--force`).
- **Pack overrides are less tested**: created override files rely on the game preferring a
  downloaded file over the in-pack copy (how its own updates work). Verified on device for
  separate files; check in-game after swapping a hero whose defaults live in the pack.
- **Game updates** can overwrite swapped files and change atlases/CABs/tables. Re-apply after an
  update; old `swap_work` output must not be reused across game builds.
- **NeverLose app Skins feature** keeps its own factory backups (`.nl_skin_factory`, an older
  snapshot) and its **Restore Defaults** overwrites the same files. Do not mix the two systems on
  one hero; use this tool's Revert.
- **Only the Powersoft copy** of the game is targeted (see `ASSETS`).

---

## 10. Gotchas and lessons learned

- Renaming a bundle is not enough: container path, `m_Name`, root object name and CAB must match.
- Rewrite CAB references in **every** object type (a missed `Cubemap` caused
  "Could not open file archive:/CAB-….resS" errors and black reflections).
- `ParticleSysMgr.m_strName` must match the requested bundle stem or effects silently vanish.
- Keep the source skin's `m_Dependencies` (its add-on shader bundle).
- `adb shell` inside a `while read` loop eats stdin — use `adb shell -n` or `</dev/null`.
- Pair banks by identical suffix; legacy `sfx_<id>.bnk` files exist next to `.2021.bnk`.
- Effect files may use the hero's display name (`Gusion`) while the model uses the internal one
  (`Gusin`); some skins use a different effect family (`nextnext_` vs `next_`).
- Skill-icon set suffixes do not follow the model's skin number; trust the game table.
- Lobby Lua lookups for skin resources (`UIDataUtil.GetSkillIconFile`,
  `GetDisplayHeroSkillIcon`) return defaults because the table is battle-only; read the file.
- The Lua runner refuses to run during a match (`status -4 / in battle`).
- A third-party pack's full atlas is usually from an older game build; copying it whole drops
  sprites the current build added. Paint individual sprites instead.

---

## 11. Troubleshooting

| Symptom | Check |
|---|---|
| Nothing changed in game | Fully close MLBB (not background) and reopen; `swap_skin.py status`; md5 mismatches in the apply output |
| Effects invisible | Re-apply (older output may predate the `m_strName` fix); check `adb logcat` for `CAB-` / `.resS` errors |
| Pink / missing materials | A shader dependency bundle is missing; `adb logcat` for shader errors |
| "default model bundle(s) not on device" | Preview the default skin in-game so it downloads, then re-apply |
| Sounds silent | Expected for events neither the table nor the cracker covers; see the apply output counts |
| Icons wrong after swapping several heroes | Re-apply one of them; shared atlases are rebuilt from the registry |
| Viewer shows "running" forever | `viewer/server.py` log; only one swap at a time; a failed adb call ends the job as an error |
| Need to start over for a hero | `swap_skin.py revert <default_id>` |

Useful logcat filter while testing:

```sh
adb logcat -d -v time | grep -E 'Unity' | grep -iE 'CAB-|resS|could not|failed|shader|missing'
```
