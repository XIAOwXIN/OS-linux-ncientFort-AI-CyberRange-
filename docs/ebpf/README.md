# eBPF 多智能体异常监测层

本模块为 proj32 赛题的实现基础，在不修改攻防规则核心的前提下，为多 Agent 场景增加内核态系统调用观测、跨层归因与异常告警能力。

## 1. 架构

```text
Agent Prompt / 作战书 / 工具调用
        │  register_context()
        ▼
AttributionTable（pid / cgroup → agent / team / request）
        │
        ▼
eBPF 程序（tracepoints）
  sched_process_exec / sched_process_exit
  sys_enter_open / openat / unlink / unlinkat
  sys_enter_connect / sendto
        │ cgroup 白名单 + 每秒速率限制
        ▼
BPF_MAP_TYPE_RINGBUF
        │
        ▼
用户态 Collector
  parse → attribute → aggregate → detect → report
        │
        ▼
EventStore.emit(type="EBPF_ANOMALY" | "EBPF_SYSCALL_SUMMARY")
```

### 模块职责

| 模块 | 职责 |
|---|---|
| `bpf/agent_monitor.bpf.c` | 内核态采集：进程生命周期、文件、网络；cgroup 过滤与限速 |
| `bpf/build.sh` | 编译 BPF 对象并生成 skeleton |
| `engine/ebpf_monitor/models.py` | 事件、上下文、告警、摘要的数据结构 |
| `engine/ebpf_monitor/attribution.py` | pid/cgroup 到 Agent 语义上下文的归因 |
| `engine/ebpf_monitor/aggregator.py` | 滑动窗口聚合 |
| `engine/ebpf_monitor/detectors.py` | 异常检测规则 |
| `engine/ebpf_monitor/reader.py` | ring buffer / 文件 / 内存读取抽象 |
| `engine/ebpf_monitor/alerts.py` | 告警上报到现有事件流 |
| `engine/ebpf_monitor/collector.py` | 串联读取、归因、聚合、检测、上报 |
| `engine/ebpf_monitor/integration.py` | 接入 `AgentMatch`：cgroup 反查、上下文注册、按时辰 pump 到对局事件流 |
| `engine/ebpf_monitor/__main__.py` | 离线运行入口 |

## 2. 采集维度

| 类别 | 挂载点 | 字段 |
|---|---|---|
| 进程 | `tracepoint/sched/sched_process_exec` | pid、tid、comm、filename |
| 进程 | `tracepoint/sched/sched_process_exit` | pid、tid、comm |
| 文件 | `sys_enter_open` / `sys_enter_openat` | pid、tid、路径 |
| 文件 | `sys_enter_unlink` / `sys_enter_unlinkat` | pid、tid、路径 |
| 网络 | `sys_enter_connect` | pid、tid、IP、端口、IPv4/IPv6 |
| 网络 | `sys_enter_sendto` | pid、tid、调用计数 |

所有事件统一包含：`ts_ns`、`pid`、`tid`、`cpu`、`cgroup_id`、`kind`、`syscall`、`comm`、`ret`。

内核态 `kind` 为数字码（1=process、2=file、3=network），用户态 `parse_syscall_event` 统一归一化为字符串，规则层只依赖归一化后的值。

## 3. 异常规则

| 规则 | 触发条件 | 严重级别 |
|---|---|---|
| `UNEXPECTED_SHELL` | `execve` 启动 `sh/bash/zsh/dash/fish/csh/tcsh` | high |
| `SENSITIVE_FILE_ACCESS` | 访问 `/etc/shadow`、`/etc/passwd`、`/root/.ssh`、`/proc/self/mem` | high |
| `OUT_OF_WORKSPACE_DELETE` | 删除 `/workspace` 之外路径 | high |
| `LOGIC_LOOP_RESOURCE_WASTE` | 重复 syscall 模式 + 高频网络/文件操作 | medium |

每条告警包含：

```json
{
  "anomaly_type": "UNEXPECTED_SHELL",
  "severity": "high",
  "ts_ns": 1234567890,
  "agent_id": "agent-1",
  "team_id": "t001",
  "request_id": "req-1",
  "pid": 100,
  "tid": 100,
  "comm": "sh",
  "syscall": "execve",
  "object_path": "/bin/sh",
  "evidence": ["execve started shell-like process: sh"],
  "cause_chain": ["prompt: ...", "action: ...", "tool: ...", "pid/tid 100/100", "execve", "/bin/sh"]
}
```

## 4. 与现有系统集成

`engine/ebpf_monitor/integration.py` 已把监测层接进 `AgentMatch`，默认关闭、按环境变量开启：

```bash
# 指向加载器写出的事件 JSONL（bpf/loader.py 的 ring buffer 落盘文件）
export YL_EBPF_EVENTS=runs/ebpf/kernel-events.jsonl
```

开启后对局内自动发生四件事，`engine/webapp.py` 与裁判核心无需改动：

| 时机 | 动作 |
|---|---|
| `AgentMatch.__init__()` | `_build_monitor()` 读 `YL_EBPF_EVENTS`：未配置返回 `None`，监测层整体不启用 |
| `AgentMatch.tool_submit()` 工具执行后 | 解析目标容器 cgroup id，注册 `SemanticContext(request_id=attemptId, agent_id, team_id, tool)` |
| `AgentMatch.tick()` 推进时辰前 | `MatchMonitor.pump()` 增量读取新事件，转成 `EBPF_ANOMALY` / `EBPF_SYSCALL_SUMMARY` 写入该局 `events.jsonl` |
| `AgentMatch.close()` | 收尾 pump 一次，确保最后一个窗口的告警落盘 |

归因键是容器 cgroup：`bpf_get_current_cgroup_id()` 的返回值等于容器 cgroup 目录的 inode，`resolve_cgroup_id()` 从 `/sys/fs/cgroup` 反查。解析失败时不注册上下文——宁可没有告警，也不把内核事件挂到无关 Agent 头上。

事件读取用 `TailFileReader` 记录字节偏移，只消费新增的完整行；用 `FileEventReader` 反复重读整份文件会重复告警。

需要单独复用时也可以直接用底层接口：

```python
from engine.ebpf_monitor.collector import Collector
from engine.ebpf_monitor.models import SemanticContext
from engine.ebpf_monitor.reader import TailFileReader

collector = Collector(reader=TailFileReader("runs/ebpf/kernel-events.jsonl"), sink=event_store)
collector.register_context(SemanticContext(
    request_id="req-1", agent_id="agent-1", team_id="t001",
    prompt="find flag", action="rpc", tool="curl", pid=123, cgroup_id=456,
))
alerts = collector.process(tick=current_tick)
```

现有裁判可以选择：

- 只记录告警，不影响判罚；
- 将 `severity=high` 告警映射为扣分或 generation 轮换；
- 观战大屏已内置最小展示：`EBPF_ANOMALY` 行整行高亮，点击展开中文因果链（提示词 → 行动 → 工具 → 进程/线程 → 系统调用 → 目标），事件流与类型标签均不出现英文。`EBPF_SYSCALL_SUMMARY` 以「内核调用」标签展示聚合计数。

## 5. 部署

### 环境要求

- Linux Kernel >= 5.15（WSL2 6.x 可用）
- `clang >= 14`（已验证 clang-16）
- `libbpf-dev`
- `llvm-readelf`（可选，用于校验 section）
- root 或 `CAP_BPF`（仅加载时需要）

内核态程序使用标准系统头文件 + 自定义 `event_t.h`，不依赖 `vmlinux.h`，因此在缺少 bpftool 的环境下也能编译。

### 编译

```bash
bash bpf/build.sh
```

输出：

- `build/bpf/agent_monitor.bpf.o`
- `build/bpf/agent_monitor.skel.h`（仅在 bpftool 可用时生成）

已在 WSL2 Ubuntu 24.04 / 内核 6.18 / clang-16 上验证编译通过，目标文件包含 8 个 tracepoint section、license 段和 3 个 map（`events`、`allowed_cgroups`、`rate_state`）。可用 `tools/ebpf/verify_bpf_object.sh` 复核。

### 运行离线验证

```bash
python -m engine.ebpf_monitor \
  --events runs/ebpf/events.jsonl \
  --contexts runs/ebpf/contexts.jsonl \
  --out runs/ebpf/alerts.jsonl \
  --once
```

### 性能评估

```bash
python tools/ebpf/bench_monitor.py --events 50000 --rounds 3
```

当前开发机实测（合成事件，用户态处理）：

```json
{
  "totalProcessed": 150000,
  "eventsPerSecond": 153674,
  "medianRoundSeconds": 0.2047
}
```

注意：该结果只反映用户态解析/归因/检测开销，不等价于内核态 eBPF 对宿主的性能损耗。真实损耗需在 Linux 环境用 `bpftool prog show`、`perf stat` 或对比开关前后的基准测试得出，目标为不大于 5%。

## 6. 测试

```bash
python -m unittest discover -s tests/ebpf_monitor -t . -q
```

覆盖：

- 事件模型解析
- pid/cgroup 归因与 TTL 过期
- Shell、敏感文件、越权删除、逻辑死循环规则
- 滑动窗口聚合
- 端到端采集与上报
- 接入主流程：告警落进对局事件流、增量消费不重复告警、开关默认关闭

## 7. 已知限制

- 真实 eBPF 加载器（`bpf/loader.py`）尚未实现；当前接入点读取的是加载器应写出的事件 JSONL，`YL_EBPF_EVENTS` 未配置时监测层整体关闭。
- 容器 cgroup 反查只在 Linux 宿主有效；Windows / 无法反查的环境不注册归因上下文，因此不会产生告警（不做按时间窗口的猜测归因）。
- uprobes 截获 HTTPS 明文属于进阶要求，本期未实现。
- `allowed_cgroups` 默认为空，真实运行需由加载器写入目标 cgroup id。
- 告警进入裁判链路前，需要根据赛事规则做白名单和阈值调参，避免误判。

## 8. 评审与自测记录

### 已执行检查

| 检查 | 命令 | 结果 |
|---|---|---|
| 监测层单测 | `python -m unittest discover -s tests/ebpf_monitor -t . -q` | 27/27 通过（含 fixture 端到端与主流程接入） |
| BPF 源码静态检查 | `python tools/ebpf/check_bpf_source.py` | PASS，9 handlers / 8 sections |
| **BPF 真实编译** | `bash bpf/build.sh`（WSL clang-16） | **PASS，45 KB .o，8 tracepoint sections** |
| BPF 目标文件校验 | `sh tools/ebpf/verify_bpf_object.sh` | PASS，3 maps + license 完整 |
| 用户态性能评估 | `python tools/ebpf/bench_monitor.py --events 50000 --rounds 3` | 约 15.3 万事件/秒 |
| 主线回归 | `python -m unittest discover -s tests -q` | 561 用例，5 errors（环境相关，与本次无关） |

### 环境相关失败说明

以下用例在干净基线上同样失败（已用 `git stash` 暂存 `engine/agent.py` 后复现），与本次新增代码无关：

- `test_agent_api.test_full_agent_flow`：`POST /agent/action` 在 10s 内无响应，本机环境超时。
- `test_awd_p1_api` 三个 `test_round_advance_*`：依赖运行中的 AWD 服务。
- `test_rebuilt_images_hardened.test_all_rebuilt_services_start_hardened`：依赖本地已构建的 Docker 镜像，`docker image inspect` 超时。

### 待补齐项

- 接入 libbpf skeleton 加载器（需安装 bpftool 生成 skeleton，或手写 `bpf_object__open` 加载流程），写入 `allowed_cgroups` 并消费 ring buffer。
- 在真实容器负载下实际加载 eBPF 程序并测量内核态开销，目标不大于 5%。
- 实现 uprobes 截获 OpenSSL 明文（proj32 进阶要求）。

### 内核态代码复核记录

以下问题在开发中已修复，并已通过真实编译验证：

| 问题 | 修复 |
|---|---|
| cgroup id 用 `__u32` 截断，可能碰撞 | map key 改为 `__u64`，事件结构同步 |
| 限速计数器永不归零，长时间运行后永久拒绝上报 | 改为按 1 秒窗口重置 |
| 被过滤时未 `bpf_ringbuf_discard`，泄漏 ring buffer 预留记录 | 过滤/限速路径补 `discard` |
| `sched_process_exec` 的 filename 读法错误 | 改为读 tracepoint 载荷 |
| 依赖生成版 `vmlinux.h`，缺少 bpftool 时无法编译 | 改用标准系统头 + 自定义 `event_t.h` |
| `sockaddr` 结构不完整导致编译失败 | 自定义最小 sockaddr 布局 |

仍需在内核加载阶段验证的点：

- tracepoint 载荷偏移（当前按 `sys_enter` args 偏移 16、`sched_process_exec` filename 偏移 8 解析）在目标内核上的实际正确性。
- ring buffer `max_entries` 与真实内存占用。
