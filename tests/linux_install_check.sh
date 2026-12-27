#!/bin/sh
# End-to-end check of scripts/install.sh for a throwaway Linux container, as a user without root.
# It installs into $HOME: do not run it on your own machine.
# Usage: linux_install_check.sh <source checkout>
set -eu
src=$1
own="$HOME/.local/share/archivebench"
system_ffmpeg=$(command -v ffmpeg || true)
fail() { echo "FAIL: $*" >&2; exit 1; }
# json <python expression over the document d>: assert it on the JSON read from stdin.
json() { uv run --no-project --python 3.15 python -I -c "import json,sys; d=json.load(sys.stdin); print(json.dumps(d)[:2000]); assert $1"; }

echo "== --check-only reports the gaps and changes nothing"
before=$(find "$HOME" | sort)
if sh "$src/scripts/install.sh" --check-only; then fail "check-only passed on a clean machine"; fi
[ "$before" = "$(find "$HOME" | sort)" ] || fail "check-only changed files"

echo "== A removed or altered download, and an unknown processor, stop the installer cleanly"
variant() { # <sed expression> <expected message>
  sed "$1" "$src/scripts/install.sh" >/tmp/variant.sh
  if sh /tmp/variant.sh --source "$src" >/tmp/variant.log 2>&1; then fail "installed anyway: $1"; fi
  grep "$2" /tmp/variant.log || { cat /tmp/variant.log; fail "no clear message: $1"; }
  [ -z "$(ls -A "$own" 2>/dev/null)" ] || fail "left files behind: $1"
}
variant 's/autobuild-2026/removed-2026/' 'may have been removed'
variant 's/sha=[0-9a-f]*/sha=0000/' 'does not match its SHA-256'
variant 's/$(uname -m)/riscv64/' 'No FFmpeg build is available for this processor (riscv64)'

echo "== Install"
sh "$src/scripts/install.sh" --source "$src"
[ "$(ls "$own")" = ffmpeg ] || fail "download leftovers in $own"
[ "$(command -v ffmpeg || true)" = "$system_ffmpeg" ] || fail "the user's own ffmpeg command changed"

echo "== A second run downloads no FFmpeg"
sh "$src/scripts/install.sh" --source "$src" >/tmp/again.log 2>&1 || { cat /tmp/again.log; fail "second run"; }
if grep Downloading.one /tmp/again.log; then fail "FFmpeg downloaded twice"; fi

echo "== Use it from a new login shell"
exec env -i HOME="$HOME" USER="${USER:-tester}" src="$src" bash -l <<'NEW'
set -euo pipefail
eval "$(sed -n '/^fail()/p;/^json()/p' "$src/tests/linux_install_check.sh")"
archivebench --json doctor | json 'd["tools"]["ffmpeg"]["path"].startswith(__import__("os").environ["HOME"]) and {"libx264","libx265","libsvtav1"} <= set(d["configured"])'
mkdir -p ~/work/originals; cd ~/work
~/.local/share/archivebench/ffmpeg/bin/ffmpeg -v error -f lavfi -i testsrc2=size=320x180:rate=24 -t 6 \
  -c:v libx264 -crf 1 -pix_fmt yuv420p "originals/clip é.mp4"
archivebench --json bench originals --depth scout --encoder libx265 --encoder libsvtav1 --sample-seconds 2 --output run \
  | json 'd["status"].startswith("complete")'
test -s run/report.html
archivebench --json pack run/results.json --save presets >pack.json
preset=$(find presets -name '*.json' | sort | head -1)
archivebench --json job create job.json --source originals --output archived --preset "$preset"
archivebench --json job run job.json --execute --accept-uncertain-suitability | json 'd["records"]'
# Checks both hashes, the streams and a full decode again.
archivebench --json acceptance inspect --output archived | json 'len(d["mapping"]) == 1'
archivebench --json report run/results.json | json 'd["report"]'
echo "PASS: install, doctor, benchmark, archive and verification"
NEW
