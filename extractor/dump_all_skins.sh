#!/bin/sh
# Re-dump CData_HeroCostume to all_skins.json. Needs a debug NeverLose build with the game in the lobby.
set -e
DIR=$(cd "$(dirname "$0")" && pwd)
DEV=${DEV:-R5CR127LJ0F}
D=/data/data/com.powersoft/app_data_anon/com.mobile.legends/0/files
TMP=$(mktemp -d)
: > "$TMP/all.ndjson"
for start in 0 450 900 1350 1800 2250; do
  sed "s/__START__/$start/; s/__COUNT__/450/" "$DIR/dump_all_skins.lua.tpl" > "$TMP/chunk.lua"
  adb -s "$DEV" push "$TMP/chunk.lua" /data/local/tmp/nl_run.lua >/dev/null
  adb -s "$DEV" shell "run-as com.powersoft sh -c 'rm -f $D/nl_run.out; cat /data/local/tmp/nl_run.lua > $D/nl_run.lua'"
  for i in $(seq 1 30); do sleep 2; adb -s "$DEV" shell "run-as com.powersoft ls $D/nl_run.out" >/dev/null 2>&1 && break; done
  sleep 1
  adb -s "$DEV" shell "run-as com.powersoft cat $D/nl_run.out" > "$TMP/chunk.out"
  tail -n +3 "$TMP/chunk.out" >> "$TMP/all.ndjson"; echo >> "$TMP/all.ndjson"
done
python3 - "$TMP/all.ndjson" "$DIR/all_skins.json" <<'PY'
import json, sys
rows = [json.loads(l) for l in open(sys.argv[1]) if l.strip().startswith("{")]
# Drop Magic Chess: Go Go entries (commanders: m_HeroSkinType 1, hero variants: m_Type 1) and
# the 52xxx / 63xxx non-skin rows (synergy buttons, weapon forms).
rows = [r for r in rows if not (r.get("m_HeroSkinType") == 1 or r.get("m_Type") == 1 or
        (len(str(r["m_ID"])) == 5 and str(r["m_ID"])[:2] in ("52", "63")) or
        r.get("m_HeroId") in (902, 903, 904) or  # lane minions
        r.get("m_HeroId", 0) >= 1000 or  # revamped / anniversary / special hero versions
        r["m_ID"] in (3901, 3941, 3951, 3961, 3971, 3981))]  # classic / 10-year hero forms
json.dump({"source": "CData_HeroCostume via GetLuaCDataMgr():GetAll", "count": len(rows), "skins": rows},
          open(sys.argv[2], "w"), ensure_ascii=False, indent=1)
print(sys.argv[2], len(rows), "skins")
PY
rm -rf "$TMP"
