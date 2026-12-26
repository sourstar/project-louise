#!/bin/sh
# THE TEKKEN SPLIT AGAINST std::regex (engine patch 0068 / llama.cpp 1063), on the CPU, no model needed.
# Usage: check.sh <llama.cpp tree at the engine's commit, 1063 NOT applied> <louise checkout>
# Builds split.cpp twice, on unicode.cpp as it is (std::regex) and with 1063, splits the same inputs with both
# and compares every offset. 2026-12-23 on 7c02357: 404,681 inputs, identical; 2 m 31 s against 2.6 s.
set -eu
LL=$1; LOUISE=$2; T=$(mktemp -d); HERE=$(cd "$(dirname "$0")" && pwd)
cp "$LL"/src/unicode.cpp "$LL"/src/unicode.h "$LL"/src/unicode-data.cpp "$LL"/src/unicode-data.h "$T"/
mkdir -p "$T/old" "$T/new/src" && cp "$T/unicode.cpp" "$T/old/" && cp "$T/unicode.cpp" "$T/new/src/"
(cd "$T/new" && sed -n '/^+++ b\/backend\/cpp\/llama-cpp\/patches\/1063/,$p' \
     "$LOUISE"/deploy/localai/patches/v520/engine/0068-*.patch | sed -n '2,$p' | sed -n '/^+/s/^+//p' | patch -s -p1)
sed -n '440p' "$LL/src/llama-vocab.cpp" | sed 's/^ *//; s/,$//' | python3 -c 'import ast,sys; print(ast.literal_eval(sys.stdin.read()), end="")' > "$T/regex.txt"
python3 "$HERE/inputs.py" "$LOUISE" "$T/inputs.bin"
for v in old new; do
  src=$T/old/unicode.cpp; [ $v = new ] && src=$T/new/src/unicode.cpp
  g++ -std=c++17 -O2 -I"$T" "$HERE/split.cpp" "$src" "$T/unicode-data.cpp" -o "$T/split_$v"
  "$T/split_$v" "$T/inputs.bin" "$T/regex.txt" > "$T/$v.txt"
done
cmp "$T/old.txt" "$T/new.txt" && echo "IDENTICAL: $(wc -l < "$T/new.txt") inputs"
