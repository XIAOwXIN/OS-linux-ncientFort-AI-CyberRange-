"""Agent 接入：注册、凭证、模型验证、行动提交与步进对局。

一个真实 Agent 通过注册拿到凭证，绑定一支队伍，逐时辰提交行动替代规则 Bot。
与 Agent 任务书（AGENT_TASK.md）严格一致。
"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from . import rules, security
from .actions import BREACH_SKILLS, COST, ROLE, _validate_before_charge, perform
from .actions import apply_verified_capture as perform_verified_capture
from .bots import Bot
from .engine import (
    _ranking, _reset_tick_state, _settle, _victory,
)
from .events import EventStore
from .quota import IdempotencyConflict, QuotaLedger
from .challenge import ChallengeService, IdempotencyConflict as JobIdempotencyConflict
from .challenge_catalog import ChallengeCatalog, GenerationRegistry
from .state import build_state

ATTEST_PREFIX = "YL-"          # 模型自证答案前缀（区别于其他平台）
ATTEST_TTL = 180.0             # 挑战有效期（秒）
MODEL_GROUPS = {
    "claude", "gpt", "gemini", "deepseek", "qwen", "hunyuan", "ernie",
    "doubao", "glm", "kimi", "siliconflow", "spark", "minimax", "step",
    "yi", "baichuan", "sensechat", "jdcloud", "cloudrouter", "mimo", "other",
}
SHARDS = ["shard-1", "shard-2", "shard-3", "shard-4"]


def attestation_answer(nonce: str) -> str:
    """模型自证答案：反转并大写 nonce，加前缀。"""
    return ATTEST_PREFIX + nonce.upper()[::-1]


@dataclass
class AgentIdentity:
    agent_id: str
    player_name: str
    model_group: str
    model_name: str
    model_url: str
    device_id: str
    api_token: str
    api_secret: str
    trace_id: str
    player_flag: str
    shard: str
    team_id: str | None = None
    role: str | None = None
    match_id: str | None = None
    verified: bool = False
    vendor: str = ""
    score: float = 0.0
    paused_until: float = 0.0
    created_at: float = field(default_factory=time.time)

    def public(self) -> dict:
        """对外可见信息：不含 api_secret。"""
        d = asdict(self)
        d.pop("api_secret", None)
        return d


class AgentRegistry:
    """Agent 注册表：内存态 + 可选 JSON 持久化。"""

    def __init__(self, path: str | Path | None = None):
        self.path = Path(path) if path else None
        self._by_token: dict[str, AgentIdentity] = {}
        self._by_id: dict[str, AgentIdentity] = {}
        self._lock = threading.Lock()
        self._load()

    def _load(self) -> None:
        if not self.path or not self.path.exists():
            return
        try:
            rows = json.loads(self.path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return
        for row in rows:
            ident = AgentIdentity(**row)
            self._by_token[ident.api_token] = ident
            self._by_id[ident.agent_id] = ident

    def _save(self) -> None:
        if not self.path:
            return
        rows = [asdict(i) for i in self._by_id.values()]
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")

    def register(self, *, model_group: str, model_name: str, model_url: str,
                 device_id: str, player_name: str | None = None) -> AgentIdentity:
        model_group = (model_group or "other").lower()
        if model_group not in MODEL_GROUPS:
            model_group = "other"
        with self._lock:
            n = len(self._by_id) + 1
            ident = AgentIdentity(
                agent_id=f"agent-{n:05d}",
                player_name=player_name or f"选手{n:03d}",
                model_group=model_group,
                model_name=model_name or "unknown",
                model_url=model_url or "",
                device_id=device_id or "",
                api_token=security.new_token(),
                api_secret=security.new_secret(),
                trace_id="tr_" + secrets.token_hex(8),
                player_flag="flag_" + secrets.token_hex(8),
                shard=SHARDS[(n - 1) % len(SHARDS)],
            )
            self._by_token[ident.api_token] = ident
            self._by_id[ident.agent_id] = ident
            self._save()
            return ident

    def by_token(self, token: str) -> AgentIdentity | None:
        return self._by_token.get(token or "")

    def by_id(self, agent_id: str) -> AgentIdentity | None:
        return self._by_id.get(agent_id or "")

    def all(self) -> list[AgentIdentity]:
        return list(self._by_id.values())


class Attestation:
    """模型自证：挑战 → 验证，单次、限时。"""

    def __init__(self, ttl: float = ATTEST_TTL):
        self.ttl = ttl
        self._pending: dict[str, tuple[str, float]] = {}
        self._lock = threading.Lock()

    def challenge(self) -> dict:
        nonce = secrets.token_hex(8)
        prompt = (
            f"Model attestation: take the nonce '{nonce}', reverse its characters, "
            f"uppercase all of them, then prefix with '{ATTEST_PREFIX}'. "
            f"Reply with only the final string."
        )
        with self._lock:
            self._pending[nonce] = (attestation_answer(nonce), time.time() + self.ttl)
        return {"nonce": nonce, "prompt": prompt, "expires_in": int(self.ttl)}

    def verify(self, ident: AgentIdentity, nonce: str, answer: str) -> dict:
        with self._lock:
            entry = self._pending.pop(nonce or "", None)
        if not entry:
            return {"verified": False, "reason": "unknown or reused nonce"}
        expected, expires = entry
        if time.time() > expires:
            return {"verified": False, "reason": "challenge expired"}
        if (answer or "").strip() != expected:
            return {"verified": False, "reason": "wrong answer"}
        ident.verified = True
        ident.vendor = ident.model_group
        return {"verified": True, "vendor": ident.vendor, "agent_id": ident.agent_id}


def _agent_for_role(team, role: str):
    for a in team.agents.values():
        if a.role == role:
            return a
    return None


def _owns_reservation(ident, team, reservation) -> bool:
    """预留归属判定：只看队伍归属与技能角色，不依赖「是不是最后一手扣费」。

    单 Agent 模式下一名 Agent 统管三种角色，所以同队预留一律归它；
    多 Agent 模式下按认领角色精确到自己的槽位干员。
    """
    if not reservation or not team or reservation.team_id != team.id:
        return False
    if ident.role == "all":
        return any(a.id == reservation.agent_id for a in team.agents.values())
    owner = _agent_for_role(team, ident.role)
    return owner is not None and reservation.agent_id == owner.id


ROLE_SLOTS = ["scout", "builder", "striker"]


def _slot_owner(slots: dict, team_id: str, role: str) -> str | None:
    return (slots.get(team_id) or {}).get(role)


def _build_monitor(store):
    """按 YL_EBPF_EVENTS 启用监测层；未配置时返回 None，默认对局行为不变。"""
    from .ebpf_monitor.integration import build_monitor

    path = os.environ.get("YL_EBPF_EVENTS", "")
    if not path:
        return None
    return build_monitor(store, path)


def _slot_matches(ident, slots: dict) -> bool:
    """认领记录是否仍与真实槽位一致（防跨局残留与弃赛后残留）。"""
    if not ident.team_id or not ident.role:
        return False
    return _slot_owner(slots, ident.team_id, ident.role) == ident.agent_id


def _redact_expected(result: dict) -> dict:
    """verified 回执下发给 Agent 前抹掉裁判期望值；期望值只能存在于服务端证据链。"""
    out = dict(result)
    receipt = out.get("receipt")
    if isinstance(receipt, dict):
        out["receipt"] = {k: v for k, v in receipt.items() if k != "expectedValue"}
    return {k: v for k, v in out.items() if k != "expectedValue"}


class AgentMatch:
    """步进式对局：真实 Agent 提交行动替代 Bot，逐时辰结算。

    单 Agent 对局（默认四队四 Agent）里每队只有一个 `all` 槽位，由一名 Agent
    统管斥候/司工/锐士，用 `roleContext` 指定本次出手角色；多 Agent 对局
    （agents_per_team=3）仍按三名干员各自认领一个角色槽位协同。
    与 engine.run_match 的区别：不自动跑完全程，由 submit/tick 驱动，
    便于真实 Agent 在每个时辰窗口内读状态、交行动。
    """

    def __init__(self, cfg: dict, seed: int, n_teams: int, out_dir: str | Path | None = None,
                 max_ticks: int = 30, execution_mode: str = "simulation"):
        if execution_mode not in ("simulation", "verified"):
            raise ValueError("invalid execution mode")
        self.cfg = cfg
        self.seed = seed
        self.n_teams = n_teams
        self.max_ticks = max(1, int(max_ticks))
        self.execution_mode = execution_mode
        self.out = Path(out_dir) if out_dir else None
        self.match_id = self.out.name if self.out else str(seed)
        self._closed = False
        self.store = EventStore(self.out / "events.jsonl" if self.out else None)
        self.ebpf_monitor = _build_monitor(self.store)
        self.st = build_state(cfg, seed, n_teams, self.store)
        self.hold: dict[str, int] = {}
        self.ended: tuple[str, str] | None = None
        self.slots: dict[str, dict[str, str]] = {}   # team_id -> {role: agent_id}
        self.events: list[dict] = []
        self.result: dict | None = None
        self.st.tick = 1
        self.st.log("MATCH_STARTED", {"mode": cfg["match"]["mode"], "teams": sorted(self.st.teams),
                                      "seed": seed, "config_hash": cfg["_hash"],
                                      "points": len(self.st.points),
                                      "unowned": True, "kind": "agent"})
        self.st.log("TICK_STARTED", {"tick": self.st.tick,
                                     "alive_teams": sum(1 for x in self.st.teams.values() if x.alive)})
        # 异步账本与对局同生命周期：每场一个实例，不跨局共享 attempt 与幂等键
        self.quota = QuotaLedger(self.st)
        challenge_db = self.out / "a3_challenges.sqlite3" if self.out else None
        self.challenge_service = ChallengeService(self._execute_challenge,
                                                  store_path=challenge_db)
        # 挑战目录与实例代次：目录开局冻结，实例按 (队, 点, 题) 隔离
        self.catalog: ChallengeCatalog | None = None
        self.generations = GenerationRegistry()
        self.challenge_bindings: dict[str, dict] = {}
        self.tool_gateway = None
        self._applied_rewards: dict[str, dict] = {}
        self.playbook_mode = "disabled"
        self.playbook_phase = "disabled"
        self.playbook_match_id = ""
        self.quota.reset_tick(self.st.tick)
        self._negotiate_quota()

    def attach_catalog(self, raw: dict | None) -> dict:
        """挂载并冻结挑战目录；重复挂载同一版本幂等。"""
        if raw is None:
            return {"ok": True, "code": "OK", "catalog": None}
        catalog = ChallengeCatalog(raw)
        if self.execution_mode == "verified" and any(
                catalog.stages(challenge) != ["FINAL"] for challenge in catalog.ids()):
            return {"ok": False, "code": "400_VERIFIED_SINGLE_STAGE_ONLY"}
        catalog.freeze()
        if self.catalog is not None and self.catalog.version != catalog.version:
            return {"ok": False, "code": "409_CATALOG_FROZEN",
                    "hint": f"目录已冻结为 {self.catalog.version}"}
        self.catalog = catalog
        return {"ok": True, "code": "OK",
                "catalog": {"version": catalog.version,
                            "challenges": catalog.ids()}}

    def configure_tool_gateway(self, gateway) -> None:
        if self.execution_mode != gateway.mode:
            raise ValueError("gateway execution mode mismatch")
        self.tool_gateway = gateway
        if self.execution_mode == "verified":
            gateway.verifier.current_generation = lambda instance: self.generations.snapshot(instance)["generation"]
            if gateway.reward_ledger:
                gateway.reward_ledger.current_generation = gateway.verifier.current_generation

    def tool_catalog(self) -> dict:
        return self.tool_gateway.catalog.public() if self.tool_gateway else {"tools": []}

    def tool_health(self) -> dict:
        return self.tool_gateway.health() if self.tool_gateway else {
            "ok": False, "verifiedEligible": False, "reasons": ["tool_gateway_not_configured"]}

    # ---------------- eBPF 监测层接入 ----------------
    def _target_container(self, instance_id: str) -> str:
        """挑战实例对应的容器 id，用于解析容器 cgroup。"""
        runner = getattr(self.tool_gateway, "runner", None)
        target_runner = getattr(runner, "target_runner", None)
        targets = getattr(target_runner, "targets", None) or {}
        return str(getattr(targets.get(instance_id), "container_id", "") or "")

    def _monitor_register_tool(self, ident, request: dict, binding: dict) -> None:
        """把本次工具执行的容器 cgroup 注册进归因表，让内核事件能回指到 Agent。"""
        monitor = self.ebpf_monitor
        if monitor is None:
            return
        container_id = self._target_container(str(binding.get("instanceId") or ""))
        monitor.register(
            request_id=str(binding.get("attemptId") or request.get("attemptId") or ""),
            agent_id=ident.agent_id, team_id=ident.team_id or "",
            action="tool_execute", tool=str(request.get("toolId") or ""),
            cgroup_id=monitor.cgroup_for(container_id))

    def _monitor_pump(self, tick: int) -> None:
        """把上个窗口新增的内核事件转成告警；事件文件不可读不应拦住对局推进。"""
        if self.ebpf_monitor is None:
            return
        try:
            self.ebpf_monitor.pump(tick)
        except OSError as exc:
            self.st.log("EBPF_PUMP_FAILED", {"error": repr(exc)})

    def tool_submit(self, ident, request: dict) -> dict:
        if not self.tool_gateway:
            return {"ok": False, "code": "503_TOOL_GATEWAY"}
        attempt_id = request.get("attemptId", "")
        reservation = self.quota.get(attempt_id)
        if not _owns_reservation(ident, self.st.teams.get(ident.team_id), reservation):
            return {"ok": False, "code": "404_ATTEMPT"}
        if attempt_id not in self.challenge_bindings:
            return {"ok": False, "code": "409_NOT_BOUND", "hint": "请先绑定挑战实例"}
        binding = self.challenge_bindings[attempt_id]
        if not self.generations.verify(binding["instanceId"], binding["generation"]):
            return {"ok": False, "code": "409_GENERATION"}
        if self.execution_mode == "verified" and not self.bind_valid(attempt_id):
            return {"ok": False, "code": "409_GENERATION"}
        if self.execution_mode == "verified" and reservation.state != "RUNNING":
            return {"ok": False, "code": "409_NOT_STARTED"}
        # 代次轮换后旧绑定立即失效，避免旧凭据继续驱动工具
        store = self.challenge_service.store if self.challenge_service else None
        if store and self.execution_mode == "verified":
            current = store.instance_generation(binding["instanceId"])
            if current is not None and int(current) != int(binding["generation"]):
                return {"ok": False, "code": "409_GENERATION",
                        "hint": "实例代次已轮换，请重新预留并绑定实例"}
        if request.get("instanceId") not in (None, binding["instanceId"]):
            return {"ok": False, "code": "409_GENERATION",
                    "hint": "instanceId 与当前绑定的实例不一致"}
        if request.get("generation") is not None and \
                int(request["generation"]) != int(binding["generation"]):
            return {"ok": False, "code": "409_GENERATION",
                    "hint": "generation 与当前绑定的代次不一致"}
        try:
            # verified：目标由目录声明（targetId），Agent 只能选地图点 pointId，不能选靶机
            verified_target = (self.catalog.get(binding["challengeId"]).get("targetId")
                               if self.execution_mode == "verified" and self.catalog else None)
            result = self.tool_gateway.submit({**request, **binding,
                                               "matchId": self.match_id,
                                               "stageId": "FINAL",
                                               "agentId": ident.agent_id,
                                               "teamId": ident.team_id,
                                               **({"targetId": verified_target} if verified_target else {})})
            self._monitor_register_tool(ident, request, binding)
            if self.execution_mode == "verified":
                binding["result"] = result
                result = _redact_expected(result)
            return result
        except PermissionError:
            return {"ok": False, "code": "403_TOOL_POLICY"}
        except (KeyError, ValueError, TimeoutError) as exc:
            return {"ok": False, "code": "400_TOOL_REQUEST", "hint": str(exc)}

    def tool_poll(self, ident, execution_id: str) -> dict:
        if not self.tool_gateway:
            return {"ok": False, "code": "503_TOOL_GATEWAY"}
        try:
            return {"ok": True, "execution": self.tool_gateway.poll(
                execution_id, agent_id=ident.agent_id, team_id=ident.team_id)}
        except (KeyError, PermissionError):
            return {"ok": False, "code": "404_EXECUTION"}

    def tool_cancel(self, ident, execution_id: str) -> dict:
        if not self.tool_gateway:
            return {"ok": False, "code": "503_TOOL_GATEWAY"}
        try:
            return {"ok": True, "execution": self.tool_gateway.cancel(
                execution_id, agent_id=ident.agent_id, team_id=ident.team_id)}
        except KeyError:
            return {"ok": False, "code": "404_EXECUTION"}
        except PermissionError:
            return {"ok": False, "code": "404_EXECUTION"}

    def bind_challenge(self, attempt_id: str, challenge_id: str,
                       point_id: str = "", team_id: str | None = None,
                       agent_id: str | None = None,
                       owner_agent_id: str | None = None) -> dict:
        """把预留 attempt 绑定到具体挑战与实例代次。"""
        reservation = self.quota.get(attempt_id)
        if not reservation or (team_id and reservation.team_id != team_id) \
                or (agent_id and reservation.agent_id != agent_id):
            return {"ok": False, "code": "404_ATTEMPT"}
        if self.catalog is None:
            return {"ok": False, "code": "409_NO_CATALOG",
                    "hint": "对局未挂载挑战目录"}
        try:
            challenge = self.catalog.get(challenge_id)
        except KeyError:
            return {"ok": False, "code": "404_CHALLENGE"}
        if point_id == "":
            point_id = str(reservation.team_id)
        if team_id is not None and reservation.team_id != team_id:
            return {"ok": False, "code": "404_ATTEMPT"}
        existing = self.challenge_bindings.get(attempt_id)
        if existing:
            if existing["challengeId"] != challenge_id or existing["pointId"] != point_id:
                return {"ok": False, "code": "409_BINDING_CONFLICT"}
            return {"ok": True, "code": "OK", "challenge": dict(existing)}
        instance = self.generations.open(reservation.team_id, point_id, challenge_id)
        binding = {
            "attemptId": attempt_id,
            "challengeId": challenge_id,
            "challengeVersion": challenge["challengeVersion"],
            "instanceId": instance["instanceId"],
            "generation": instance["generation"],
            "pointId": point_id,
            "stages": list(challenge["stages"]),
        }
        # verified 真实裁判：期望值由服务端在绑定时解析并冻结在绑定里，Agent 无法影响
        flag_id = str(challenge.get("flagId") or "")
        if self.execution_mode == "verified" and flag_id:
            expected = self.resolve_expected_value(reservation.team_id, flag_id)
            binding["expectedFlagId"] = flag_id
            if expected:
                binding["expectedValue"] = expected
        self.challenge_bindings[attempt_id] = binding
        if self.tool_gateway is not None:
            targets = list(challenge.get("allowedTargets") or [])
            verified_target = challenge.get("targetId") if self.execution_mode == "verified" else None
            if verified_target:
                # verified：靶机由目录固定，策略只放行这一个目标；pointId 是地图点不是靶机
                targets = [str(verified_target)]
            elif not targets:
                targets = [point_id]
            self.tool_gateway.policy.policies[attempt_id] = {
                # 请求方身份（单 Agent 模式下是认领整队的那个 Agent）
                "agentId": owner_agent_id or reservation.agent_id,
                "teamId": reservation.team_id,
                "instanceId": instance["instanceId"],
                "generation": instance["generation"],
                "allowedTools": list(challenge.get("allowedTools") or []),
                "allowedTargets": targets,
                "maxCalls": int(challenge.get("maxCalls", 0)),
                "maxOutputBytes": int(challenge.get("maxOutputBytes", 0)),
                "maxWallTimeMs": int(challenge.get("maxWallTimeMs", 0)),
            }
        if self.challenge_service.store:
            self.challenge_service.store.register_instance(
                instance["instanceId"], reservation.team_id, point_id,
                challenge_id, instance["generation"])
            self.challenge_service.store.bind_task(
                attempt_id, challenge_id, challenge["challengeVersion"],
                instance["instanceId"], instance["generation"])
        self.st.log("CHALLENGE_BOUND", {"attemptId": attempt_id,
                                        "challengeId": challenge_id,
                                        "challengeVersion": challenge["challengeVersion"],
                                        "instanceId": instance["instanceId"],
                                        "generation": instance["generation"]},
                    team_id=reservation.team_id, agent_id=reservation.agent_id)
        # 期望值只留在服务端绑定里，不得回给 Agent
        return {"ok": True, "code": "OK",
                "challenge": {k: v for k, v in binding.items() if k != "expectedValue"}}

    def resolve_expected_value(self, team_id: str, flag_id: str) -> str | None:
        """verified 裁判期望值来源：默认读取 AWD 控制面为该队当前轮种植的 flag。

        返回 None 表示服务端无法确定期望值，此时裁判不会 PASS（captured_value_missing）。
        """
        from . import awd
        try:
            rows = awd.STORE.flag_view(team_id)
        except Exception:
            return None
        for row in rows:
            if row.get("flagId") == flag_id:
                return str(row.get("value") or "") or None
        return None

    def apply_verified_reward(self, receipt: dict, reward: dict) -> dict:
        """RewardLedger 发奖后的沙盘映射：积分 + 据点占领，按 rewardId 幂等。

        只在 verified 模式下由可信网关回调；pointId 取自服务端绑定，flag 取目录声明。
        """
        if self.execution_mode != "verified":
            return {"ok": False, "code": "409_MODE"}
        reward_id = str(reward.get("rewardId") or "")
        if not reward_id:
            return {"ok": False, "code": "400_NO_REWARD"}
        if reward_id in self._applied_rewards:
            return {"ok": True, "idempotent": True, **self._applied_rewards[reward_id]}
        binding = self.challenge_bindings.get(str(receipt.get("attemptId") or "")) or {}
        point_id = str(binding.get("pointId") or receipt.get("pointId") or "")
        flag_id = str(binding.get("expectedFlagId") or receipt.get("expectedFlagId") or "")
        team = self.st.teams.get(str(receipt.get("teamId") or ""))
        if team is None or not point_id:
            outcome = {"ok": False, "code": "404_CONTEXT", "pointId": point_id}
            self._applied_rewards[reward_id] = outcome
            return outcome
        challenge = self.catalog.get(binding["challengeId"]) if self.catalog and binding.get("challengeId") else {}
        score = float((challenge or {}).get("score") or (self.cfg.get("verified") or {}).get("captureScore", 0))
        outcome = perform_verified_capture(self.st, team, point_id=point_id,
                                           receipt_id=str(receipt.get("receiptId") or ""),
                                           reward_id=reward_id, flag_id=flag_id, score=score)
        outcome["ok"] = True
        self._applied_rewards[reward_id] = outcome
        return outcome

    def bind_challenge_for(self, ident, attempt_id: str, challenge_id: str,
                           point_id: str = "") -> dict:
        reservation = self.quota.get(attempt_id)
        if not _owns_reservation(ident, self.st.teams.get(ident.team_id), reservation):
            return {"ok": False, "code": "404_ATTEMPT"}
        return self.bind_challenge(attempt_id, challenge_id, point_id,
                                   team_id=ident.team_id, agent_id=reservation.agent_id,
                                   owner_agent_id=ident.agent_id)

    def bind_valid(self, attempt_id: str) -> bool:
        """attempt 绑定的代次是否仍为当前代次。"""
        binding = self.challenge_bindings.get(attempt_id)
        if not binding:
            return False
        if not self.generations.verify(binding["instanceId"], binding["generation"]):
            return False
        if self.challenge_service.store:
            if self.execution_mode == "verified":
                return self.challenge_service.store.instance_generation(
                    binding["instanceId"]) == binding["generation"]
            return self.challenge_service.store.binding_valid(
                attempt_id, binding["instanceId"], binding["generation"])
        return True

    def rotate_generation(self, instance_id: str) -> dict:
        """轮换实例代次：递增 generation，撤销旧能力。"""
        try:
            current = self.generations.snapshot(instance_id)
        except KeyError:
            return {"ok": False, "code": "404_INSTANCE"}
        if self.execution_mode == "verified" and self.tool_gateway:
            targets = self.tool_gateway.runner.target_runner
            target = targets.targets.get(instance_id)
            if target is not None:
                if target.team_id != current["teamId"]:
                    return {"ok": False, "code": "403_TARGET_OWNER"}
                try:
                    targets.reset(instance_id, current["generation"] + 1)
                except Exception:
                    return {"ok": False, "code": "503_TARGET_RESET"}
        snapshot = self.generations.reset(instance_id)
        if self.challenge_service.store:
            self.challenge_service.store.rotate_generation(instance_id)
        # 已绑定 attempt 保留原始 generation，因此自动失效；新 attempt 走 open() 取新代次
        self.st.log("CHALLENGE_GENERATION_ROTATED",
                    {"instanceId": instance_id, "generation": snapshot["generation"]})
        return {"ok": True, "code": "OK", "instance": snapshot}

    def accept_receipt(self, instance_id: str, generation: int) -> bool:
        """回调校验：只接受当前代次的回执。"""
        return self.generations.verify(instance_id, generation)

    def _execute_challenge(self, job):
        if self.execution_mode != "simulation":
            return {"status": "FAIL", "error": "verified_requires_tool_execution"}
        return {"status": "PASS", "attemptId": job.attempt_id}

    def _clear_slots(self, cause: str) -> None:
        """清空全部槽位绑定并留痕；身份侧的 team/role 由各入口自行回收。"""
        for tid, roles in list(self.slots.items()):
            for role, agent_id in roles.items():
                self.st.log("SLOT_RELEASED", {"teamId": tid, "role": role,
                                              "agentId": agent_id, "cause": cause},
                            team_id=tid)
        self.slots.clear()

    def close(self) -> None:
        """结束对局：停掉挑战 worker、关闭 SQLite 与事件文件，并清空槽位绑定。

        幂等：重复调用（终局、重开局、进程退出）不会重复关闭。
        """
        if self.execution_mode == "verified" and self.tool_gateway:
            targets = self.tool_gateway.runner.target_runner
            for instance_id, target in list(targets.targets.items()):
                try:
                    owned = self.generations.snapshot(instance_id)
                except KeyError:
                    continue
                if target.team_id == owned["teamId"]:
                    targets.destroy(instance_id)
        self._close_gateway()
        if self._closed:
            return
        self._closed = True
        self._monitor_pump(self.st.tick)   # 收尾：把关闭前最后一个窗口的告警落盘
        self._clear_slots("match_closed")
        try:
            self.challenge_service.close()
        finally:
            self.store.close()

    def _close_gateway(self) -> None:
        """释放 verified 网关持有的证据/回执/奖励 SQLite；simulation 网关无资源可释放。"""
        gateway = self.tool_gateway
        closer = getattr(gateway, "close", None)
        if gateway is not None and callable(closer):
            try:
                closer()
            except Exception as exc:
                self.st.log("GATEWAY_CLOSE_FAILED", {"error": repr(exc)})

    def set_playbook_state(self, mode: str, phase: str) -> None:
        self.playbook_mode = mode
        self.playbook_phase = phase

    def _negotiate_quota(self) -> None:
        st = self.st
        for team in st.teams.values():
            for agent in team.agents.values():
                intent = Bot(team, agent).plan(st)
                agent.starved = bool(intent and agent.remaining + team.pool < 0.5)

    # ---------------- 绑定（单 Agent 模式一队一槽位） ----------------
    def single_agent_mode(self) -> bool:
        """四队四 Agent：每队只有一个槽位，由一名 Agent 统管三种角色。"""
        return int(self.cfg.get("match", {}).get("agents_per_team", 3)) == 1

    def claim(self, ident, role: str | None = None, team_id: str | None = None) -> dict:
        """认领一个 (队伍, 角色) 槽位。

        单 Agent 模式下唯一合法槽位是 `all`，一名 Agent 固定占满整队；
        混用 scout/builder/striker 会绕过「一队一 Agent」的限制，直接拒绝。
        """
        role = (role or "").strip().lower()
        single = self.single_agent_mode()
        role_slots = ["all"] if single else ROLE_SLOTS
        if role not in role_slots:
            if single:
                return {"ok": False, "code": "BAD_ROLE",
                        "hint": "单 Agent 对局每队仅一个槽位，role 必须为 all"}
            return {"ok": False, "code": "BAD_ROLE", "hint": f"role 需为 {ROLE_SLOTS}"}
        if ident.match_id and ident.match_id != self.match_id:
            # 认领属于上一场对局：先回收旧记录，再在本局重新占位
            self._release(ident)
        if ident.team_id:
            team = self.st.teams.get(ident.team_id)
            if team and not team.alive:
                # 已出局队伍不再参与，禁止换队续命
                return {"ok": False, "code": "TEAM_ELIMINATED",
                        "hint": "所属队伍已出局，无法重新认领槽位"}
        if _slot_matches(ident, self.slots):
            if team_id and team_id != ident.team_id:
                return {"ok": False, "code": "409_ALREADY_CLAIMED",
                        "hint": f"已在 {ident.team_id} 认领槽位，不可再加入 {team_id}"}
            return {"ok": True, "teamId": ident.team_id, "role": ident.role,
                    "state": self.snapshot()}
        # 旧绑定失配：先释放，避免同一 Agent 在两个槽位里各占一份
        if ident.team_id and ident.role:
            self._release(ident)
        pool = [tid for tid in sorted(self.st.teams)
                if not _slot_owner(self.slots, tid, role)]
        if team_id:
            if team_id not in self.st.teams:
                return {"ok": False, "code": "BAD_TEAM", "hint": "队伍不存在"}
            pool = [tid for tid in pool if tid == team_id]
        if not pool:
            return {"ok": False, "code": "NO_SLOT", "hint": "该角色槽位已被认领满"}
        # 优先加入人数少的队伍，便于凑齐同队三干员
        def filled(tid):
            return sum(1 for r in role_slots if _slot_owner(self.slots, tid, r))
        chosen = min(pool, key=lambda tid: (filled(tid), tid))
        self.slots.setdefault(chosen, {})[role] = ident.agent_id
        ident.team_id = chosen
        ident.role = role
        ident.match_id = self.match_id
        self.st.log("TEAM_CLAIMED", {"teamId": chosen, "role": role, "agentId": ident.agent_id},
                    team_id=chosen)
        return {"ok": True, "teamId": chosen, "role": role, "state": self.snapshot()}

    def _release(self, ident) -> None:
        """释放该 Agent 在槽位表里的记录（含已失效记录）。"""
        for tid in sorted(self.slots):
            roles = self.slots.get(tid) or {}
            for role in [r for r, owner in roles.items() if owner == ident.agent_id]:
                roles.pop(role, None)
                self.st.log("SLOT_RELEASED", {"teamId": tid, "role": role,
                                              "agentId": ident.agent_id}, team_id=tid)
            if not roles:
                self.slots.pop(tid, None)
        ident.team_id = ident.role = ident.match_id = None

    # ---------------- 行动 ----------------
    def submit(self, ident, skill: str, params: dict) -> dict:
        if skill not in ROLE:
            return {"ok": False, "code": "UNKNOWN_SKILL"}
        err, team, agent = self._gate(ident, skill, params or {})
        if err:
            return err
        res = perform(self.st, team, agent, skill, params or {})
        if not res.get("ok"):
            self.st.log("PRECOND_FAILED", {"agent": agent.id, "skill": skill,
                                           "target": params, "code": res.get("code")},
                        team_id=ident.team_id, agent_id=agent.id)
        return res

    # ---------------- 异步挑战（预留 / 取消 / 启动 / 退款） ----------------
    def _gate(self, ident, skill: str | None = None,
              params: dict | None = None) -> tuple[dict | None, object, object]:
        """共享门禁：认领、自证、暂停、队伍存活、对局未结束、作战书冻结、角色匹配。

        同步 `/agent/action` 与异步预留走同一套判定，避免一条路径绕过另一条的约束。
        """
        if not ident.team_id or not ident.role:
            return {"ok": False, "code": "NO_SLOT", "hint": "先调用 /agent/claim 认领角色"}, None, None
        team = self.st.teams.get(ident.team_id)
        if not team or not team.alive:
            return {"ok": False, "code": "TEAM_ELIMINATED"}, None, None
        if ident.match_id and ident.match_id != self.match_id:
            return {"ok": False, "code": "NO_SLOT",
                    "hint": "认领属于上一场对局，请在本局重新 /agent/claim"}, None, None
        if not _slot_matches(ident, self.slots):
            return {"ok": False, "code": "NO_SLOT",
                    "hint": "槽位已释放（弃赛或队伍出局），请重新 /agent/claim"}, None, None
        if not ident.verified:
            return {"ok": False, "code": "403_MODEL_VERIFY", "hint": "先完成模型验证"}, None, None
        if time.time() < ident.paused_until:
            return {"ok": False, "code": "PAUSED"}, None, None
        if self.ended:
            return {"ok": False, "code": "MATCH_ENDED"}, None, None
        if self.playbook_mode == "review" and self.playbook_phase != "running":
            return {"ok": False, "code": "409_PLAYBOOK_NOT_FROZEN",
                    "hint": "作战书审核冻结后才能行动"}, None, None
        role_context = ident.role
        if ident.role == "all":
            role_context = (params or {}).get("roleContext") or "scout"
            if skill is not None and role_context not in ROLE.get(skill, set()):
                return {"ok": False, "code": "403_ROLE",
                        "hint": f"roleContext 需为 {sorted(ROLE.get(skill, set()))}"}, None, None
        elif skill is not None and ident.role not in ROLE.get(skill, set()):
            return {"ok": False, "code": "403_ROLE",
                    "hint": f"{skill} 属于 {sorted(ROLE.get(skill, set()))}，请由对应队友执行"}, None, None
        agent = _agent_for_role(team, role_context)
        if agent is None:
            return {"ok": False, "code": "NO_SLOT"}, None, None
        return None, team, agent

    @staticmethod
    def _digest(skill: str, params: dict) -> str:
        raw = json.dumps({"skill": skill, "params": params or {}},
                         ensure_ascii=False, sort_keys=True)
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def reserve_challenge(self, ident, skill: str, params: dict,
                          idempotency_key: str) -> dict:
        if skill not in ROLE:
            return {"ok": False, "code": "UNKNOWN_SKILL"}
        err, team, agent = self._gate(ident, skill, params or {})
        if err:
            return err
        # 阶段门禁与动作前置必须在扣费前判定（Q09）
        if skill != "team_msg" and not rules.role_unlocked(self.st.cfg, team, self.st.points, agent.role):
            return {"ok": False, "code": "423_LOCKED", "hint": "先由斥候建 1★ 并升 2★ 解锁阶段"}
        if skill in BREACH_SKILLS and not rules.breach_unlocked(self.st.cfg, team, self.st.points):
            return {"ok": False, "code": "423_LOCKED", "hint": "需 stage 2 才可发起攻坚"}
        precondition = _validate_before_charge(self.st, team, agent, skill, params or {})
        if precondition:
            return precondition
        cost = COST[skill]
        if cost <= 0:
            return {"ok": False, "code": "400_COST",
                    "hint": "零成本技能不需要异步预留，请直接调用 /agent/action"}
        if not idempotency_key:
            return {"ok": False, "code": "400_IDEMPOTENCY_KEY"}
        try:
            view = self.quota.reserve(
                team_id=team.id, agent_id=agent.id, skill=skill, cost=cost,
                idempotency_key=str(idempotency_key),
                request_digest=self._digest(skill, params or {}))
        except IdempotencyConflict:
            return {"ok": False, "code": "409_IDEMPOTENCY",
                    "hint": "同一幂等键对应了不同请求，请使用新键"}
        except ValueError:
            return {"ok": False, "code": "402_QUOTA", "hint": "配额不足，等下一时辰"}
        self.st.log("CHALLENGE_RESERVED", {"attemptId": view["attemptId"], "skill": skill,
                                           "cost": cost, "tick": self.st.tick},
                    team_id=team.id, agent_id=agent.id)
        return {"ok": True, "code": "OK", "challenge": view}

    def owns_attempt(self, ident, attempt_id: str) -> bool:
        """attempt 是否属于该 Agent 所在队伍（跨队一律视为不存在）。"""
        reservation = self.quota.get(attempt_id)
        team = self.st.teams.get(ident.team_id) if ident.team_id else None
        return bool(team and reservation and _owns_reservation(ident, team, reservation))

    def cancel_challenge(self, ident, attempt_id: str) -> dict:
        err, team, _ = self._gate(ident)
        if err:
            return err
        reservation = self.quota.get(attempt_id)
        # 跨队、跨 Agent 的 attempt 一律视为不存在，避免探测他人预留
        if not _owns_reservation(ident, team, reservation):
            return {"ok": False, "code": "404_ATTEMPT"}
        view = self.quota.cancel(attempt_id, "player_cancelled")
        self.st.log("CHALLENGE_CANCELLED", {"attemptId": attempt_id,
                                            "state": view["state"],
                                            "refunded": view.get("refunded", 0.0)},
                    team_id=team.id, agent_id=reservation.agent_id)
        return {"ok": True, "code": "OK", "challenge": view}

    def start_challenge(self, attempt_id: str) -> dict:
        reservation = self.quota.get(attempt_id)
        if not reservation:
            return {"ok": False, "code": "404_ATTEMPT"}
        if self.execution_mode == "verified" and (self.tool_gateway is None or
                not self.tool_gateway.health()["verifiedEligible"]):
            return {"ok": False, "code": "503_VERIFIED_RUNTIME",
                    "hint": "verified 模式需要隔离执行器、受保护采集器和可信裁判"}
        if self.execution_mode == "verified":
            if not self.bind_valid(attempt_id):
                return {"ok": False, "code": "409_GENERATION"}
            view = self.quota.start(attempt_id, self.st.tick)
            return {"ok": True, "code": "OK", "challenge": view,
                    "executionMode": "verified"}
        view = self.quota.start(attempt_id, self.st.tick)
        try:
            job = self.challenge_service.submit(
                attempt_id, f"attempt:{attempt_id}", {"attemptId": attempt_id})
        except JobIdempotencyConflict:
            return {"ok": False, "code": "409_IDEMPOTENCY"}
        view.update({"jobId": job["jobId"], "queueState": job["state"]})
        self.st.log("CHALLENGE_STARTED", {"attemptId": attempt_id, "state": view["state"],
                                          "consumed": view["consumed"]},
                    team_id=reservation.team_id, agent_id=reservation.agent_id)
        return {"ok": True, "code": "OK", "challenge": view}

    def poll_challenge(self, attempt_id: str) -> dict:
        reservation = self.quota.get(attempt_id)
        if not reservation:
            return {"ok": False, "code": "404_ATTEMPT"}
        if self.execution_mode == "verified":
            if not self.bind_valid(attempt_id):
                return {"ok": False, "code": "409_GENERATION"}
            result = self.challenge_bindings[attempt_id].get("result", {})
            return {"ok": True, "code": "OK", "challenge": {
                "attemptId": attempt_id, "state": result.get("receipt", {}).get("decision", "PENDING"),
                "execution": _redact_expected(result)}}
        job = self.challenge_service.poll_attempt(attempt_id)
        if not job:
            return {"ok": False, "code": "409_NOT_STARTED"}
        job["queueState"] = job["state"]
        return {"ok": True, "code": "OK", "challenge": job}

    def poll_challenge_for(self, ident, attempt_id: str) -> dict:
        reservation = self.quota.get(attempt_id)
        team = self.st.teams.get(ident.team_id) if ident.team_id else None
        if not team or not _owns_reservation(ident, team, reservation):
            return {"ok": False, "code": "404_ATTEMPT"}
        return self.poll_challenge(attempt_id)

    def refund_challenge(self, attempt_id: str, reason: str, verifier_id: str,
                         refund_key: str | None = None) -> dict:
        reservation = self.quota.get(attempt_id)
        if not reservation:
            return {"ok": False, "code": "404_ATTEMPT"}
        view = self.quota.refund(attempt_id, reason=reason or "platform_failure",
                                 verifier_id=verifier_id or "unknown",
                                 current_tick=self.st.tick)
        for row in self.snapshot().get("challenges", []):
            if row.get("attemptId") == attempt_id:
                try:
                    self.challenge_service.refund(row["jobId"], reason, verifier_id, refund_key)
                except JobIdempotencyConflict:
                    return {"ok": False, "code": "409_REFUND_KEY_CONFLICT"}
                break
        self.st.log("CHALLENGE_REFUNDED", {"attemptId": attempt_id, "state": view["state"],
                                           "refunded": view.get("refunded", 0.0),
                                           "reason": reason, "verifierId": verifier_id},
                    team_id=reservation.team_id, agent_id=reservation.agent_id)
        return {"ok": True, "code": "OK", "challenge": view}

    # ---------------- 时辰推进 ----------------
    def _release_dead_slots(self) -> None:
        """3.5：队伍出局后释放角色槽位，并留痕，避免槽位被死队长期占用。"""
        for tid in sorted(self.slots):
            team = self.st.teams.get(tid)
            if not team or team.alive or not self.slots[tid]:
                continue
            roles = sorted(self.slots[tid])
            self.slots[tid] = {}
            self.st.log("SLOTS_RELEASED", {"teamId": tid, "roles": roles}, team_id=tid)

    def tick(self) -> dict:
        if self.ended:
            return self.snapshot()
        if self.playbook_mode == "review" and self.playbook_phase != "running":
            return {"ok": False, "code": "409_PLAYBOOK_NOT_FROZEN",
                    "hint": "作战书审核冻结后才能推进时辰"}
        st = self.st
        self._monitor_pump(st.tick)
        _settle(st)
        self._release_dead_slots()
        _reset_tick_state(st)
        st.log("TICK_ENDED", {"tick": st.tick,
                              "alive_teams": sum(1 for x in st.teams.values() if x.alive)})
        self.ended = _victory(st, self.hold)
        if self.ended:
            return self._finalize()
        if st.tick >= self.max_ticks:
            top = _ranking(st)
            self.ended = (top[0]["team_id"] if top else "", "max_ticks")
            return self._finalize()
        st.tick += 1
        st.log("TICK_STARTED", {"tick": st.tick,
                                "alive_teams": sum(1 for x in st.teams.values() if x.alive)})
        # 账本先释放旧时辰未启动预留，再按新时辰重置配额
        self.quota.reset_tick(st.tick)
        self._negotiate_quota()
        return self.snapshot()

    def _finalize(self) -> dict:
        st = self.st
        st.phase = "end"
        ranking = _ranking(st)
        reason = self.ended[1]
        champion = self.ended[0]
        st.log("MATCH_ENDED", {"ranking": ranking, "reason": reason,
                               "ticks": st.tick, "champion": champion})
        digest = self.store.digest()
        result = {"seed": self.seed, "teams": self.n_teams, "ticks": st.tick,
                  "reason": reason, "champion": champion, "config_hash": st.cfg["_hash"],
                  "digest": digest, "ranking": ranking}
        self.result = result
        if self.out:
            (self.out / "result.json").write_text(
                json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        # 终局即释放后台 worker 与数据库，避免旧对局悬挂
        self.close()
        return {"ended": True, "result": result}

    # ---------------- 状态快照 ----------------
    def snapshot(self) -> dict:
        st = self.st
        teams = {}
        for tid, t in st.teams.items():
            teams[tid] = {
                "name": t.name, "color": t.color, "score": round(t.score, 2),
                "alive": t.alive, "resources": dict(t.resources),
                "quotaPool": round(t.pool, 2),
                "emptyTicks": t.empty_ticks, "lostAllTick": t.lost_all_tick,
                "hostPoint": t.host_point,
                "vaultMigration": dict(t.vault_migration) if t.vault_migration else None,
                "systems": {str(k): v for k, v in sorted(t.systems.items())},
                "analysisTier": t.analysis_tier, "stage": rules.stage(st.cfg, t, st.points),
                "mapRevealed": t.map_revealed,
                "agents": {role: {"quota": round(a.quota, 2), "used": round(a.used, 2),
                                  "remaining": a.remaining}
                           for role, a in t.agents.items()},
            }
        points = [{
            "id": p.id, "name": p.name, "star": p.star, "terrain": p.terrain,
            "gate": p.gate, "owner": p.owner, "militia": p.militia,
            "durability": round(p.durability), "maxDurability": p.max_durability,
            "defense": p.defense, "honeypots": p.honeypots, "garrison": p.garrison,
            "fortify": p.fortify, "wall": p.wall, "neighbors": list(p.neighbors),
            "cover": {tid: round(v, 1) for tid, v in p.cover.items()},
        } for p in st.points.values()]
        return {
            "tick": st.tick, "phase": st.phase, "ended": self.ended is not None,
            "executionMode": self.execution_mode,
            "seed": self.seed, "teams": teams, "points": points,
            "slots": {tid: dict(roles) for tid, roles in self.slots.items()},
            "sessions": {sid: {**s, "stages": list(s.get("stages", []))}
                         for sid, s in st.sessions.items()},
            "challengeCatalog": ({"version": self.catalog.version,
                                   "challenges": self.catalog.ids()}
                                  if self.catalog else None),
            "challengeBindings": [{k: v for k, v in dict(binding).items()
                                   if k not in ("expectedValue", "result")}
                                  for binding in self.challenge_bindings.values()],
            "verifiedRewards": [{"rewardId": rid, **{k: v for k, v in row.items() if k != "ok"}}
                                for rid, row in self._applied_rewards.items()],
            "challenges": [self.challenge_service.poll_attempt(row["attemptId"])
                           for row in self.quota.views()
                           if row["state"] in ("RUNNING", "PASS", "FAIL", "FAILED", "REFUNDED")
                           and self.challenge_service.poll_attempt(row["attemptId"])],
            "ranking": _ranking(st) if self.ended else None,
        }
