#!/bin/bash
set -euo pipefail

if [[ $# != 1 || $(uname -s) != Darwin ]]; then
  echo "Usage on macOS: tools/generate-cuckoo-frames.sh /path/to/char" >&2
  exit 2
fi

root="$(cd "$(dirname "$0")/.." && pwd)"
assets="$root/runtime/assets/cuckoo"
revision="$(cat "$assets/char-revision.txt")"
skin=Resources/Skins/example.charpet
source="$(mktemp -d)"
trap 'rm -rf "$source"' EXIT
git -C "$1" archive "$revision" LICENSE "$skin" | tar -x -C "$source"
swift "$root/tools/cuckoo-frames.swift" "$source/$skin" | gzip -n > "$source/cream-square-idle.rgba.gz"
cp "$source/cream-square-idle.rgba.gz" "$assets/"
cp "$source/LICENSE" "$assets/Char-LICENSE.txt"
