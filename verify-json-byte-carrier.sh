#!/usr/bin/env bash
# verify-json-byte-carrier.sh — apply the JSON byte-carrier patch to an h3mtxt
# source tree, build it, and MEASURE the two contract properties:
#
#   1. every JSON document the patched reader emits is STRICT valid UTF-8
#      (python3 bytes.decode('utf-8') — no UnicodeDecodeError);
#   2. h3m -> json -> h3m is byte-for-byte identical at the GZIP PAYLOAD level
#      (the container header's mtime/XFL/OS differ per run, so the whole file
#      never compares equal — decompress first);
#   3. `-h` prints the \udcNN contract paragraph.
#
# Control: the same maps through an UNPATCHED binary, so "the patch is what
# changed the answer" is measured rather than assumed.
#
# Everything it writes lands under --work (a scratch directory, NOT the source
# tree); the source tree named by --src is only READ and copied.
#
# Usage:
#   ./verify-json-byte-carrier.sh \
#     --src /path/to/mapgen-research/h3mtxt-src \
#     --maps /path/to/maps-dir \
#     --work /path/to/scratch \
#     [--patch roe-i18n/patches/h3mtxt-json-byte-carrier.patch] \
#     [--limit 40] [--control-binary /path/to/unpatched/h3mtxt] [--jobs 16]
#
# Exit: 0 when every measured property holds, 1 otherwise.
set -uo pipefail

here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
patch_file="$here/patches/h3mtxt-json-byte-carrier.patch"
src=""; maps=""; work=""; control=""; limit=40; jobs=16

while [ $# -gt 0 ]; do
  case "$1" in
    --src) src=$2; shift 2;;
    --maps) maps=$2; shift 2;;
    --work) work=$2; shift 2;;
    --patch) patch_file=$2; shift 2;;
    --control-binary) control=$2; shift 2;;
    --limit) limit=$2; shift 2;;
    --jobs) jobs=$2; shift 2;;
    -h|--help) sed -n '2,30p' "${BASH_SOURCE[0]}"; exit 0;;
    *) echo "verify: unknown argument: $1" >&2; exit 2;;
  esac
done

for need in src maps work; do
  eval "v=\$$need"
  if [ -z "$v" ]; then echo "verify: --$need is required" >&2; exit 2; fi
done
if [ ! -d "$src" ]; then echo "verify: --src is not a directory: $src" >&2; exit 2; fi
if [ ! -d "$maps" ]; then echo "verify: --maps is not a directory: $maps" >&2; exit 2; fi
if [ ! -f "$patch_file" ]; then echo "verify: no such patch: $patch_file" >&2; exit 2; fi

mkdir -p "$work" || exit 2
tree="$work/h3mtxt-src"
rm -rf "$tree"
cp -a "$src" "$tree" || { echo "verify: cannot copy $src" >&2; exit 2; }

# --- apply the patch -------------------------------------------------------
apply_out="$work/patch-apply.log"
( cd "$tree" && git apply --verbose "$patch_file" ) >"$apply_out" 2>&1
if [ $? -ne 0 ]; then
  echo "verify: PATCH DID NOT APPLY — see $apply_out" >&2
  tail -20 "$apply_out" >&2
  exit 1
fi

# --- configure + build -----------------------------------------------------
build_dir="$work/build"
t0=$(date +%s)
if ! cmake -S "$tree" -B "$build_dir" -DCMAKE_BUILD_TYPE=Release >"$work/configure.log" 2>&1; then
  echo "verify: cmake configure FAILED — see $work/configure.log" >&2
  tail -20 "$work/configure.log" >&2
  exit 1
fi
if ! cmake --build "$build_dir" -j "$jobs" >"$work/build.log" 2>&1; then
  echo "verify: build FAILED — see $work/build.log" >&2
  tail -30 "$work/build.log" >&2
  exit 1
fi
build_secs=$(( $(date +%s) - t0 ))
patched="$build_dir/src/h3mtxt/h3mtxt"
if [ ! -x "$patched" ]; then echo "verify: built binary missing at $patched" >&2; exit 1; fi

echo "# build_seconds=$build_secs binary=$patched"

# --- the -h contract paragraph --------------------------------------------
help_out="$work/help.txt"
"$patched" -h >"$help_out" 2>&1
if grep -q 'udcNN' "$help_out" && grep -q 'surrogateescape' "$help_out"; then
  help_ok=yes
else
  help_ok=no
fi
echo "# help_contract_paragraph=$help_ok"

# --- per-map measurement ---------------------------------------------------
# One python pass does all three readings on the raw bytes: strict UTF-8
# legality of the JSON, the payload identity of the round trip, and the count
# of carrier escapes actually written.
measure=$(cat <<'PY'
import gzip, json, re, sys

def payload(path):
    with open(path, 'rb') as f:
        b = f.read()
    if b[:2] == b'\x1f\x8b':
        return gzip.decompress(b)
    return b

src, js, rt = sys.argv[1:4]
try:
    orig = payload(src)
except Exception as e:
    print("payload_error=%s" % e.replace('\t', ' '))
    sys.exit(0)
try:
    rt_payload = payload(rt)
except Exception as e:
    print("rt_payload_error=%s" % e.replace('\t', ' '))
    sys.exit(0)
raw = open(js, 'rb').read()
try:
    raw.decode('utf-8')
    utf8 = 'ok'
except UnicodeDecodeError as e:
    utf8 = 'INVALID:%s' % e
try:
    json.loads(raw.decode('utf-8'))
    parsable = 'ok'
except json.JSONDecodeError as e:
    parsable = 'no-comments:%s' % str(e)[:60].replace('\t', ' ')
escapes = len(re.findall(rb'\\udc[0-9A-Fa-f]{2}', raw))
high = sum(1 for c in raw if c >= 0x80)
print("utf8=%s\tidentical=%s\tudc=%d\thigh=%d\tjson=%s" % (
    utf8, 'yes' if orig == rt_payload else 'NO', escapes, high, parsable))
PY
)

results="$work/results.tsv"
: >"$results"
n=0; bad_utf8=0; bad_rt=0; with_carrier=0
while IFS= read -r m; do
  n=$((n + 1))
  base=$(basename "$m")
  js="$work/json/$base.json"; rt="$work/rt/$base"
  mkdir -p "$work/json" "$work/rt"
  if ! "$patched" "$m" "$js" >"$work/read.err" 2>&1; then
    printf '%s\tread_failed\t%s\n' "$base" "$(tail -1 "$work/read.err")" >>"$results"
    continue
  fi
  if ! "$patched" "$js" "$rt" >"$work/write.err" 2>&1; then
    printf '%s\twrite_failed\t%s\n' "$base" "$(tail -1 "$work/write.err")" >>"$results"
    continue
  fi
  read -r line < <(python3 -c "$measure" "$m" "$js" "$rt")
  printf '%s\t%s\n' "$base" "$line" >>"$results"
  # The per-map JSON is 5–20 MB and the round-tripped map is another copy: the
  # numbers just taken are the artifact, these two files are not. Keeping them
  # makes a 40-map run eat ~800 MB of the session's scratch space.
  rm -f "$js" "$rt"
  case "$line" in *"utf8=ok"*) ;; *) bad_utf8=$((bad_utf8 + 1));; esac
  case "$line" in *"identical=yes"*) ;; *) bad_rt=$((bad_rt + 1));; esac
  case "$line" in *"udc=0"*) ;; *) with_carrier=$((with_carrier + 1));; esac
done < <(find "$maps" -maxdepth 1 -type f -iname '*.h3m' | sort | head -"$limit")

echo "# maps=$n strict_utf8_failures=$bad_utf8 payload_roundtrip_failures=$bad_rt maps_with_carrier_escapes=$with_carrier"
echo "# results_tsv=$results"

# --- control: the same maps through an UNPATCHED binary -------------------
if [ -n "$control" ] && [ -x "$control" ]; then
  ctrl_json="$work/control-json"; mkdir -p "$ctrl_json"
  c_n=0; c_bad=0
  while IFS= read -r m; do
    base=$(basename "$m")
    "$control" "$m" "$ctrl_json/$base.json" >/dev/null 2>&1 || continue
    c_n=$((c_n + 1))
    python3 - "$ctrl_json/$base.json" <<'PY' || c_bad=$((c_bad + 1))
import sys
try:
    open(sys.argv[1], 'rb').read().decode('utf-8')
except UnicodeDecodeError:
    sys.exit(1)
PY
    rm -f "$ctrl_json/$base.json"
  done < <(find "$maps" -maxdepth 1 -type f -iname '*.h3m' | sort | head -"$limit")
  echo "# control_binary=$control control_maps=$c_n control_strict_utf8_failures=$c_bad"
else
  echo "# control_binary=(none supplied)"
fi

# --- verdict ---------------------------------------------------------------
status=0
[ "$help_ok" = yes ] || { echo "verify: FAIL — -h lost the \\udcNN contract paragraph" >&2; status=1; }
[ "$bad_utf8" -eq 0 ] || { echo "verify: FAIL — $bad_utf8 document(s) are not strict UTF-8" >&2; status=1; }
[ "$bad_rt" -eq 0 ] || { echo "verify: FAIL — $bad_rt round trip(s) are not byte-identical" >&2; status=1; }
[ "$with_carrier" -gt 0 ] || { echo "verify: FAIL — no map produced a carrier escape; the reading proves nothing" >&2; status=1; }
[ "$n" -gt 0 ] || { echo "verify: FAIL — no .h3m was measured" >&2; status=1; }
if [ "$status" -eq 0 ]; then echo "# VERDICT PASS"; else echo "# VERDICT FAIL"; fi
exit "$status"
