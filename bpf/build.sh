#!/usr/bin/env bash
# 编译 eBPF 内核态程序。
# 依赖：clang >= 14、libbpf-dev；bpftool 可选（用于生成 skeleton）。
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BPF_DIR="$ROOT/bpf"
OUT_DIR="$ROOT/build/bpf"
ARCH="${ARCH:-$(uname -m | sed 's/x86_64/x86/' | sed 's/aarch64/arm64/')}"

mkdir -p "$OUT_DIR"

CLANG="${CLANG:-clang}"
if ! command -v "$CLANG" >/dev/null 2>&1; then
  for candidate in clang-16 clang-15 clang-14; do
    if command -v "$candidate" >/dev/null 2>&1; then CLANG="$candidate"; break; fi
  done
fi

echo "[1/3] compile BPF object with $CLANG"
"$CLANG" -g -O2 -target bpf -D__TARGET_ARCH_${ARCH} \
  -I"$BPF_DIR" -I/usr/include/x86_64-linux-gnu \
  -c "$BPF_DIR/agent_monitor.bpf.c" \
  -o "$OUT_DIR/agent_monitor.bpf.o"

READELF="${READELF:-llvm-readelf-16}"
if ! command -v "$READELF" >/dev/null 2>&1; then READELF=llvm-readelf; fi
if command -v "$READELF" >/dev/null 2>&1; then
  echo "[2/3] verify sections"
  "$READELF" -S "$OUT_DIR/agent_monitor.bpf.o" | grep 'tracepoint/' | wc -l
else
  echo "[2/3] llvm-readelf not found, skip section verification"
fi

if command -v bpftool >/dev/null 2>&1; then
  echo "[3/3] generate skeleton"
  bpftool gen skeleton "$OUT_DIR/agent_monitor.bpf.o" > "$OUT_DIR/agent_monitor.skel.h"
else
  echo "[3/3] bpftool not found, skip skeleton generation"
fi

echo "object: $OUT_DIR/agent_monitor.bpf.o"
