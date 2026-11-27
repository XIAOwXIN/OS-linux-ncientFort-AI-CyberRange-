#!/bin/sh
# 用 llvm-readelf 校验 BPF 目标文件的 section 与 map。
set -e
OBJ="${1:-build/bpf/agent_monitor.bpf.o}"
READELF=llvm-readelf-16
if ! command -v "$READELF" >/dev/null 2>&1; then READELF=llvm-readelf; fi

echo "=== BPF sections ==="
"$READELF" -S "$OBJ" | grep -E 'tracepoint|license|\.maps' || true

echo "=== section count ==="
count=$("$READELF" -S "$OBJ" | grep -c 'tracepoint/' || true)
echo "tracepoint_sections=$count"

echo "=== symbols ==="
"$READELF" -s "$OBJ" | grep -E 'handle_|events|allowed_cgroups|rate_state' | head -30 || true
