from __future__ import annotations

import hashlib
import json
import secrets
import subprocess
import threading
from pathlib import Path


class ToolCatalog:
    # runsOn 描述工具在哪执行；target 描述目标平台。两者独立，避免把
    # "Linux 靶场" 错误等同于 "Windows 宿主工具"。
    _RUNS_ON = ("container", "host")
    _TARGETS = ("windows", "linux")

    def __init__(self, path: str | Path | None = None, raw: dict | None = None):
        self.path = Path(path) if path else None
        self.raw = raw if raw is not None else json.loads(self.path.read_text(encoding="utf-8"))
        if self.raw.get("schemaVersion") != 1:
            raise ValueError("unsupported tool catalog schema")
        self._tools = {}
        for item in self.raw.get("tools") or []:
            tool_id = str(item.get("id") or "")
            command = str(item.get("command") or "")
            if not tool_id or not command or any(x in command for x in (" ", "\\", "/", "|", ";", "&")):
                raise ValueError("invalid tool command")
            # runsOn 缺省为 container：verified 模式只允许容器内执行，
            # 显式声明 host 才会走宿主路径，因此默认值不放宽安全边界。
            runs_on = item.get("runsOn") or "container"
            target = item.get("target")
            if runs_on not in self._RUNS_ON:
                raise ValueError("tool must declare runsOn as container or host")
            if target not in self._TARGETS:
                raise ValueError("unsupported target platform")
            if runs_on == "host" and target == "linux":
                raise ValueError("host tools cannot target a container platform")
            if tool_id in self._tools:
                raise ValueError("duplicate tool id")
            self._tools[tool_id] = {**item, "runsOn": runs_on}
        if not self._tools:
            raise ValueError("empty tool catalog")
        encoded = json.dumps(self.raw, ensure_ascii=False, sort_keys=True).encode("utf-8")
        self.fingerprint = hashlib.sha256(encoded).hexdigest()
        self.version = f"tools-{self.fingerprint[:16]}"

    @classmethod
    def from_dict(cls, raw: dict) -> "ToolCatalog":
        return cls(raw=raw)

    def resolve(self, tool_id: str) -> dict:
        if tool_id not in self._tools:
            raise KeyError(tool_id)
        return dict(self._tools[tool_id])

    def public(self) -> dict:
        return {"version": self.version, "fingerprint": self.fingerprint,
                "tools": [{k: v for k, v in item.items() if k != "command"}
                          for item in self._tools.values()]}


class ExecutionPolicy:
    def __init__(self, policies: dict[str, dict]):
        self.policies = policies
        self.calls: dict[str, int] = {}
        self._lock = threading.RLock()

    def authorize(self, request: dict, tool_id: str) -> dict:
        attempt_id = request.get("attemptId")
        policy = self.policies.get(attempt_id)
        if not policy:
            raise PermissionError("unknown attempt")
        for field in ("agentId", "teamId", "instanceId", "generation"):
            if request.get(field) != policy.get(field):
                raise PermissionError("binding mismatch")
        if tool_id not in policy.get("allowedTools", []):
            raise PermissionError("tool not allowed")
        if request.get("targetId") not in policy.get("allowedTargets", []):
            raise PermissionError("target not allowed")
        with self._lock:
            count = self.calls.get(attempt_id, 0)
            if count >= int(policy.get("maxCalls", 0)):
                raise TimeoutError("tool call budget exhausted")
            self.calls[attempt_id] = count + 1
        return dict(policy)


class InMemoryRunner:
    def __init__(self):
        self.records = {}

    def submit(self, request: dict) -> dict:
        execution_id = f"exec-{secrets.token_hex(8)}"
        self.records[execution_id] = {"executionId": execution_id, "state": "QUEUED",
                                      "request": dict(request)}
        return dict(self.records[execution_id])

    def poll(self, execution_id: str) -> dict:
        if execution_id not in self.records:
            raise KeyError(execution_id)
        return dict(self.records[execution_id])

    def cancel(self, execution_id: str) -> dict:
        if execution_id not in self.records:
            raise KeyError(execution_id)
        self.records[execution_id]["state"] = "CANCELLED"
        return dict(self.records[execution_id])


class SubprocessRunner:
    def __init__(self, catalog: ToolCatalog):
        self.catalog = catalog
        self.records = {}

    def submit(self, request: dict) -> dict:
        tool = self.catalog.resolve(request["toolId"])
        execution_id = f"exec-{secrets.token_hex(8)}"
        args = request.get("arguments") or {}
        command = [tool["command"]] + [str(v) for v in args.values()]
        try:
            completed = subprocess.run(command, capture_output=True, text=True,
                                       timeout=int(request["policy"]["maxWallTimeMs"]) / 1000)
            output = completed.stdout[:int(request["policy"]["maxOutputBytes"])]
            state = "SUCCEEDED" if completed.returncode == 0 else "FAILED"
            record = {"executionId": execution_id, "state": state, "output": output,
                      "exitCode": completed.returncode}
        except subprocess.TimeoutExpired:
            record = {"executionId": execution_id, "state": "TIMEOUT", "output": ""}
        self.records[execution_id] = record
        return dict(record)

    def poll(self, execution_id: str) -> dict:
        if execution_id not in self.records:
            raise KeyError(execution_id)
        return dict(self.records[execution_id])

    def cancel(self, execution_id: str) -> dict:
        return self.poll(execution_id)


class DockerToolRunner:
    def __init__(self, catalog: ToolCatalog, runner, target_runner):
        self.catalog = catalog
        self.runner = runner
        self.target_runner = target_runner
        self.records = {}

    def submit(self, request: dict) -> dict:
        tool = self.catalog.resolve(request["toolId"])
        target_id = str(request["targetId"])
        arguments = request.get("arguments", {})
        if arguments is not None and (not isinstance(arguments, dict) or arguments):
            raise PermissionError("unvalidated tool arguments are not allowed")
        target = self.target_runner.targets.get(request["instanceId"])
        if target is None:
            self.target_runner.create(request["teamId"], request["instanceId"], target_id,
                                      int(request["generation"]))
            target = self.target_runner.targets[request["instanceId"]]
        if (target.team_id != request["teamId"] or target.target_id != target_id or
                target.generation != int(request["generation"])):
            raise PermissionError("target binding mismatch")
        self.target_runner.ensure_running(request["instanceId"])
        command = [tool["command"]]
        try:
            result = self.runner.docker.execute(target.container_id, command,
                                                int(request["policy"]["maxWallTimeMs"]) / 1000,
                                                int(request["policy"]["maxOutputBytes"]))
            if result.get("state") == "SUCCEEDED":
                self.target_runner.ensure_running(request["instanceId"])
        except Exception as exc:
            result = {"state": "FAILED", "output": "", "error": str(exc)}
        if result.get("state") != "SUCCEEDED":
            target.valid = False
        execution_id = "exec-" + secrets.token_hex(8)
        record = {"executionId": execution_id, **result,
                  "attemptId": request["attemptId"], "instanceId": request["instanceId"],
                  "teamId": request["teamId"], "generation": request["generation"]}
        self.records[execution_id] = record
        return dict(record)

    def poll(self, execution_id: str) -> dict:
        if execution_id not in self.records:
            raise KeyError(execution_id)
        return dict(self.records[execution_id])

    def cancel(self, execution_id: str) -> dict:
        record = self.records[execution_id]
        if record["state"] == "CANCELLED":
            return dict(record)
        target = self.target_runner.targets.get(record["instanceId"])
        if target is not None:
            if (target.team_id != record["teamId"] or
                    target.generation != int(record["generation"])):
                raise PermissionError("target binding mismatch")
            try:
                self.target_runner.destroy(record["instanceId"])
            except Exception as exc:
                record.update(state="CLEANUP_FAILED", error=str(exc))
                return dict(record)
        record["state"] = "CANCELLED"
        record.pop("error", None)
        return dict(record)


class ToolGateway:
    def __init__(self, catalog: ToolCatalog, policy: ExecutionPolicy, runner,
                 mode: str = "simulation", evidence_store=None, collector=None,
                 verifier=None, reward_ledger=None):
        if mode not in ("simulation", "verified"):
            raise ValueError("invalid execution mode")
        if mode == "verified" and not isinstance(runner, DockerToolRunner):
            raise PermissionError("verified mode requires DockerToolRunner")
        self.catalog = catalog
        self.policy = policy
        self.runner = runner
        self.mode = mode
        self.evidence_store = evidence_store
        self.collector = collector
        self.verifier = verifier
        self.reward_ledger = reward_ledger
        # 可信回调：奖励发放后由网关调用，供沙盘做积分/占点映射；只能由受信装配代码设置
        self.reward_hook = None
        if mode == "verified" and reward_ledger and verifier:
            reward_ledger.receipt_validator = verifier.validate_receipt
        self._idempotency: dict[str, tuple[str, dict]] = {}
        self._lock = threading.RLock()

    def configure_runner(self, runner) -> None:
        """替换执行器；生产环境应传入 DockerRunner，不得回退宿主执行。"""
        if self.mode == "verified" and not isinstance(runner, DockerToolRunner):
            raise PermissionError("verified mode requires DockerToolRunner")
        self.runner = runner

    @staticmethod
    def _digest(request: dict) -> str:
        data = {k: request.get(k) for k in
                ("attemptId", "agentId", "teamId", "instanceId", "generation",
                 "toolId", "targetId", "arguments")}
        return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()

    def submit(self, request: dict) -> dict:
        key = str(request.get("idempotencyKey") or "")
        if not key:
            raise ValueError("idempotency key required")
        digest = self._digest(request)
        with self._lock:
            if self.mode == "verified":
                if not self.evidence_store or not self.collector or not self.verifier:
                    raise PermissionError("verified runtime is not configured")
                if self.verifier.current_generation(request.get("instanceId")) != int(request.get("generation", 0)):
                    raise PermissionError("stale generation")
            old = self._idempotency.get(key)
            if old:
                if old[0] != digest:
                    raise ValueError("idempotency conflict")
                result = dict(old[1])
                result["idempotent"] = True
                return result
            try:
                tool = self.catalog.resolve(str(request.get("toolId") or ""))
            except KeyError as exc:
                raise PermissionError("tool not allowed") from exc
            policy = self.policy.authorize(request, tool["id"])
            if self.mode == "verified":
                if not self.evidence_store or not self.collector or not self.verifier:
                    raise PermissionError("verified runtime is not configured")
                if self.verifier.current_generation(request.get("instanceId")) != int(request.get("generation", 0)):
                    raise PermissionError("stale generation")
            enriched = dict(request)
            enriched["policy"] = policy
            result = self.runner.submit(enriched)
            result.pop("request", None)
            result.update({"ok": True, "toolId": tool["id"], "attemptId": request["attemptId"]})
            if self.mode == "verified":
                try:
                    result = self._verified_result(request, result)
                except Exception:
                    result = {**result, "ok": False, "code": "503_VERIFICATION_FAILED"}
            self._idempotency[key] = (digest, result)
            return dict(result)

    def _verified_result(self, request: dict, execution: dict) -> dict:
        execution_id = execution.get("executionId")
        status = execution.get("state")
        context = {key: request.get(key) for key in
                   ("matchId", "attemptId", "agentId", "teamId", "instanceId", "generation",
                    "challengeId", "challengeVersion", "stageId", "pointId", "expectedFlagId")}
        # expectedValue 是裁判判定依据，必须与证据同上下文传递，否则
        # 验证器无法区分「取到了正确 flag」和「取到了任意值」。
        if request.get("expectedValue"):
            context["expectedValue"] = request["expectedValue"]
        self.evidence_store.add({**context, "evidenceId": "ev-tool-" + secrets.token_hex(8),
                                 "evidenceType": "tool_execution", "sourceId": execution_id,
                                 "payload": {"status": status, "executionId": execution_id},
                                 "payloadDigest": hashlib.sha256(
                                     json.dumps({"status": status, "executionId": execution_id},
                                                sort_keys=True).encode()).hexdigest()})
        if status == "SUCCEEDED":
            protected = self.collector.collect(context)
            self.evidence_store.add(protected)
        receipt = self.verifier.verify({**context, "executionIds": [execution_id]},
                                       caller=self.verifier.verifier_id)
        reward = {"decision": receipt["decision"], "rewardId": None,
                  "amount": 0, "receiptId": receipt["receiptId"]}
        if self.reward_ledger:
            reward = self.reward_ledger.settle(
                receipt, idempotency_key="reward:" + str(request["idempotencyKey"]),
                principal=self.verifier.verifier_id)
            # 账本已入账（REWARD_GRANTED）才触发沙盘映射；重复 settle 返回同一 rewardId，
            # 沙盘侧按 rewardId 幂等，不会重复计分/占点。
            if reward.get("amount") and callable(self.reward_hook):
                self.reward_hook(receipt, reward)
        return {**execution, "receipt": receipt, "reward": reward}

    def _execution_owner(self, execution_id: str) -> dict:
        for digest, result in self._idempotency.values():
            if result.get("executionId") == execution_id:
                return result
        raise KeyError(execution_id)

    def poll(self, execution_id: str, *, agent_id: str, team_id: str) -> dict:
        owner = self._execution_owner(execution_id)
        policy = self.policy.policies.get(owner.get("attemptId"), {})
        if policy.get("agentId") != agent_id or policy.get("teamId") != team_id:
            raise PermissionError("execution is not owned by agent")
        result = self.runner.poll(execution_id)
        result.pop("request", None)
        return result

    def cancel(self, execution_id: str, *, agent_id: str, team_id: str) -> dict:
        owner = self._execution_owner(execution_id)
        policy = self.policy.policies.get(owner.get("attemptId"), {})
        if policy.get("agentId") != agent_id or policy.get("teamId") != team_id:
            raise PermissionError("execution is not owned by agent")
        result = self.runner.cancel(execution_id)
        result.pop("request", None)
        return result

    def health(self) -> dict:
        reasons = []
        if not self.verifier:
            reasons.append("verifier_not_configured")
        if not self.collector:
            reasons.append("protected_collector_not_configured")
        if self.evidence_store is None:
            reasons.append("evidence_store_not_configured")
        if self.verifier and self.verifier.store is not self.evidence_store:
            reasons.append("evidence_store_mismatch")
        if self.verifier and self.collector:
            key_id = self.collector.collector_id
            key = self.collector.keys.get(key_id)
            if not key or self.verifier.collector_keys.get(key_id) != key:
                reasons.append("collector_not_trusted")
        return {"ok": True, "catalog": self.catalog.public(), "runner": type(self.runner).__name__,
                "mode": self.mode,
                "verifiedEligible": self.mode == "verified" and not reasons,
                "reasons": reasons}
