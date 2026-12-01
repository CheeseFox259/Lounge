#!/bin/bash
set -euo pipefail

if [[ $# != 1 || $(uname -s) != Darwin ]]; then
  echo "Usage on macOS: desktop/build.sh /path/to/char" >&2
  exit 2
fi

desktop="$(cd "$(dirname "$0")" && pwd)"
char="$1"
revision="$(cat "$desktop/../runtime/assets/cuckoo/char-revision.txt")"
shopt -s nullglob
if [[ -n "${LOUNGE_NODE_SOURCE:-}" ]]; then
  node_source="$(cd "$LOUNGE_NODE_SOURCE" && pwd)"
  node_include="$node_source/src"
  node_libraries=("$node_source"/out/Release/libnode.*.dylib)
  node_headers=(-Xcxx -I -Xcxx "$node_source/deps/v8/include" -Xcxx -I -Xcxx "$node_source/deps/uv/include")
else
  node_prefix="${LOUNGE_NODE_PREFIX:-$(brew --prefix node)}"
  node_include="$node_prefix/include/node"
  node_libraries=("$node_prefix"/lib/libnode.*.dylib)
  if [[ -f "$node_prefix/lib/libnode.dylib" ]]; then
    node_libraries=("$node_prefix/lib/libnode.dylib")
  fi
  node_headers=()
fi
if [[ ! -f "$node_include/node.h" || ${#node_libraries[@]} != 1 ]]; then
  echo "Lounge requires Node headers and libnode. Set LOUNGE_NODE_SOURCE or LOUNGE_NODE_PREFIX." >&2
  exit 2
fi

mkdir -p "$desktop/.build"
build="$(mktemp -d "$desktop/.build/build.XXXXXXXX")"
trap 'rm -rf "$build"' EXIT
git -C "$char" archive "$revision" | tar -x -C "$build"
(
  cd "$build"
  git apply "$desktop/char.patch"
)
cp "$desktop/LoungeDesktop.swift" "$build/Sources/CharApp/"
cp -R "$desktop/NodeBridge" "$build/Sources/"
swift build --package-path "$build" --scratch-path "$desktop/.build/swift" --product Char \
  -Xcxx -I -Xcxx "$node_include" ${node_headers[@]+"${node_headers[@]}"} \
  -Xlinker "${node_libraries[0]}" \
  -Xlinker -headerpad_max_install_names \
  -Xlinker -rpath -Xlinker "$(dirname "${node_libraries[0]}")"
binary="$(swift build --package-path "$build" --scratch-path "$desktop/.build/swift" --show-bin-path)"

app="$build/Lounge.app"
mkdir -p "$app/Contents/MacOS" "$app/Contents/Resources/Skins"
cp "$binary/Char" "$app/Contents/MacOS/Lounge"
cp "$desktop/Info.plist" "$app/Contents/"
cp -R "$build/Resources/Icons" "$app/Contents/Resources/"
cp -R "$build/Resources/Skins/example.charpet" "$app/Contents/Resources/Skins/"
cp "$build/LICENSE" "$app/Contents/Resources/Char-LICENSE.txt"
printf '%s\n' "$revision" > "$app/Contents/Resources/Char-revision.txt"
rm -rf "$desktop/.build/Lounge.app"
mv "$app" "$desktop/.build/Lounge.app"
printf '%s\n' "$desktop/.build/Lounge.app"
