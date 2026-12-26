#!/usr/bin/env bash
# Cross-compile Meta's official Linux wake-word runner for the RK3308 (aarch64).
#
# The runner is part of the official muse-gadget-sdk: <sdk>/linux/wakeword/build.sh
# It builds libmuse_wakeword.so (the "Hey Muse" model is embedded) and ww-run
# (a CLI tester). build.sh honours the CC / CXX / STRIP environment variables.
#
# Prerequisites on the build host (Debian/Ubuntu):
#   sudo apt-get install gcc-aarch64-linux-gnu g++-aarch64-linux-gnu curl unzip
#   git clone --depth 1 https://github.com/meta/muse-gadget-sdk.git "$SDK"
#
# Usage:
#   ./build_wakeword_cross.sh [path/to/muse-gadget-sdk] [output-dir]
set -euo pipefail

SDK="${1:-$HOME/muse-gadget-sdk}"
OUT="${2:-$PWD/wakeword-build}"
mkdir -p "$OUT"
OUT="$(cd "$OUT" && pwd)"

[ -f "$SDK/linux/wakeword/build.sh" ] || {
  echo "missing $SDK/linux/wakeword/build.sh (clone muse-gadget-sdk first)" >&2
  exit 1
}

CC="${CC:-aarch64-linux-gnu-gcc}" \
CXX="${CXX:-aarch64-linux-gnu-g++}" \
STRIP="${STRIP:-aarch64-linux-gnu-strip}" \
bash "$SDK/linux/wakeword/build.sh" --out "$OUT"

file "$OUT/libmuse_wakeword.so" "$OUT/ww-run" || true
ls -l "$OUT/libmuse_wakeword.so" "$OUT/ww-run"
echo
echo "Next steps:"
echo "  scp $OUT/libmuse_wakeword.so root@<SPEAKER_IP>:/userdata/musegadget/"
echo "  # on the speaker, quick sanity test (16 kHz mono WAV):"
echo "  #   LD_LIBRARY_PATH=/userdata/musegadget /tmp/ww-run /tmp/hey_muse.wav"