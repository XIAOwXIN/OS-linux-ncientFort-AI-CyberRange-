// SPDX-License-Identifier: GPL-2.0
// 可移植事件结构：不依赖 vmlinux.h。
#ifndef OSLAB_BPF_EVENT_H
#define OSLAB_BPF_EVENT_H

#define OSLAB_MAX_PATH_LEN 256
#define OSLAB_TASK_COMM_LEN 16

struct event_t {
    unsigned long long ts_ns;
    unsigned int pid;
    unsigned int tid;
    unsigned int cpu;
    unsigned int kind;
    unsigned long long cgroup_id;
    unsigned int ret;
    char comm[OSLAB_TASK_COMM_LEN];
    char syscall[24];
    char object_path[OSLAB_MAX_PATH_LEN];
    unsigned int ip4;
    unsigned int port;
    unsigned char ip6[16];
    unsigned char is_ipv6;
    unsigned char _pad[7];
};

#endif
