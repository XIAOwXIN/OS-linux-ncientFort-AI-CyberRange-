#!/bin/sh
echo "kernel=$(uname -r)"
echo "uid=$(id -u)"
for c in clang gcc make bpftool llvm-strip python3; do
  p=$(command -v "$c" 2>/dev/null || true)
  echo "$c=$p"
done
if [ -d /usr/include/bpf ]; then echo "libbpf_headers=yes"; else echo "libbpf_headers=no"; fi
if [ -d /sys/kernel/bpf ]; then echo "bpf_fs=yes"; else echo "bpf_fs=no"; fi
