#!/bin/sh
# One-line POSIX installer for ArchiveBench (macOS & Linux; experimental hardware encoders).
# Usage:
#   curl -fsSL https://raw.githubusercontent.com/Today20092/ArchiveBench/main/scripts/install.sh | sh
set -eu

SOURCE="https://github.com/Today20092/ArchiveBench/archive/refs/heads/main.zip"
WORKSPACE=""
WITH_SKILL=0
CHECK_ONLY=0

while [ $# -gt 0 ]; do
  case "$1" in
    --source) SOURCE="$2"; shift 2 ;;
    --workspace) WORKSPACE="$2"; shift 2 ;;
    --with-skill) WITH_SKILL=1; shift ;;
    --check-only) CHECK_ONLY=1; shift ;;
    *) echo "Unknown option: $1" >&2; exit 2 ;;
  esac
done

# ArchiveBench's own FFmpeg on Linux. archivebench/__init__.py looks in the same folder.
FFMPEG_HOME="$HOME/.local/share/archivebench/ffmpeg"
[ ! -d "$FFMPEG_HOME/bin" ] || export PATH="$FFMPEG_HOME/bin:$PATH"

has_cmd() { command -v "$1" >/dev/null 2>&1; }
has_libvmaf() {
  has_cmd ffmpeg && ffmpeg -hide_banner -filters 2>&1 | grep -q '\blibvmaf\b'
}

# Most starter presets need these. Only Linux can fetch a build that has them, so only Linux asks.
has_x264_x265() {
  [ "$(uname -s)" = "Linux" ] || return 0
  has_cmd ffmpeg || return 1
  encoders=$(ffmpeg -hide_banner -encoders 2>/dev/null) || return 1
  case "$encoders" in *" libx264 "*) ;; *) return 1 ;; esac
  case "$encoders" in *" libx265 "*) ;; *) return 1 ;; esac
}

# Distribution FFmpeg packages lack libvmaf (checked: Ubuntu 24.04 and 26.04, Debian 13) or libx264 and
# libx265 (Fedora 45), so fetch a pinned build. BtbN keeps a month's last build for two years: replace
# this one before August 2028, together with the Linux pin in .github/actions/setup/action.yml.
install_linux_ffmpeg() {
  case "$(uname -m)" in
    x86_64) arch=linux64; sha=c733b4b2951e5957e15505f788b2c65a7a41b6da4b289e295852cc38079b4d2b ;;
    aarch64|arm64) arch=linuxarm64; sha=ae5da4f51b9052390f414005f8ab26c1eed1268f327cce7cb79aa076b29bd66e ;;
    *)
      echo "No FFmpeg build is available for this processor ($(uname -m))." >&2
      echo "Put an ffmpeg and ffprobe with libvmaf, libx264 and libx265 on PATH, then rerun this installer." >&2
      exit 1 ;;
  esac
  url="https://github.com/BtbN/FFmpeg-Builds/releases/download/autobuild-2026-08-31-13-27/ffmpeg-n8.1.2-50-g1a748fe2cd-$arch-gpl-8.1.tar.xz"
  if [ -e "$FFMPEG_HOME" ]; then
    echo "The FFmpeg in $FFMPEG_HOME does not work. Remove that folder, then rerun this installer." >&2
    exit 1
  fi
  echo "No FFmpeg with libvmaf, libx264 and libx265 was found. Downloading one for ArchiveBench only (about 120 MB):"
  echo "  From: $url"
  echo "  To:   $FFMPEG_HOME"
  echo "  This is a GPL build, published by BtbN. Your own ffmpeg command, if any, stays as it is."
  mkdir -p "${FFMPEG_HOME%/*}"
  tmp=$(mktemp -d "${FFMPEG_HOME%/*}/ffmpeg-download.XXXXXX")
  trap 'rm -rf "$tmp"' EXIT
  trap 'exit 1' HUP INT TERM
  if ! curl -fL --retry 3 -sS -o "$tmp/ffmpeg.tar.xz" "$url"; then
    echo "The FFmpeg download failed. If you are online, this pinned build may have been removed." >&2
    echo "Put an ffmpeg and ffprobe with libvmaf, libx264 and libx265 on PATH, then rerun this installer." >&2
    exit 1
  fi
  if ! echo "$sha  $tmp/ffmpeg.tar.xz" | sha256sum -c - >/dev/null 2>&1; then
    echo "The FFmpeg download does not match its SHA-256 checksum, so it was discarded." >&2
    exit 1
  fi
  # Python unpacks it: minimal systems have no xz, and ArchiveBench needs this Python anyway.
  (cd "$tmp" && uv run --no-project --python 3.15 python -I -m tarfile -e ffmpeg.tar.xz unpacked)
  mv "$tmp"/unpacked/ffmpeg-* "$tmp/ffmpeg"
  if ! "$tmp/ffmpeg/bin/ffmpeg" -hide_banner -filters 2>&1 | grep -q '\blibvmaf\b'; then
    echo "The downloaded FFmpeg does not run on this system (it needs glibc 2.28 or newer)." >&2
    echo "Put an ffmpeg and ffprobe with libvmaf, libx264 and libx265 on PATH, then rerun this installer." >&2
    exit 1
  fi
  mv "$tmp/ffmpeg" "$FFMPEG_HOME"
  export PATH="$FFMPEG_HOME/bin:$PATH"
}

if [ "$CHECK_ONLY" -eq 1 ]; then
  uv_ok=0; ffmpeg_ok=0; ffprobe_ok=0; vmaf_ok=0; x26_ok=0; ab_ok=0
  has_cmd uv && uv_ok=1
  has_cmd ffmpeg && ffmpeg_ok=1
  has_cmd ffprobe && ffprobe_ok=1
  has_libvmaf && vmaf_ok=1
  has_x264_x265 && x26_ok=1
  has_cmd archivebench && ab_ok=1
  printf '{"uv":%s,"ffmpeg":%s,"ffprobe":%s,"libvmaf":%s,"x264_x265":%s,"archivebench":%s}\n' \
    "$uv_ok" "$ffmpeg_ok" "$ffprobe_ok" "$vmaf_ok" "$x26_ok" "$ab_ok"
  [ "$uv_ok" -eq 1 ] && [ "$ffmpeg_ok" -eq 1 ] && [ "$ffprobe_ok" -eq 1 ] && [ "$vmaf_ok" -eq 1 ] && [ "$x26_ok" -eq 1 ]
  exit $?
fi

if ! has_cmd uv; then
  echo "Installing uv..."
  curl -LsSf https://astral.sh/uv/install.sh | sh
  export PATH="$HOME/.local/bin:$HOME/.cargo/bin:$PATH"
fi

if ! has_cmd ffmpeg || ! has_cmd ffprobe || ! has_libvmaf || ! has_x264_x265; then
  if [ "$(uname -s)" = "Darwin" ] && has_cmd brew; then
    echo "Installing ffmpeg via Homebrew..."
    brew install ffmpeg
  elif [ "$(uname -s)" = "Linux" ]; then
    install_linux_ffmpeg
  else
    echo "FFmpeg with libvmaf is required. With Homebrew: brew install ffmpeg" >&2
    exit 1
  fi
fi

echo "Installing ArchiveBench with Python 3.15..."
uv tool install --python 3.15 --force "$SOURCE"
uv tool update-shell || true
export PATH="$HOME/.local/bin:$PATH"

if [ "$WITH_SKILL" -eq 1 ] && has_cmd archivebench-skill; then
  mkdir -p "$HOME/.agents/skills"
  if [ ! -d "$HOME/.agents/skills/archivebench" ]; then
    archivebench-skill --destination "$HOME/.agents/skills"
  fi
fi

if [ -n "$WORKSPACE" ]; then
  archivebench --json workspace init "$WORKSPACE"
fi

archivebench --json doctor >/dev/null
echo "Done! Launch Web UI with: archivebench ui"
echo "Or run via agent:         archivebench --json matrix <path-to-clip>"
