#!/bin/sh
echo "kernel=$(uname -r)"
echo "arch=$(uname -m)"
echo "uid=$(id -u)"
echo "--- os-release ---"
grep -E '^(ID|VERSION_ID|PRETTY_NAME)=' /etc/os-release 2>/dev/null
echo "--- apt ---"
command -v apt-get || true
echo "--- btf ---"
if [ -f /sys/kernel/btf/vmlinux ]; then
  echo "btf_vmlinux=yes size=$(stat -c %s /sys/kernel/btf/vmlinux 2>/dev/null)"
else
  echo "btf_vmlinux=no"
fi
echo "--- tools ---"
for c in clang clang-14 clang-15 clang-16 clang-17 gcc make bpftool llvm-strip; do
  p=$(command -v "$c" 2>/dev/null || true)
  [ -n "$p" ] && echo "$c=$p"
done
echo "--- libbpf ---"
if [ -d /usr/include/bpf ]; then echo "libbpf_headers=yes"; else echo "libbpf_headers=no"; fi
echo "--- bpf fs ---"
if [ -d /sys/fs/bpf ]; then echo "bpf_fs_root=yes"; else echo "bpf_fs_root=no"; fi
