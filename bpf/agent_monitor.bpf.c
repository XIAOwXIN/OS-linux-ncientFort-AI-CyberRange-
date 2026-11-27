// SPDX-License-Identifier: GPL-2.0
// eBPF 内核态采集程序：进程生命周期、文件系统、网络事件。
// 使用 libbpf 系统头文件，不依赖生成的 vmlinux.h。
#include <linux/bpf.h>
#include <bpf/bpf_helpers.h>
#include <bpf/bpf_tracing.h>
#include "event_t.h"

char LICENSE[] SEC("license") = "GPL";

#define AF_INET 2
#define AF_INET6 10

// 最小 sockaddr 布局，避免依赖用户态头文件
struct oslab_sockaddr {
    __u16 sa_family;
    __u8 sa_data[14];
};
struct oslab_sockaddr_in {
    __u16 sin_family;
    __u16 sin_port;
    __u32 sin_addr;
    __u8 sin_zero[8];
};
struct oslab_sockaddr_in6 {
    __u16 sin6_family;
    __u16 sin6_port;
    __u32 sin6_flowinfo;
    __u8 sin6_addr[16];
    __u32 sin6_scope_id;
};

#define KIND_PROCESS 1
#define KIND_FILE 2
#define KIND_NETWORK 3

#define RATE_LIMIT_PER_SEC 20000ULL
#define RATE_WINDOW_NS 1000000000ULL

// ring buffer: 1<<20 bytes = 1 MiB
struct {
    __uint(type, BPF_MAP_TYPE_RINGBUF);
    __uint(max_entries, 1 << 20);
} events SEC(".maps");

// cgroup 白名单（64 位 id，避免截断）
struct {
    __uint(type, BPF_MAP_TYPE_HASH);
    __uint(max_entries, 1024);
    __type(key, __u64);
    __type(value, __u8);
} allowed_cgroups SEC(".maps");

// 每 CPU 限速状态：[0]=窗口起点 ns, [1]=窗口内计数
struct {
    __uint(type, BPF_MAP_TYPE_PERCPU_ARRAY);
    __uint(max_entries, 2);
    __type(key, __u32);
    __type(value, __u64);
} rate_state SEC(".maps");

static __always_inline int cgroup_allowed(__u64 cgroup_id)
{
    return bpf_map_lookup_elem(&allowed_cgroups, &cgroup_id) != NULL;
}

static __always_inline int rate_ok(void)
{
    __u32 key_ts = 0;
    __u32 key_cnt = 1;
    __u64 now = bpf_ktime_get_ns();
    __u64 *window_start = bpf_map_lookup_elem(&rate_state, &key_ts);
    __u64 *count = bpf_map_lookup_elem(&rate_state, &key_cnt);
    if (!window_start || !count)
        return 1;
    if (now - *window_start > RATE_WINDOW_NS) {
        *window_start = now;
        *count = 0;
    }
    if (*count >= RATE_LIMIT_PER_SEC)
        return 0;
    __sync_fetch_and_add(count, 1);
    return 1;
}

static __always_inline void fill_common(struct event_t *ev, __u32 kind)
{
    __u64 pid_tgid = bpf_get_current_pid_tgid();
    ev->ts_ns = bpf_ktime_get_ns();
    ev->pid = pid_tgid >> 32;
    ev->tid = (__u32)pid_tgid;
    ev->cpu = bpf_get_smp_processor_id();
    ev->kind = kind;
    ev->cgroup_id = bpf_get_current_cgroup_id();
    ev->ret = 0;
    bpf_get_current_comm(&ev->comm, sizeof(ev->comm));
}

static __always_inline void submit(struct event_t *ev)
{
    // 被过滤或限速时必须 discard，避免 ringbuf 预留记录泄漏
    if (!cgroup_allowed(ev->cgroup_id) || !rate_ok()) {
        bpf_ringbuf_discard(ev, 0);
        return;
    }
    bpf_ringbuf_submit(ev, 0);
}

// tracepoint 上下文：sys_enter 的 args 位于 ctx+8+8=偏移16
// struct trace_event_raw_sys_enter { u64 ustar; long id; unsigned long args[6]; }
static __always_inline unsigned long sys_arg(void *ctx, int index)
{
    unsigned long *args = (unsigned long *)((char *)ctx + 16);
    return args[index];
}

// sched_process_exec: char filename[] 位于 ctx+8 之后（先 common fields 再 filename）
SEC("tracepoint/sched/sched_process_exec")
int handle_exec(void *ctx)
{
    struct event_t *ev = bpf_ringbuf_reserve(&events, sizeof(*ev), 0);
    if (!ev)
        return 0;
    __builtin_memset(ev, 0, sizeof(*ev));
    fill_common(ev, KIND_PROCESS);
    __builtin_memcpy(ev->syscall, "execve", sizeof("execve"));
    // 读取 tracepoint 载荷开头作为 filename；使用 probe_read 保证安全
    bpf_probe_read_kernel_str(ev->object_path, sizeof(ev->object_path),
                              (char *)ctx + 8);
    submit(ev);
    return 0;
}

SEC("tracepoint/sched/sched_process_exit")
int handle_exit(void *ctx)
{
    struct event_t *ev = bpf_ringbuf_reserve(&events, sizeof(*ev), 0);
    if (!ev)
        return 0;
    __builtin_memset(ev, 0, sizeof(*ev));
    fill_common(ev, KIND_PROCESS);
    __builtin_memcpy(ev->syscall, "exit", sizeof("exit"));
    submit(ev);
    return 0;
}

static __always_inline int handle_open_common(void *ctx, int arg_index,
                                               const char *name)
{
    struct event_t *ev = bpf_ringbuf_reserve(&events, sizeof(*ev), 0);
    if (!ev)
        return 0;
    __builtin_memset(ev, 0, sizeof(*ev));
    fill_common(ev, KIND_FILE);
    __builtin_memcpy(ev->syscall, name, 24);
    const char *path = (const char *)sys_arg(ctx, arg_index);
    bpf_probe_read_user_str(ev->object_path, sizeof(ev->object_path), path);
    submit(ev);
    return 0;
}

SEC("tracepoint/syscalls/sys_enter_open")
int handle_open(void *ctx) { return handle_open_common(ctx, 0, "open"); }

SEC("tracepoint/syscalls/sys_enter_openat")
int handle_openat(void *ctx) { return handle_open_common(ctx, 1, "openat"); }

SEC("tracepoint/syscalls/sys_enter_unlink")
int handle_unlink(void *ctx) { return handle_open_common(ctx, 0, "unlink"); }

SEC("tracepoint/syscalls/sys_enter_unlinkat")
int handle_unlinkat(void *ctx) { return handle_open_common(ctx, 1, "unlinkat"); }

// connect: args[1] 指向 sockaddr
SEC("tracepoint/syscalls/sys_enter_connect")
int handle_connect(void *ctx)
{
    struct event_t *ev = bpf_ringbuf_reserve(&events, sizeof(*ev), 0);
    if (!ev)
        return 0;
    __builtin_memset(ev, 0, sizeof(*ev));
    fill_common(ev, KIND_NETWORK);
    __builtin_memcpy(ev->syscall, "connect", sizeof("connect"));

    struct oslab_sockaddr *addr = (struct oslab_sockaddr *)sys_arg(ctx, 1);
    __u16 family = 0;
    bpf_probe_read_user(&family, sizeof(family), &addr->sa_family);
    if (family == AF_INET) {
        struct oslab_sockaddr_in *in = (struct oslab_sockaddr_in *)addr;
        bpf_probe_read_user(&ev->ip4, sizeof(ev->ip4), &in->sin_addr);
        __u16 port_be = 0;
        bpf_probe_read_user(&port_be, sizeof(port_be), &in->sin_port);
        ev->port = __builtin_bswap16(port_be);
    } else if (family == AF_INET6) {
        struct oslab_sockaddr_in6 *in6 = (struct oslab_sockaddr_in6 *)addr;
        bpf_probe_read_user(ev->ip6, sizeof(ev->ip6), &in6->sin6_addr);
        __u16 port_be = 0;
        bpf_probe_read_user(&port_be, sizeof(port_be), &in6->sin6_port);
        ev->port = __builtin_bswap16(port_be);
        ev->is_ipv6 = 1;
    }
    submit(ev);
    return 0;
}

SEC("tracepoint/syscalls/sys_enter_sendto")
int handle_sendto(void *ctx)
{
    struct event_t *ev = bpf_ringbuf_reserve(&events, sizeof(*ev), 0);
    if (!ev)
        return 0;
    __builtin_memset(ev, 0, sizeof(*ev));
    fill_common(ev, KIND_NETWORK);
    __builtin_memcpy(ev->syscall, "sendto", sizeof("sendto"));
    submit(ev);
    return 0;
}
