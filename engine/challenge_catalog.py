"""A3 版本化挑战目录与实例代次（generation）注册表。

目录在开局加载后冻结版本，运行期不允许换题；实例按 (team, point, challenge)
隔离，reset 递增 generation 并同时撤销该实例已签发的旧 nonce。
"""
from __future__ import annotations

import secrets
from dataclasses import dataclass, field


class ChallengeCatalog:
    """版本化挑战目录。"""

    def __init__(self, raw: dict):
        version = str((raw or {}).get("challengeVersion") or "").strip()
        if not version:
            raise ValueError("challengeVersion required")
        self._version = version
        self._frozen = False
        self._items: dict[str, dict] = {}
        for item in (raw or {}).get("challenges") or []:
            challenge_id = str(item.get("challengeId") or "").strip()
            if not challenge_id:
                raise ValueError("challengeId required")
            if challenge_id in self._items:
                raise ValueError(f"duplicate challengeId: {challenge_id}")
            stages = list(item.get("stages") or [])
            if not stages:
                raise ValueError(f"challenge {challenge_id} requires stages")
            star = item.get("star")
            if not isinstance(star, int) or star < 0:
                raise ValueError(f"challenge {challenge_id} requires integer star")
            self._items[challenge_id] = {
                **item,
                "challengeId": challenge_id,
                "star": star,
                "stages": stages,
                "challengeVersion": version,
            }

    @property
    def version(self) -> str:
        return self._version

    @property
    def frozen(self) -> bool:
        return self._frozen

    def freeze(self, version: str | None = None) -> str:
        """冻结目录版本；重复冻结同一版本幂等，换版本直接拒绝。"""
        if version is not None and str(version) != self._version:
            raise ValueError("catalog version cannot change after freeze")
        self._frozen = True
        return self._version

    def get(self, challenge_id: str) -> dict:
        try:
            return dict(self._items[challenge_id])
        except KeyError:
            raise KeyError(challenge_id) from None

    def stages(self, challenge_id: str) -> list[str]:
        return list(self.get(challenge_id)["stages"])

    def by_star(self, star: int) -> list[dict]:
        return [dict(item) for item in self._items.values() if item["star"] == star]

    def ids(self) -> list[str]:
        return sorted(self._items)


@dataclass
class _Instance:
    instance_id: str
    team_id: str
    point_id: str
    challenge_id: str
    generation: int = 1
    nonces: set[str] = field(default_factory=set)


class GenerationRegistry:
    """每队每点独立实例；reset 递增代次并撤销旧能力。"""

    def __init__(self):
        self._by_instance: dict[str, _Instance] = {}
        self._by_key: dict[tuple[str, str, str], str] = {}

    def open(self, team_id: str, point_id: str, challenge_id: str) -> dict:
        key = (team_id, point_id, challenge_id)
        instance_id = self._by_key.get(key)
        if instance_id is None:
            instance_id = f"ins-{secrets.token_hex(8)}"
            self._by_key[key] = instance_id
            self._by_instance[instance_id] = _Instance(
                instance_id, team_id, point_id, challenge_id)
        return self.snapshot(instance_id)

    def reset(self, instance_id: str) -> dict:
        instance = self._require(instance_id)
        instance.generation += 1
        instance.nonces.clear()
        return self.snapshot(instance_id)

    def verify(self, instance_id: str, generation: int) -> bool:
        instance = self._by_instance.get(instance_id)
        if instance is None:
            return False
        return instance.generation == int(generation)

    def issue_nonce(self, instance_id: str, nonce: str) -> None:
        self._require(instance_id).nonces.add(str(nonce))

    def check_nonce(self, instance_id: str, nonce: str) -> bool:
        instance = self._by_instance.get(instance_id)
        if instance is None:
            return False
        return str(nonce) in instance.nonces

    def snapshot(self, instance_id: str) -> dict:
        instance = self._require(instance_id)
        return {
            "instanceId": instance.instance_id,
            "teamId": instance.team_id,
            "pointId": instance.point_id,
            "challengeId": instance.challenge_id,
            "generation": instance.generation,
        }

    def _require(self, instance_id: str) -> _Instance:
        instance = self._by_instance.get(instance_id)
        if instance is None:
            raise KeyError(instance_id)
        return instance
