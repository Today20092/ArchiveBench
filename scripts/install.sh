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

has_cmd() { command -v "$1" >/dev/null 2>&1; }
has_libvmaf() {
  has_cmd ffmpeg && ffmpeg -hide_banner -filters 2>&1 | grep -q '\blibvmaf\b'
}

if [ "$CHECK_ONLY" -eq 1 ]; then
  uv_ok=0; ffmpeg_ok=0; ffprobe_ok=0; vmaf_ok=0; ab_ok=0
  has_cmd uv && uv_ok=1
  has_cmd ffmpeg && ffmpeg_ok=1
  has_cmd ffprobe && ffprobe_ok=1
  has_libvmaf && vmaf_ok=1
  has_cmd archivebench && ab_ok=1
  printf '{"uv":%s,"ffmpeg":%s,"ffprobe":%s,"libvmaf":%s,"archivebench":%s}\n' \
    "$uv_ok" "$ffmpeg_ok" "$ffprobe_ok" "$vmaf_ok" "$ab_ok"
  [ "$uv_ok" -eq 1 ] && [ "$ffmpeg_ok" -eq 1 ] && [ "$ffprobe_ok" -eq 1 ] && [ "$vmaf_ok" -eq 1 ]
  exit $?
fi

if ! has_cmd uv; then
  echo "Installing uv..."
  curl -LsSf https://astral.sh/uv/install.sh | sh
  export PATH="$HOME/.local/bin:$HOME/.cargo/bin:$PATH"
fi

if ! has_cmd ffmpeg || ! has_cmd ffprobe || ! has_libvmaf; then
  if [ "$(uname -s)" = "Darwin" ] && has_cmd brew; then
    echo "Installing ffmpeg via Homebrew..."
    brew install ffmpeg
  else
    echo "FFmpeg with libvmaf is required. Install it with your package manager:" >&2
    echo "  macOS:  brew install ffmpeg" >&2
    echo "  Ubuntu: sudo apt install ffmpeg" >&2
    echo "  Fedora: sudo dnf install ffmpeg" >&2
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
