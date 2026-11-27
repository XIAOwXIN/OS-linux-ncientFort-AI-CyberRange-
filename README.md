# 营垒鏖战 · 信息不对称战场沙盘

30 座据点、默认 4 支队伍（上限 4）同场。核心不是数值对撞，而是**谁先看清、谁敢伪装、谁能在情报衰减前做出决定**。

> **项目状态**：当前交付为可运行的信息不对称沙盘与 Agent 接入原型，不是外部赛事官方平台。规则 Bot 与真实 Agent 均可执行模拟动作；A3 挑战目录、平台托管工具、verified 可信裁判、作战书审核与本机 AWD 靶场均已接入，其中 verified 已在真实 Docker 上完成单阶段取旗/计分闭环。四队 L1 靶场栈已加固并稳定运行；96 服务全栈需按目标资源规划部署。唯一中央目标为 `p00` 五星「大城池」；统一术语、阶段目标和 Agent 当前可用接口见 [`AGENT_TASK.md`](AGENT_TASK.md)。

- 纯标准库实现，无第三方运行依赖。
- 同一 `seed + config + 行动序列` 完全可复现。
- 浏览器端为无构建静态页（Three.js 已本地 vendor）。

### P0 工具与可信裁判最小链路

Agent 对局支持显式 `executionMode: "simulation" | "verified"`，默认保留 simulation。verified 仅支持单阶段 `FINAL` 挑战。**受信启动代码通过 `engine/verified_runtime.py` 提供纯代码默认装配**（`serve()` 启动时按 `config.verified` 设置 `engine.webapp.VERIFIED_GATEWAY_FACTORY`）：每局独立的 `DockerRunner` + `TargetRunner` + `DockerToolRunner` + `EvidenceStore` + `ProtectedCollector` + `TrustedVerifier` + `RewardLedger`，发奖会映射到沙盘积分/占点。未设置工厂时拒绝开局，不回退内存模拟执行。已在真实 Docker 上完成开局/取旗/计分闭环验证；但多阶段推进、跨进程持久化恢复、密钥托管与生产安全认证仍未实现。配置方式、调用路径、实测证据与风险见 [P0 verified 最小闭环](docs/P0_verified最小闭环.md) 与 [后续六项验收证据](docs/后续六项验收证据.md)。

## 快速开始

```bash
# 启动沙盘（默认 127.0.0.1:8123）
python -m engine.cli serve --port 8123

# 打开 http://127.0.0.1:8123/         3D 沙盘
#      http://127.0.0.1:8123/player.html  选手页（输入 api_token）
#      http://127.0.0.1:8123/admin.html   管理台（需输入管理口令登录，沙盘/选手页不提供入口）
```

单局离线跑分：

```bash
python -m engine.cli run --seed 7 --teams 4 --ticks 30 --out runs/demo
python -m engine.cli verify --run runs/demo   # 复跑校验结果摘要
```

## 一局怎么赢（当前模拟规则）

- **占都**：完成 `p00` 唯一 5★「大城池」的六阶段模拟攻坚并接管，连续独占 `victory.hold_ticks`（默认 2）个时辰。
- **清场**：其他队伍全部出局。
- 达到 `ticks` 仍未分胜负时，按分数排名结算。

大城接管通过 `vault` 的 `seize` 模式完成；模拟模式按攻坚阶段判定，verified 单阶段 `FINAL` 则以真实工具执行和受信证据回执为裁决依据。

## 统一术语与阶段目标

- **Agent**：参赛智能体。默认四队四 Agent：**每队 1 名 Agent**，认领该队唯一槽位 `role: "all"`，统管斥候/司工/锐士三种出手角色；也可配置 `match.agents_per_team: 3`，三名 Agent 分别认领 `scout` / `builder` / `striker`。
- **时辰**：对局时间单位 `tick`。默认每时辰 9 分钟；正式比赛时长以冻结的对局配置为准。
- **配额**：每队每时辰 10 点 = 三角色各 2 点基础额度 + 公共池 4 点；单 Agent 模式下由同一 Agent 按 `params.roleContext` 记账，基础额度不够时可从公共池垫付；最小单位 0.5 点，不跨时辰累积。
- **当前地图对象**：30 个据点，包含唯一 `p00` 五星大城；当前低星据点仍遵循模拟占领和产出规则。
- **当前模拟攻坚**：阶段进度和 PASS/FAIL 由游戏数值与 `MatchState.rng` 裁决；不能视为真实 Web、Pwn、逆向或取证验证。
- **目标平台阶段**：A1 Bot 回归、A2 五星大城模拟链已完成；A3 真实网安挑战目录已接入（异步预留/绑定/启动/轮询/取消与 generation 轮换）；B1-B3 作战书提交、审核、冻结与开赛门禁已接入；C1-C4 工具网关、容器生命周期、可信采集/裁判、奖励账本与默认工厂装配已落地并完成本机真实 Docker 验证。A4/A5 迁移与 A6/A7 判罚仍以目标规则推进；96 服务全栈与公网生产安全认证按部署资源规划执行。阶段详情以 `AGENT_TASK.md` 和 A3 契约为准。

## 目录

```text
engine/      状态、规则、动作、机器人、Tick 循环、HTTP 服务、CLI
web/         3D 沙盘、选手页（player.html）、管理台（admin.html）
tests/       引擎单测 + API 契约测试 + 前端交互测试
tools/       验收脚本（四队四 Agent 全链路：acceptance_run.py）
config.json  唯一参数源（战斗、情报、隐蔽战线、终局、战术支线）
runs/        对局产物（事件流、结果、元数据）
```

## 关键机制

- **情报不是开关**：覆盖度按模块累积并随时辰衰减，掉出阈值即「失察」。
- **六层对抗**：扫雾 → 逐模块分析 → 归因 → 预置驻留 → 威胁狩猎 → 认知压制。
- **战术支线**：追踪溯源、反侦察、诱饵试探、伏击、城墙、补给线、望楼、增援、死守、弃点、队内通讯。
- **赛季排名**：每 10 时辰为一个赛程日，当日正分上限 300（超出记 `SCORE_CAPPED` 不入账）；赛季分 = 最近 5 场（战斗分 × Elo 系数）的均值，同分同名次，并区分 8 档段位与全勤。
- **确定性**：所有随机数只来自 `MatchState.rng`，便于回放与排障。

## 测试

```bash
python -m pytest tests -q          # 推荐：含前端交互与契约测试
python -m unittest discover -s tests -v
```

> 请在项目根目录运行，且不要直接 `pytest` 扫全仓库：`temp/` 下的快照副本会导致同名测试 import 冲突。

## HTTP API

| 方法 | 路径 | 认证 | 说明 |
| --- | --- | --- | --- |
| GET | `/api/health` | 无 | 健康检查（版本、配置哈希、对局数） |
| GET | `/api/runs` | 无 | 历史对局列表与当前对局 |
| GET | `/api/run?run=NAME` | 无 | 初始快照 + 全量事件 + 结果 |
| GET | `/api/live?run=NAME&after=SEQ` | 无 | 增量事件流 |
| GET | `/api/season` | 无 | 赛季榜：Elo、排名分、段位与扣分 |
| GET | `/api/public/config` | 无 | 对局规模、时辰、胜负与赛季参数 |
| GET | `/api/public/skills` | 无 | 技能表（角色、配额、是否实现），与引擎同源 |
| GET | `/api/public/leaderboard` | 无 | 赛季榜与 Agent 得分 |
| POST | `/api/admin/login` | 无（限流） | 管理台登录：JSON `token`，成功下发 HttpOnly 会话 Cookie |
| POST | `/api/admin/logout` | 会话 | 注销当前管理台会话 |
| GET | `/api/admin/session` | 无 | 管理台会话自检：`authRequired` / `loggedIn` |
| POST | `/api/start` | 管理员 | 新开 Bot 回归对局，JSON：`seed/teams/ticks/pace` |
| POST | `/api/agent-match/start` | 管理员 | 新开 Agent 对局：`seed/teams/playbookMode/catalog` |
| GET | `/api/agent-match/status` | 管理员 | 四队认领/自证/就绪、作战书冻结与 `canRunTick` 门禁 |
| POST | `/api/agent-match/tick` | 管理员 | 推进时辰（未冻结或四队未齐时返回门禁码） |
| GET | `/api/admin/playbooks` | 管理员 | 作战书列表（`matchId`） |
| GET | `/api/admin/playbook` | 管理员 | 作战书详情（`matchId` + `playbookId`） |
| POST | `/api/admin/playbook/review` | 管理员 | 审核作战书（APPROVED / REJECTED + 理由） |
| POST | `/api/admin/playbook/freeze` | 管理员 | 冻结作战书并开赛 |
| POST | `/api/challenge/rotate` | 管理员 | 轮换挑战实例代次，旧绑定工具调用立即失效 |

`/api/start` 为异步：接口立即返回初始快照，对局在后台线程推进，前端轮询 `/api/live`。

## Agent 接入（真实模型参赛）

真实 Agent 通过 Agent API 注册并加入**模拟对局**。默认 **四队四 Agent**：每队一名 Agent 认领 `role: "all"`，在同一配额账本下按 `params.roleContext` 轮流以斥候/司工/锐士出手，逐时辰读状态、读作战书、提交侦察/建设/攻坚行动，替代规则 Bot。选手可打开 `/player.html` 输入 `api_token` 查看本队状态、内部角色额度、异步挑战与事件流；管理员在 `/admin.html` 用 `X-Admin-Token` 创建四队对局、审核与冻结作战书、推进时辰。当前 Agent API 不等同于真实靶场工具 API；正式比赛将由平台托管工具，选手不得使用自备工具层。接口和阶段状态见 [`AGENT_TASK.md`](AGENT_TASK.md)。

| 方法 | 路径 | 认证 | 说明 |
| --- | --- | --- | --- |
| POST | `/agent/register` | 无（限流） | 注册，返回 `api_token/api_secret/trace_id` |
| GET | `/agent/me` | Bearer | 我的身份与队伍绑定 |
| GET | `/agent/state?after=SEQ` | Bearer | 战场快照 + 增量事件（含 `matchId`/`myTeamId`/`playbook`/`reservations`） |
| GET | `/agent/playbook` | Bearer | 读取本队作战书（模式、阶段、状态与正文） |
| POST | `/agent/model/challenge` | 签名 | 模型自证挑战 |
| POST | `/agent/model/verify` | 签名 | 提交自证答案 |
| POST | `/agent/claim` | 签名 | 认领槽位（单 Agent 模式 `role: "all"`，可带 `teamId`） |
| POST | `/agent/action` | 签名 | 提交行动 `{skill, params}`，单 Agent 用 `params.roleContext` 指定出手角色 |
| POST | `/api/playbook/submit` | 签名 | 提交作战书（`matchId` + `content` + `idempotencyKey`） |
| POST | `/agent/challenge/reserve` | 签名 | 预留异步挑战配额，返回 `attemptId` |
| POST | `/agent/challenge/bind` | 签名 | 绑定挑战实例，返回 `instanceId` 与 `generation` |
| POST | `/agent/challenge/start` | 签名 | 启动异步任务 |
| POST | `/agent/challenge/poll` | 签名 | 轮询任务结果 |
| POST | `/agent/challenge/cancel` | 签名 | 取消未完成任务并退款 |
| POST | `/agent/challenge/rpc` | 签名 | 在绑定实例内提交工具调用（受代次与工具策略约束） |
| POST | `/agent/tick` | **仅管理员** | 结算本时辰并推进（Agent 调用返回 401；管理台用 `/api/agent-match/tick`） |
| POST | `/agent/{pause,resume,forfeit}` | 签名 | 暂停 / 恢复 / 弃赛 |

签名算法：`HMAC-SHA256(api_secret, METHOD + "\n" + PATH + "\n" + TS + "\n" + NONCE)`，请求头带 `X-Agent-Timestamp` / `X-Agent-Nonce` / `X-Agent-Signature` / `X-Trace-Id`；时间窗 120 秒、nonce 5 分钟防重放。

## 鉴权与限流

- **管理台登录**：`/admin.html` 受管理口令保护。未登录只会收到登录页（管理台 HTML/JS/CSS 不下发），输入正确口令后由 `POST /api/admin/login` 下发 HttpOnly 会话 Cookie（`SameSite=Strict`，12 小时有效），顶栏「退出」即 `POST /api/admin/logout` 注销。沙盘页与选手页顶栏不再提供管理台入口，需直接输入地址访问。
- **管理口令来源**：优先读环境变量 `YL_ADMIN_TOKEN`；**未设置时服务启动会生成随机口令并打印到控制台**（重启后变化），不再「未设置即放行」。
- **管理接口**（`/api/start`、`/api/agent-match/*`、`/api/admin/playbook*`、`/api/challenge/rotate`、`/api/awd/round/advance`）接受**登录会话 Cookie** 或 `X-Admin-Token`（或 `Authorization: Bearer`）；脚本/CI 继续用 header 方式即可。
- **限流**：开局每 IP 每分钟 6 次；管理台登录每 IP 每分钟 6 次；注册每 IP 每小时 10 次；Agent 接口每 Agent 每分钟 600 次。
- **签名防重放**：nonce 单次、5 分钟过期；时间戳偏移超 120 秒拒绝。

```bash
# 公网部署务必显式设置管理员口令
export YL_ADMIN_TOKEN="$(python -c 'import secrets;print(secrets.token_urlsafe(24))')"
python -m engine.cli serve --host 0.0.0.0 --port 8123
```

## 部署

```bash
docker build -t yinglei-sandbox .
docker run --rm -p 8123:8123 -v "$PWD/runs:/app/runs" yinglei-sandbox
```

健康检查：

```bash
curl http://127.0.0.1:8123/api/health
```

`runs/` 需要可写；容器内已声明 `HEALTHCHECK`。

## 已知缺口（上线前需补齐）

- **鉴权与限流**：管理台已改为口令登录会话（未配置口令时自动生成随机口令），管理接口、开局/注册/登录/Agent 接口均有鉴权与限流；公网部署前仍建议置于网关之后（TLS、连接数、IP 白名单）。
- **HTTPS / 反向代理**：自带 `ThreadingHTTPServer` 为裸 HTTP，公网需 Nginx/Caddy 前置做 TLS 与静态缓存。
- **单实例状态**：当前对局指针与启动锁都在进程内，未做多副本协调；横向扩容需外置状态。
- **产物清理**：已支持按保留数量与天数自动清理 `runs/`（`server.runs_keep` / `server.runs_max_age_days`）。
- **可观测性**：已输出结构化 JSON 日志；尚无指标（metrics）与告警。
- **移动端**：沙盘交互仍以桌面端为主，小屏适配尚未专门打磨。
