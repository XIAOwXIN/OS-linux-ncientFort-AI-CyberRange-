"""异步挑战的最小配额预留账本。"""
from __future__ import annotations

import threading
from dataclasses import dataclass


class IdempotencyConflict(Exception):
    """同一幂等键对应了不同请求摘要。"""


@dataclass
class _Reservation:
    attempt_id: str
    team_id: str
    agent_id: str
    tick: int
    cost: float
    base: float
    pool: float
    key: str
    digest: str
    state: str = "RESERVED"
    started_tick: int | None = None
    consumed: float = 0.0


class QuotaLedger:
    """按对局维护异步预留。

    加锁顺序固定为 `self._lock` → `team.quota_lock`，避免与同步扣费互相阻塞。
    幂等键检查、额度扣减与记录写入必须在同一临界区完成，否则并发同键会重复预留。
    """

    def __init__(self, st):
        self.st = st
        self._tick: int | None = None
        self._seq = 0
        self._reservations: dict[str, _Reservation] = {}
        self._idempotency: dict[tuple[str, str, str], _Reservation] = {}
        self._reserved_base: dict[tuple[str, str], float] = {}
        self._tickets: dict[str, dict] = {}
        self._lock = threading.RLock()

    def get(self, attempt_id: str) -> _Reservation | None:
        with self._lock:
            return self._reservations.get(attempt_id or "")

    def views(self, team_id: str | None = None) -> list[dict]:
        """对局或本队可见的 attempt 视图；只暴露摘要，不含幂等键与摘要。"""
        with self._lock:
            rows = [self._view(r) for r in self._reservations.values()
                    if team_id is None or r.team_id == team_id]
        return rows

    def reset_tick(self, tick: int) -> None:
        from .engine import _reset_quota
        with self._lock:
            if self._tick is not None and tick != self._tick:
                self.expire_unstarted(tick)
            _reset_quota(self.st)
            self._reserved_base.clear()
            self._tick = tick

    def _next_id(self) -> str:
        self._seq += 1
        return f"a_{self._seq:06d}"

    def _agent(self, team_id: str, agent_id: str):
        team = self.st.teams.get(team_id)
        if not team:
            raise ValueError("unknown team")
        agent = next((a for a in team.agents.values() if a.id == agent_id), None)
        if not agent:
            raise ValueError("unknown agent")
        return team, agent

    def reserve(self, *, team_id: str, agent_id: str, skill: str, cost: float,
                idempotency_key: str, request_digest: str) -> dict:
        if not idempotency_key:
            raise ValueError("idempotency key required")
        pair = (team_id, agent_id, idempotency_key)
        amount = float(cost)
        if amount < 0 or abs(amount * 2 - round(amount * 2)) > 1e-9:
            raise ValueError("cost must use half-point units")
        with self._lock:
            old = self._idempotency.get(pair)
            if old:
                if old.digest != request_digest:
                    raise IdempotencyConflict(idempotency_key)
                result = self._view(old)
                result["idempotent"] = True
                return result
            team, agent = self._agent(team_id, agent_id)
            with team.quota_lock:
                base_available = max(0.0, agent.quota - agent.used -
                                     self._reserved_base.get((team_id, agent_id), 0.0))
                base = min(base_available, amount)
                pool = amount - base
                if team.pool < pool:
                    raise ValueError("insufficient quota")
                team.pool = round(team.pool - pool, 4)
                self._reserved_base[(team_id, agent_id)] = round(
                    self._reserved_base.get((team_id, agent_id), 0.0) + base, 4)
            reservation = _Reservation(
                attempt_id=self._next_id(), team_id=team_id, agent_id=agent_id,
                tick=self._tick or 0, cost=amount, base=base, pool=pool,
                key=idempotency_key, digest=request_digest)
            self._reservations[reservation.attempt_id] = reservation
            self._idempotency[pair] = reservation
            return self._view(reservation)

    def start(self, attempt_id: str, tick: int) -> dict:
        with self._lock:
            reservation = self._reservations[attempt_id]
            if reservation.state == "RESERVED":
                team, agent = self._agent(reservation.team_id, reservation.agent_id)
                with team.quota_lock:
                    agent.used = round(agent.used + reservation.base, 4)
                    key = (reservation.team_id, reservation.agent_id)
                    self._reserved_base[key] = round(
                        self._reserved_base.get(key, 0.0) - reservation.base, 4)
                reservation.state = "RUNNING"
                reservation.started_tick = tick
                reservation.consumed = reservation.cost
            return self._view(reservation)

    def cancel(self, attempt_id: str, reason: str) -> dict:
        with self._lock:
            reservation = self._reservations[attempt_id]
            if reservation.state == "RESERVED":
                self._release(reservation)
                reservation.state = "CANCELLED"
                return self._view(reservation, refunded=reservation.cost)
            if reservation.state == "RUNNING":
                reservation.state = "CANCELLED"
                return self._view(reservation, refunded=0.0)
            return self._view(reservation, refunded=0.0)

    def dispatch_failed(self, attempt_id: str, reason: str) -> dict:
        with self._lock:
            reservation = self._reservations[attempt_id]
            if reservation.state == "RESERVED":
                self._release(reservation)
                reservation.state = "RELEASED"
                return self._view(reservation, released=reservation.cost)
            return self._view(reservation, released=0.0)

    def refund(self, attempt_id: str, *, reason: str, verifier_id: str,
               current_tick: int) -> dict:
        with self._lock:
            reservation = self._reservations[attempt_id]
            if reservation.state in ("REFUNDED", "COMPENSATION_ISSUED",
                                     "CANCELLED", "RELEASED", "EXPIRED"):
                return self._view(reservation, refunded=0.0)
            if reservation.state == "RESERVED":
                self._release(reservation)
                reservation.state = "RELEASED"
                return self._view(reservation, released=reservation.cost, refunded=0.0)
            if reservation.started_tick != current_tick:
                ticket_id = f"ct_{attempt_id}"
                self._tickets[ticket_id] = {
                    "sourceAttemptId": attempt_id, "usesRemaining": 1,
                    "nonTransferable": True, "reason": reason,
                    "verifierId": verifier_id,
                }
                reservation.state = "COMPENSATION_ISSUED"
                return self._view(reservation, refunded=0.0,
                                  compensationTicketId=ticket_id, usesRemaining=1)
            self._release_consumed(reservation)
            reservation.state = "REFUNDED"
            return self._view(reservation, refunded=reservation.cost)

    def expire_unstarted(self, current_tick: int) -> list[dict]:
        with self._lock:
            expired = []
            for reservation in self._reservations.values():
                if reservation.state == "RESERVED" and reservation.tick < current_tick:
                    self._release(reservation)
                    reservation.state = "EXPIRED"
                    expired.append(self._view(reservation, released=reservation.cost))
            return expired

    def _release(self, reservation: _Reservation) -> None:
        team, _ = self._agent(reservation.team_id, reservation.agent_id)
        with team.quota_lock:
            team.pool = round(team.pool + reservation.pool, 4)
            key = (reservation.team_id, reservation.agent_id)
            self._reserved_base[key] = round(
                self._reserved_base.get(key, 0.0) - reservation.base, 4)

    def _release_consumed(self, reservation: _Reservation) -> None:
        team, agent = self._agent(reservation.team_id, reservation.agent_id)
        with team.quota_lock:
            agent.used = round(agent.used - reservation.base, 4)
            team.pool = round(team.pool + reservation.pool, 4)

    def _view(self, reservation: _Reservation, **extra) -> dict:
        result = {
            "attemptId": reservation.attempt_id,
            "reservationId": reservation.attempt_id,
            "state": reservation.state,
            "cost": reservation.cost,
            "baseReserved": reservation.base if reservation.state == "RESERVED" else 0.0,
            "poolReserved": reservation.pool if reservation.state == "RESERVED" else 0.0,
            "consumed": reservation.consumed,
            "tick": reservation.tick,
            "startedTick": reservation.started_tick,
        }
        result.update(extra)
        return result
