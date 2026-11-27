# P0 verified 最小闭环

本次实现是单阶段挑战的可信裁判最小闭环，已在真实 Docker 上完成工具执行、取旗采集、签名裁判与计分验证，但不代表公网生产靶场上线或安全认证完成。默认仍为 simulation，模拟游戏动作与模拟挑战结果不属于可信裁判结果。

## 模式与入口

管理员通过 `POST /api/agent-match/start` 传入 `executionMode: "simulation"` 或 `executionMode: "verified"`。省略时保持 simulation；拼写错误拒绝。

verified 必须由受信启动代码为 `engine.webapp.VERIFIED_GATEWAY_FACTORY` 设置每局独立的工厂函数，签名为 `factory(match) -> ToolGateway`。未设置工厂、模式不匹配或运行时不可用时拒绝开局，不回退 InMemoryRunner。默认 CLI 不提供自动装配的生产运行时。

工厂必须创建同一局使用的 ToolCatalog、ExecutionPolicy、DockerToolRunner、DockerRunner、TargetRunner、EvidenceStore、ProtectedCollector、TrustedVerifier，以及需要奖励时的 RewardLedger。TrustedVerifier 的 `collector_keys` 必须显式信任采集器；证据存储必须与网关一致。配置和密钥仅由受信启动代码管理，不能来自 Agent 请求。每局独立对象不可跨局共享。

健康检查要求证据库存在且与裁判使用同一对象，采集器签名密钥与裁判显式配置的信任密钥一致；这只是装配检查，不是容器生命周期或生产安全认证。

DockerToolRunner 使用 TargetRunner 的目标登记和 DockerRunner 的 Docker 客户端，在目标容器内通过 Docker exec 执行目录中的命令，不执行宿主任意命令。目标镜像必须固定 digest；目标队伍、目标 ID 和 generation 不匹配时拒绝。目标镜像必须包含工具并能持续运行，当前默认 `/bin/sh` 目标启动方式不保证适用于实际镜像，部署方必须提供经过验证的目标生命周期配置。

当前 DockerToolRunner 仅允许无用户参数调用（省略 arguments、null 或空对象）；非空参数及非对象参数在创建目标前拒绝。尚无逐工具参数 schema，不得恢复把请求值直接拼成 argv 的路径。

## 实际路径

1. Agent 完成注册、自证和认领，通过签名接口预留挑战配额。
2. `/agent/challenge/bind` 建立 team / attempt / instance / generation 绑定和工具策略。
3. `/agent/challenge/start` 在 verified 下只启动授权，不进入固定 PASS 的模拟 worker。
4. `/agent/challenge/rpc` 校验归属、代次及启动状态；服务端覆盖 match、team、agent、challenge、stage 上下文。
5. 隔离工具执行结果写入服务端证据库；成功执行后由 ProtectedCollector 独立采集目标状态并签名。
6. TrustedVerifier 验证采集签名、上下文、当前代次和成功执行证据。采集状态为 `sample: "pass"`/`"fail"` 时按布尔判定；声明 `expectedValue` 时必须由 `capturedValue` 精确相等才 PASS，缺失或未知为 PENDING。
7. 配置 RewardLedger 时，由裁判签名回执驱动奖励；FINAL / PASS 才发放，FAIL / PENDING / TIMEOUT 不发放。可信网关为奖励账本连接回执验签回调。
8. `/agent/challenge/poll` 返回 verified 回执与执行结果。相同 RPC 幂等键不重复执行；代次轮换后缓存请求同样拒绝。采集或裁判异常缓存失败结果，不重复执行已完成的工具。

verified 仅接受 `stages: ["FINAL"]` 的目录。多阶段推进尚未实现，不能通过请求传入 FINAL 跳过阶段。

## 运行前置条件

- 受信的每局运行时工厂、固定 digest 的工具/目标镜像、正确的目录白名单与正数资源限制。
- 独立于选手可写数据的目标状态采集器，其签名密钥不得进入目标容器或 Agent 输出。
- 运行时须负责证据、回执和奖励存储的生命周期与线程访问；默认 SQLite 证据/回执连接有线程归属限制，生产 HTTP 多线程场景需正确装配。
- Docker daemon 访问权限仅授予平台执行层；不能把 Docker socket 挂载给选手。
- 在独立验收环境验证目标容器启动、网络访问限制、输出限制、超时执行进程回收和资源清理后才能开放给不受信参赛者。

## 尚未完成与风险

- 工具执行与单阶段闭环已用真实 Docker 验证；自动化回归仍包含 FakeDockerClient 覆盖，完整公网生产隔离需单独验收。
- 当前工具在目标容器内执行，未实现独立攻击容器与每队专用网络；默认 bridge 不是跨队网络隔离保证，不能作为公网生产安全边界。
- Docker exec 的客户端超时会删除并确认所属目标容器；输出先由 subprocess 缓冲再截断，尚非严格的输出内存上限。
- TargetRunner 支持服务镜像按 `use_image_cmd` 启动、常驻镜像启动、代次轮换重建与超时销毁；跨进程重启恢复仍需生产生命周期适配。
- RPC 幂等缓存与 verified 绑定/结果在内存中，未实现进程重启恢复和跨进程恰好一次执行。执行器自身抛异常的未知执行状态也需生产恢复协议。
- 当前默认裁判支持受保护采集器的布尔 `sample` 协议与 `expectedValue`/`capturedValue` 精确值协议，但不是通用漏洞裁判；采集器实现的正确性必须单独验收。
- RewardLedger 的兼容用法不强制验签，可信网关装配时才连接验签回调；不能把兼容账本接口直接暴露给参赛者。
- 默认工厂装配、verified 奖励映射沙盘积分/占点已在 `engine/verified_runtime.py` 落地；多阶段推进与完整 UI 模式选择仍不在当前单阶段闭环内。

## 回归方式

在系统临时目录复制代码、tests、web 和必要配置后运行 `python -m unittest discover -s tests -q`；不复制工作区 runs、temp 或凭据。新增回归位于 `tests/test_p0_verified_closure.py`。

AWD API 测试使用夹具自身的两条目录项隔离 `catalog_from_json`，不再隐式依赖工作区 `temp/shadownet_catalog.json`。缺少该文件曾导致第二轮缺少 `2:flag02` 和 `flag02.txt`；不应通过复制 temp 或跳过测试修复。
