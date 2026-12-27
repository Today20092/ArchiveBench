"""ArchiveBench: local measurements, explicit tradeoffs."""

import os

# scripts/install.sh puts a private FFmpeg here on Linux, so the user's own command stays as it is.
_ffmpeg = os.path.expanduser("~/.local/share/archivebench/ffmpeg/bin")
if os.path.isdir(_ffmpeg):
    os.environ["PATH"] = _ffmpeg + os.pathsep + os.environ.get("PATH", os.defpath)

from . import children as children  # noqa: E402 - first, so every later start of FFmpeg uses it.
