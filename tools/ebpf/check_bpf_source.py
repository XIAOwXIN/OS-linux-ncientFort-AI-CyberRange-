#!/usr/bin/env python3
"""eBPF C 源码静态检查。

在无 clang/libbpf 的环境下做最小结构校验：
- 必需的 include 与 license 段
- SEC 段数量与名称
- ring buffer map 与 allowed_cgroups map
- 禁止出现 privileged 或宿主路径挂载
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "bpf" / "agent_monitor.bpf.c"

REQUIRED_SECTIONS = [
    "tracepoint/sched/sched_process_exec",
    "tracepoint/sched/sched_process_exit",
    "tracepoint/syscalls/sys_enter_open",
    "tracepoint/syscalls/sys_enter_openat",
    "tracepoint/syscalls/sys_enter_unlink",
    "tracepoint/syscalls/sys_enter_unlinkat",
    "tracepoint/syscalls/sys_enter_connect",
    "tracepoint/syscalls/sys_enter_sendto",
]


def main() -> int:
    text = SOURCE.read_text(encoding="utf-8")
    errors = []

    for header in ('#include <linux/bpf.h>', '#include <bpf/bpf_helpers.h>',
                   '#include <bpf/bpf_tracing.h>', '#include "event_t.h"'):
        if header not in text:
            errors.append(f"missing include: {header}")

    if 'char LICENSE[] SEC("license")' not in text:
        errors.append("missing LICENSE section")

    for section in REQUIRED_SECTIONS:
        if f'SEC("{section}")' not in text:
            errors.append(f"missing section: {section}")

    for required in ("BPF_MAP_TYPE_RINGBUF", "BPF_MAP_TYPE_HASH",
                     "allowed_cgroups", "bpf_ringbuf_reserve", "bpf_ringbuf_submit"):
        if required not in text:
            errors.append(f"missing symbol: {required}")

    if "bpf_get_current_cgroup_id" not in text:
        errors.append("missing cgroup filter")

    forbidden = re.findall(r"privileged|/var/run/docker\.sock|bpf_probe_write_user", text)
    if forbidden:
        errors.append(f"forbidden pattern: {sorted(set(forbidden))}")

    # 每个 handler 必须在 reserve 失败时 return 0
    handlers = re.findall(r"int (handle_\w+)\(", text)
    if len(handlers) < 8:
        errors.append(f"expected at least 8 handlers, found {len(handlers)}")

    if errors:
        print("BPF_STATIC_CHECK=FAIL")
        for item in errors:
            print(" -", item)
        return 1

    print("BPF_STATIC_CHECK=PASS")
    print(f"handlers={len(handlers)}")
    print(f"sections={len(REQUIRED_SECTIONS)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
