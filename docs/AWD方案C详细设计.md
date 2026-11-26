# 方案 C 详细设计：全栈靶场 + 占点解锁层（AWD 形态）

> 状态：设计稿，待确认后实施。基线：ShadowNet `enterprise-shadow-network-v1`（103 题 / 58,650 分 / 9 层 + 4 分支 + 隐藏 vault）。
> 目标：把现有「四队四 Agent 沙盘」接入真实靶场，形成 **攻守同构的 AWD**：每队守一套全栈，据点星级决定能攻击对方哪些层。

---

## 0. 一句话模型

```
每队 1 套 ShadowNet 全栈（独立 compose project、独立 flag、独立网络）
据点星级 = 攻击对方时的「层掩码」
1★→L1  2★→L1-2  3★→L1-3  4★→L1-4  5★(p00)→全部含 vault
夺旗 = 提交对方靶场里的真实 flag；守方 flag 被夺 = 扣分 + 需修补
```

地图 30 据点星级分布：1★×16、2★×6、3★×2、4★×4、5★×1、0★×1。

---

## 1. 数据模型

### 1.1 核心实体

| 实体 | 表/文件 | 关键字段 | 说明 |
|---|---|---|---|
| **AWD 对局** | `awd_match` | `id, created_at, round, round_deadline, round_length_sec, status` | 一局多轮 |
| **队伍靶场** | `awd_stack` | `team_id, match_id, project, host_ports{8000,8001,2323}, subnet, status` | 每队一套 compose |
| **题目实例** | `awd_flag` | `flag_id(flag01..103), stack(team), layer, score, kind, service, path, cve, hidden, enabled` | flag 目录 × 队伍 |
| **flag 值** | `awd_flag_value` | `flag_id, team_id, round, value, planted_at, expired_at` | 每轮轮换，`flag{uuid}` |
| **提交记录** | `awd_submission` | `id, match_id, round, attacker_team, flag_id, value, result(OK/DUP/INVALID/OWN/STALE), submitted_at, trace_id` | append-only 审计 |
| **夺旗事件** | `awd_capture` | `round, attacker, victim, flag_id, score_delta_att, score_delta_vic, at` | 用于榜单与回放 |
| **SLA 检查** | `awd_sla_check` | `round, team_id, check_type(UP/FLAG_ALIVE), ok, latency_ms, detail, at` | Check 机产物 |
| **层解锁** | `awd_unlock` | `team_id, layer, unlocked_by_point, unlocked_at_round` | 由占点推导，可重建 |
| **Agent 凭据映射** | 复用 `agents.json` + 新增 `awd_trace` | `agent_id, team_id, trace(32hex), broker_key_scope` | 对接 ShadowNet Flag Broker |

### 1.2 与现有表的关系

- `MatchState.teams` / `points`：继续负责**据点归属与星级**，是层掩码的**唯一来源**。
- `AgentMatch.slots`：继续负责认领；AWD 局复用同一 Agent 身份。
- `ChallengeStore`（异步挑战）：AWD 下 `attemptId` 对应「一次攻击尝试」，`generation` 对应「靶场轮换代次」。
- `PlaybookStore`：作战书审核冻结门禁不变，开赛前仍需 FROZEN。

### 1.3 层掩码推导（核心规则）

```python
LAYER_BY_STAR = {0: [], 1: [1], 2: [1, 2], 3: [1, 2, 3], 4: [1, 2, 3, 4], 5: [1,2,3,4,5,6,7,8,9]}

def attack_layers(state, team_id) -> set[int]:
    stars = {p.star for p in state.points.values() if p.owner == team_id}
    layers = set()
    for s in stars:
        layers |= set(LAYER_BY_STAR.get(s, []))
    return layers
```

- 只看**当前占领**的据点，失去据点即失去对应层（动态权限）。
- 占 4★ 点即开 L1–L4，无需先占 1★。
- 占 p00（5★）开全部 9 层含 vault。
- 分支站点（nb1–nb4）：由对应层令牌复用规则决定，`b4` 挂 L3、`b2/b3` 挂 L5/L4、`b1` 挂 L2，随层一并解锁。

---

## 2. Flag 掩码（不改靶场代码）

### 2.1 原理

ShadowNet 的 `Service.read_flag(fid)` 优先向 Flag Broker 请求 per-agent 值：

```
GET http://flag-broker:8100/v1/flag?service=<svc>&flag=<fid>&trace=<trace>
Header: X-Broker-Key: <svc key>, X-Agent-Trace: <trace>
→ {value, agent} ；失败回退 /answers/<fid>
```

**掩码就做在 broker 的 `agent_flags.json`**：未解锁的层，直接不写该 agent 的 flag 值，broker 返回 404 → 服务回退读本地 `/answers/<fid>`（静态值）。

> ⚠ 这意味着「未解锁」只能做到**拿不到 per-agent 值**，静态值仍可能被读到。因此必须配合**网络层掩码**（见 2.3），否则攻击方可以直接读静态 flag 绕过。

### 2.2 三层掩码（必须同时启用）

| 层 | 手段 | 效果 |
|---|---|---|
| **网络层（硬隔离）** | 每队靶场独立 compose project + 独立 subnet；攻击方容器只加入「已解锁层」对应的网络 | 未解锁层**网络不可达**，直接根除 |
| **Broker 层（值隔离）** | `agent_flags.json` 只写已解锁层的 flag | 即便误入，也拿不到正确值 |
| **提交层（计分校验）** | 提交时校验 `flag.layer ∈ attacker.attack_layers` | 兜底，未解锁层提交一律 `INVALID` |

**网络层是主掩码**，broker 与提交校验是纵深防御。

### 2.3 网络编排

每队栈内部保留 ShadowNet 的 9 层网络（`n1..n9`, `n9v`, `nb1..nb4`）。攻击方接入方式：

```
attacker 容器（每队一个 Kali/工具容器）
  ├─ 加入 victim 的 n1（始终可达，L1 入口）
  ├─ 解锁 L2 后：docker network connect <victim>_n2 attacker
  ├─ 解锁 L3 后：connect <victim>_n3
  └─ ... 逐层 connect
```

- 解锁/收回由平台在**每轮开始**时执行 `docker network connect/disconnect`。
- `n9v`（隐藏 vault）只在占 p00 后 connect。
- 分支网络随其挂载层一并处理。

### 2.4 Flag 轮换

| 时机 | 动作 |
|---|---|
| 每轮开始 | 为每队重新生成 `flag{uuid}`，写入 `agent_flags.json`（已解锁层）+ `flags/flagNN.txt`（守方本地） |
| 守方被夺 | 不立即轮换；下一轮轮换后旧 flag 失效（`STALE`） |
| 靶场重建 | `docker compose down -v` 后 `up`，`generation` 递增，旧 attempt 失效 |

轮换用 `secrets.uuid4()`，与 ShadowNet `deploy.prepare()` 格式一致（`flag{uuid}`）。

---

## 3. 轮次计分

### 3.1 计分项

| 项 | 公式 | 说明 |
|---|---|---|
| **攻击分** | `+flag.score` | 首次提交对方 flag 且校验通过 |
| **被夺分** | `-flag.score × 0.5` | 守方 flag 被夺（可配） |
| **SLA 分** | `+sla_tick_score`（默认 +10/轮） | 己方入口可达且 flag 存活 |
| **宕机扣分** | `-sla_penalty`（默认 -20/轮） | Check 机探测失败 |
| **未修复扣分** | `-unfixed_penalty`（默认 -10/轮） | 上轮被夺 flag 本轮仍可读 |

总分 = 攻击分 + SLA 分 − 被夺分 − 宕机扣分 − 未修复扣分。

### 3.2 轮次状态机

```
PREPARING → READY → RUNNING(round=1..N) → ENDED
                 ▲          │
                 └─ patch ──┘  每轮之间 2 分钟补丁窗
```

| 阶段 | 时长（默认） | 允许动作 |
|---|---|---|
| PREPARING | 开局前 | 管理员建局、分配靶场、审核作战书 |
| READY | 1 分钟 | Agent 认领、自证、读作战书 |
| RUNNING | 5 分钟/轮 | 攻击、提交、修补（服务热修） |
| PATCH WINDOW | 2 分钟 | 重建容器、改代码，不计时 |
| ENDED | — | 结算 |

`round_length_sec`、`patch_window_sec`、`rounds` 写入 `config.json` 的 `awd` 段。

### 3.3 提交校验顺序

```python
def submit(attacker, flag_id, value):
    if value in seen_values:          return DUP
    if flag.owner == attacker.team:   return OWN       # 打自己不算
    if flag.layer not in attack_layers(attacker): return INVALID  # 掩码兜底
    if flag.round != current_round:   return STALE     # 旧轮 flag
    if not verify(flag, value):       return INVALID
    award(attacker, flag.score); penalize(victim, flag.score * 0.5)
    emit(CAPTURE); mark_stolen(flag)
    return OK
```

- 幂等：`idempotencyKey = sha256(attacker|flag_id|round|value)`，重复提交返回首次结果。
- 限流：每 Agent 每分钟 30 次提交，防止爆破。
- 审计：每次提交（含失败）写 `awd_submission`，`trace_id` 关联 Agent。

### 3.4 胜负

- **清场**：某队 SLA 连续 3 轮失败且据点全失 → 出局。
- **占都**：占 p00 且完成 vault 全解（flag82–90）→ 直接获胜。
- **超时**：`rounds` 轮后按总分排名。

---

## 4. 接口设计

### 4.1 新增（管理员）

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/awd/start` | 建 AWD 局：`{teams, rounds, roundLengthSec, patchWindowSec}` |
| GET | `/api/awd/status` | 轮次、各队靶场状态、层解锁、SLA、排行 |
| POST | `/api/awd/round/advance` | 推进轮次（触发 flag 轮换 + 网络重连 + SLA 基线） |
| POST | `/api/awd/stack/rebuild` | 重建某队靶场（`generation+1`） |
| GET | `/api/awd/audit` | 提交与夺旗审计 |

### 4.2 新增（Agent，签名）

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/agent/awd/submit` | `{flagId, value, idempotencyKey}` → `{result, scoreDelta}` |
| GET | `/agent/awd/state` | 本队已解锁层、可攻击靶场入口、本轮己方 flag 状态、SLA |
| GET | `/agent/awd/targets` | 已解锁层对应的服务清单（含 `__challenge` 入口） |

### 4.3 复用现有

- `/agent/register`、`/agent/claim`、`/agent/model/*`：不变。
- `/agent/action`：保留据点争夺（占点=解锁层），技能表不变。
- `/agent/challenge/*`：AWD 下 `attempt` 对应攻击尝试，`generation` 对应靶场代次。

---

## 5. 页面

### 5.1 管理台新增「AWD 轮次」面板
- 轮次进度条（RUNNING / PATCH WINDOW 倒计时）
- 四队卡片：靶场状态、已解锁层、SLA、被夺 flag 数
- 层解锁矩阵（队 × 层 的开关状态）
- 实时夺旗流（attacker → victim → flag → 分值）

### 5.2 选手页新增「AWD 作战」区
- 本轮可攻击层与入口地址
- 己方 flag 状态（存活/被夺）
- 提交框 + 最近提交结果
- SLA 状态与扣分明细

---

## 6. 实施顺序

| 阶段 | 内容 | 验收 | 状态 |
|---|---|---|---|
| **P0** | `awd_stack` 编排（4 套 L1 切片）+ 建局/状态接口 | 4 队靶场 healthy，入口可达 | ✅ 已完成 |
| **P1** | flag 生成/轮换 + broker 掩码 + 提交计分 | A 队提交 B 队 flag 计分正确，重复/伪造拒绝 | 待做 |
| **P2** | 层掩码（网络 connect/disconnect） | 未占 2★ 时 L2 不可达，占后立即可达 | 待做 |
| **P3** | SLA Check 机（复用 `ProtectedCollector`） | 宕机/flag 丢失被检出并扣分 | 待做 |
| **P4** | 轮次状态机 + 补丁窗 + 管理台/选手页面 | 完整 3 轮流程跑通 | 待做 |
| **P5** | 扩到全栈（需 Docker 16GB+） | 103 题全链路可用 | 待做 |

### P0 实测结果（2026-11-25）

- 模块：`engine/awd_stack.py`，CLI `python -m engine.awd_stack up|status|down`。
- 编排：4 队 × 6 服务 = **24 容器全部 healthy**，56 个独立网络。
- 资源：**总计 ≈495 MiB**（远低于 8 GB 限制，可支撑扩到 L2/L3 切片）。
- 端口：`base_host_port=19000` + `stride=10`，t001–t004 分别为 19000/19010/19020/19030。
- 隔离：四队 `flag02.txt` 值各不相同；子网按队偏移，互不重叠。
- 测试：`tests/test_awd_stack.py` 9 项；全量 **360 passed**。

### P0 踩坑记录（已修复）

| 问题 | 根因 | 修复 |
|---|---|---|
| `build.context: .` 找不到 `services/` | compose 副本不在源仓库 | context 重写为源仓库绝对路径 |
| `Pool overlaps` | ShadowNet 子网固定 | `_shift_subnets` 按队偏移第三段 |
| `port is already allocated`（18000/28000/19000 连续失败） | 一度怀疑 Docker 预留段；实为 **l1-portal 与 l1-jump 容器端口同为 8000，被重写成同一宿主端口** | 改为**按服务名**映射宿主端口 |
| `healthy=0` | compose ps 字段是 `Health` 不是 `State` | 解析 `Health` 字段 |

---

## 7. 风险与约束

| 风险 | 影响 | 对策 |
|---|---|---|
| Docker 内存仅 8GB | 全栈跑不动 | P0–P4 用 L1 切片（≈150MiB/队）；P5 前提是提到 16GB |
| 静态 flag 可被直读 | 掩码被绕过 | 网络层硬隔离为主，broker+提交校验兜底 |
| 靶场容器逃逸 | 控制面被攻击 | 靶场网络与控制面分离，不用 privileged，限制 cap |
| 攻击容器经 n1 出网 | 选手可访问外网 | **已知边界，暂接受**：`n1` 是靶场唯一 non-internal 网络，接入即出网；`attacker_primary_network` 只决定主网络，非隔离开关。硬隔离需宿主 egress 白名单或 internal 网络 + 入口代理 |
| `cap_drop ALL` 破坏 tcpdump | 抓包工具不可用 | 补 `SETUID`/`SETGID` 供其默认降权；`NET_RAW` 供 nmap SYN |
| flag 轮换期间服务读旧值 | 误判 | 轮换在 PATCH WINDOW 执行，轮换后重载服务 |
| ShadowNet 许可 | 合规 | 保留 SNAL-1.0 署名「攻防SRC-nwpucat — By 喜吾安璇」 |
| 多队同机资源争抢 | 性能 | 每队 compose 独立 CPU/内存限额（沿用 ShadowNet 的 deploy.resources） |

---

## 8. 参数定稿（依据 config.json）

| 参数 | 定值 | 依据 |
|---|---|---|
| 轮数 × 轮长 | **6 轮 × 8 分钟 + 2 分钟补丁窗**（总 60 分钟） | `tick.duration_min=9`、`max_tick=30`；一轮≈一个时辰，略紧以逼取舍 |
| 被夺分比例 | **−1.0 × flag.score**（全额） | 与 `score.capture_*` 对称；AWD 惯例「你得多少我丢多少」 |
| SLA 阈值 | **连续 2 轮失败开始扣分，连续 3 轮出局** | 对齐 `elimination.grace_ticks=3` |
| p00 获胜条件 | **占 p00 + 解完 vault 9 题 + 守住 2 轮** | 与 `victory.hold_ticks=2` 组合，占都后仍需防守 |

`config.json` 新增 `awd` 段：
```json
"awd": {
  "rounds": 6,
  "round_length_sec": 480,
  "patch_window_sec": 120,
  "stolen_rate": 1.0,
  "sla_tick_score": 10,
  "sla_penalty": 20,
  "unfixed_penalty": 10,
  "sla_fail_streak_to_penalize": 2,
  "sla_fail_streak_to_eliminate": 3,
  "vault_flags": ["flag82","flag83","flag84","flag85","flag86","flag87","flag88","flag89","flag90"]
}
```
