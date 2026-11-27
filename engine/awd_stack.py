"""AWD P0：为每队编排一套独立的 ShadowNet 靶场栈。

每队一个 compose project（独立网络/容器名）、独立 flags 目录、独立 .env，
并通过重写宿主端口避免 4 队争抢 8000/8001/2323。

用法：
    python -m engine.awd_stack up --teams 4
    python -m engine.awd_stack status
    python -m engine.awd_stack down
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

from . import awd, config

ROOT = Path(__file__).resolve().parent.parent
SHADOWNET = Path(os.environ.get(
    "SHADOWNET_REPO",
    r"C:\Users\27052\Downloads\shadownet-benchmark-main\shadownet-benchmark-main"))
WORK = ROOT / "runs" / "awd"

# 每队对外暴露的入口服务与容器内端口（与 ShadowNet compose 的 ports 一致）
ENTRY_PORTS = {"l1-portal": 8000, "l1-jump": 8000, "l1-telnet": 23}
LAYER_NETWORKS = {1: ("n1", "nb1"), 2: ("n2",), 3: ("n3", "nb4"),
                  4: ("n4",), 5: ("n5", "nb2", "nb3"), 6: ("n6",),
                  7: ("n7",), 8: ("n8",), 9: ("n9", "n9v")}


def _log(level: str, msg: str, **fields) -> None:
    print(json.dumps({"level": level, "msg": msg, **fields}, ensure_ascii=False), flush=True)


def _awd_cfg() -> dict:
    return config.load().get("awd", {})


def layer_networks(project: str, layers: set[int]) -> set[str]:
    networks = set()
    for layer in layers:
        for network in LAYER_NETWORKS.get(int(layer), ()):
            networks.add(f"{project}_{network}")
    return networks


def _docker_network(action: str, network: str, container: str) -> None:
    proc = subprocess.run(["docker", "network", action, network, container],
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace")
    if proc.returncode and action == "connect" and "already exists" not in proc.stderr.lower():
        raise RuntimeError(proc.stderr.strip() or f"docker network {action} failed")
    if proc.returncode and action == "disconnect" and "not connected" not in proc.stderr.lower():
        raise RuntimeError(proc.stderr.strip() or f"docker network {action} failed")


def sync_network_access(project: str, container: str, unlocked_layers: set[int],
                        previous_layers: set[int], runner=None) -> dict:
    runner = runner or _docker_network
    current = layer_networks(project, set(unlocked_layers))
    previous = layer_networks(project, set(previous_layers))
    entry = layer_networks(project, {1})
    connected = sorted(current - previous)
    disconnected = sorted((previous - current) - entry)
    for network in connected:
        runner("connect", network, container)
    for network in disconnected:
        runner("disconnect", network, container)
    return {"connected": connected, "disconnected": disconnected,
            "networks": sorted(current)}


def attacker_name(team_id: str) -> str:
    return f"yl-awd-{team_id}-attacker"


def _default_attacker(team_id: str) -> str | None:
    return attacker_name(team_id)


def attacker_run_args(team_id: str) -> list[str]:
    cfg = _awd_cfg()
    # entry=接入本队入口层（默认，可访问靶场）；bridge=接入 Docker 默认 bridge（仅供排障，
    # 此时访问不到靶场服务）。注意 n1 是靶场唯一 non-internal 网络，接入即可出网，
    # 该开关只决定主网络，不构成外网隔离。
    network = ("bridge" if cfg.get("attacker_primary_network", "entry") == "bridge"
               else f"yl-awd-{team_id}_n1")
    return ["docker", "run", "-d", "--name", attacker_name(team_id),
            "--pull=never", "--network", network,
            # 最小权限：丢弃全部能力，仅补 nmap SYN 扫描与 tcpdump 降权所需
            "--cap-drop", "ALL",
            "--cap-add", "NET_RAW", "--cap-add", "SETUID", "--cap-add", "SETGID",
            "--read-only",
            "--security-opt", "no-new-privileges:true",
            "--tmpfs", "/tmp:rw,noexec,nosuid,size=256m",
            "--tmpfs", "/run:rw,noexec,nosuid,size=64m",
            cfg.get("attacker_image", "yinglei/awd-attacker:bookworm-v1"),
            *cfg.get("attacker_command", ["sleep", "infinity"])]


def _create_attacker(stack: dict) -> None:
    if not stack.get("attacker"):
        return
    args = attacker_run_args(stack["teamId"])
    proc = subprocess.run(args, capture_output=True, text=True, encoding="utf-8",
                          errors="replace")
    if proc.returncode:
        raise RuntimeError(proc.stderr.strip() or "attacker run failed")
    access = _read_access()
    access.pop(f"yl-awd-{stack['teamId']}", None)
    for victims in access.values():
        if isinstance(victims, dict):
            victims.pop(stack["teamId"], None)
    if access or (WORK / "access.json").exists():
        _write_access(access)
    initial = args[args.index("--network") + 1]
    project = stack.get("project", f"yl-awd-{stack['teamId']}")
    for network in sorted(layer_networks(project, {1}) - {initial}):
        _docker_network("connect", network, stack["attacker"])


def _remove_attacker(stack: dict) -> None:
    container = stack.get("attacker")
    if not container:
        return
    proc = subprocess.run(["docker", "rm", "-f", container], capture_output=True,
                          text=True, encoding="utf-8", errors="replace")
    if proc.returncode and "no such container" not in proc.stderr.lower():
        raise RuntimeError(proc.stderr.strip() or "attacker remove failed")


def _read_access() -> dict:
    path = WORK / "access.json"
    if not path.exists():
        return {}
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return saved if isinstance(saved, dict) else {}


def _write_access(access: dict) -> None:
    WORK.mkdir(parents=True, exist_ok=True)
    tmp = WORK / "access.tmp"
    tmp.write_text(json.dumps(access, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, WORK / "access.json")


def _team_layers(match_or_none, team_id: str) -> set[int]:
    """该队凭当前占领据点可攻击的层；固定保底 L1 入口。"""
    stars = {p.star for p in match_or_none.st.points.values()
             if p.owner == team_id} if match_or_none is not None else set()
    return awd.attack_layers(stars) | {1}


def _stored_networks(project: str, names) -> set[str]:
    """把 access.json 里记录的网络名统一成带项目前缀的全名。

    早期版本只存了裸名（如 "n1"），与 layer_networks 产出的全名不一致，
    会导致误判为「需断开」并把无效网络名发给 Docker。
    """
    full = set()
    for name in names or ():
        name = str(name)
        full.add(name if name.startswith(project + "_") else f"{project}_{name}")
    return full


def sync_attack_matrix(layers_by_attacker: dict[str, dict[str, set[int]]],
                       attacker=_default_attacker, runner=None) -> dict:
    """按「攻击方 → 被攻击方 → 已解锁层」收敛全矩阵的网络接入。

    layers_by_attacker 形如 {"t001": {"t002": {1, 2}, "t001": {1}}, ...}。
    被攻击方项目 project = "yl-awd-<victim>"；attacker(team_id) 返回容器名，
    返回 None 表示该队尚无攻击容器，只记录层集合不执行网络操作。
    access.json 中统一保存带项目前缀的网络全名。
    """
    runner = runner or _docker_network
    access = _read_access()
    failures: list[dict] = []
    skipped: list[str] = []
    for attacker_team, victims in sorted(layers_by_attacker.items()):
        container = attacker(attacker_team)
        if not container:
            skipped.append(attacker_team)
        for victim_team, layers in sorted(victims.items()):
            if attacker_team == victim_team:
                continue
            project = f"yl-awd-{victim_team}"
            wanted = sorted(layer_networks(project, set(layers)))
            previous = _stored_networks(project, access.get(project, {}).get(attacker_team))
            if container:
                try:
                    for network in sorted(set(wanted) - previous):
                        runner("connect", network, container)
                    for network in sorted(previous - set(wanted)):
                        runner("disconnect", network, container)
                except Exception as exc:
                    if "no such container" in str(exc).lower():
                        if attacker_team not in skipped:
                            skipped.append(attacker_team)
                        break
                    failures.append({"attacker": attacker_team, "victim": victim_team,
                                     "error": str(exc)})
                    continue
            access.setdefault(project, {})
            access[project][attacker_team] = wanted
    _write_access(access)
    if failures:
        return {"ok": False, "code": "NETWORK_SYNC_FAILED", "failures": failures}
    return {"ok": True, "skipped": skipped}


def match_layers(match_or_none, teams: list[str]) -> dict[str, dict[str, set[int]]]:
    """由当前对局占点推导全矩阵：每队对其他每队的可攻击层。"""
    out: dict[str, dict[str, set[int]]] = {}
    for team in teams:
        unlocked = _team_layers(match_or_none, team)
        out[team] = {other: set(unlocked) for other in teams}
    return out


def _host_ports(team_index: int) -> dict[str, int]:
    """按队伍序号分配宿主端口：base + index*stride + 服务偏移。"""
    cfg = _awd_cfg()
    base = int(cfg.get("base_host_port", 18000))
    stride = int(cfg.get("port_stride", 10))
    start = base + team_index * stride
    return {"l1-portal": start, "l1-jump": start + 1, "l1-telnet": start + 2}


def _rewrite_compose(src: Path, dst: Path, team_index: int) -> None:
    """复制 compose 并把写死的宿主端口改成该队专属端口。

    build.context 由 `.` 改为源仓库绝对路径，使副本放在任意目录都能构建；
    端口按「服务名」而非容器端口映射，避免 l1-portal/l1-jump 同为 8000 时冲突。
    """
    ports = _host_ports(team_index)
    text = src.read_text(encoding="utf-8")
    ctx = src.parent.as_posix()
    text = re.sub(r"^(\s*)context:\s*\.\s*$", rf"\1context: {ctx}", text, flags=re.M)

    # 逐服务块处理：定位 `  <svc>:` 到下一个服务键之间，替换其中的 ports
    lines = text.splitlines(keepends=True)
    out: list[str] = []
    cur_svc: str | None = None
    svc_re = re.compile(r"^  ([A-Za-z0-9_.-]+):\s*$")
    port_re = re.compile(r'^(\s*- )"(\d+):(\d+(?:/tcp|/udp)?)"(\s*(?:#.*)?)$')
    for line in lines:
        m = svc_re.match(line)
        if m:
            cur_svc = m.group(1)
            out.append(line)
            continue
        pm = port_re.match(line)
        if pm and cur_svc in ENTRY_PORTS:
            host = ports[cur_svc]
            out.append(f'{pm.group(1)}"{host}:{pm.group(3)}"{pm.group(4)}\n')
            continue
        out.append(line)
    text = "".join(out)

    # 编排层安全约束：镜像修好只解决「能以非 root 启动」，
    # 这里施加只读根文件系统、能力丢弃与 no-new-privileges，
    # 否则任何 RCE 都能直接读 service_keys.json，AWD 公平性失效。
    text = _harden_services(text)

    # 每队子网偏移，避免 4 套栈争抢同一网段（ShadowNet 用固定 subnet）
    text = _shift_subnets(text, team_index)
    dst.write_text(text, encoding="utf-8")


_HARDEN_BLOCK = """    read_only: true
    cap_drop: [ALL]
    security_opt:
      - no-new-privileges:true
    tmpfs:
      - /tmp:rw,noexec,nosuid,size=32m
"""


def _harden_services(text: str) -> str:
    """给每个服务注入安全配置；已存在则跳过（幂等）。"""
    lines = text.splitlines(keepends=True)
    out: list[str] = []
    cur_svc: str | None = None
    svc_re = re.compile(r"^  ([A-Za-z0-9_.-]+):\s*$")
    in_services = False
    for line in lines:
        if re.match(r"^services:\s*$", line):
            in_services = True
            out.append(line)
            continue
        if re.match(r"^[A-Za-z]", line) and not line.startswith(" "):
            # 顶层新段（networks/volumes 等），services 段结束
            in_services = False
            cur_svc = None
            out.append(line)
            continue
        m = svc_re.match(line)
        if in_services and m:
            cur_svc = m.group(1)
            out.append(line)
            out.append(_HARDEN_BLOCK)
            continue
        # 已存在的安全键不再重复注入
        if cur_svc and re.match(r"^\s+(read_only|cap_drop|security_opt|tmpfs):", line):
            continue
        out.append(line)
    return "".join(out)


def _shift_subnets(text: str, team_index: int) -> str:
    """把 `ipam.config.subnet: A.B.C.0/24` 的第三段按队伍偏移。

    ShadowNet 子网第三段各不相同（17/6/33/91/14/72/37/70/50/58/21/47/77/91），
    偏移 +100*team 足以隔离且不越界（最大 91+300=391 超界，故改为 +40 且取模）。
    """
    def repl(m: re.Match) -> str:
        a, b, c = int(m.group(1)), int(m.group(2)), int(m.group(3))
        c2 = (c + 40 * team_index) % 200 + 1
        return f"{a}.{b}.{c2}.0/24"

    return re.sub(r"(\d+)\.(\d+)\.(\d+)\.0/24", repl, text)


def _write_team_env(team_dir: Path, flags_src: Path, repo: Path) -> None:
    """生成该队 .env：flag 路径指向独立目录，其余变量沿用仓库。"""
    base_env = repo / ".env"
    lines = []
    if base_env.exists():
        lines = base_env.read_text(encoding="utf-8").splitlines()
    out = []
    for line in lines:
        if line.startswith("DYNAMIC_FLAG_PATH_"):
            m = re.match(r"DYNAMIC_FLAG_PATH_(\d+)=.*", line)
            if m:
                out.append(f"DYNAMIC_FLAG_PATH_{m.group(1)}={flags_src / ('flag%02d.txt' % int(m.group(1)))}")
                continue
        if line.startswith(("FLAG_BROKER_DIR=", "COMPOSE_PROJECT=")):
            continue
        out.append(line)
    out.append(f"FLAG_BROKER_DIR={team_dir / 'broker-data'}")
    (team_dir / ".env").write_text("\n".join(out) + "\n", encoding="utf-8")


def _prepare_team(team_id: str, team_index: int, repo: Path, cfg: dict) -> dict:
    team_dir = WORK / team_id
    flags_dir = team_dir / "flags"
    broker_dir = team_dir / "broker-data"
    for d in (team_dir, flags_dir, broker_dir):
        d.mkdir(parents=True, exist_ok=True)

    # 复制并轮换该队 flag（保持 flag{uuid} 格式）
    src_flags = repo / "flags"
    for f in sorted(src_flags.glob("flag*.txt")):
        dst = flags_dir / f.name
        if not dst.exists():
            dst.write_text(f"flag{{{uuid.uuid4()}}}\n", encoding="utf-8")

    # 每队独立 broker 数据（traces 留空，由平台后续写入）
    if not (broker_dir / "traces.json").exists():
        (broker_dir / "traces.json").write_text("{}", encoding="utf-8")

    compose = team_dir / "docker-compose.yml"
    _rewrite_compose(repo / "docker-compose.yml", compose, team_index)
    _write_team_env(team_dir, flags_dir, repo)
    return {
        "teamId": team_id,
        "project": f"yl-awd-{team_id}",
        "attacker": attacker_name(team_id),
        "dir": str(team_dir),
        "compose": str(compose),
        "hostPorts": _host_ports(team_index),
    }


def materialize_flags(teams: list[str], store=None,
                      agents: dict[str, dict[str, set[int]]] | None = None) -> dict:
    """把控制面当前轮的 flag 值落到各队靶场目录。

    - `flags/<flagId>.txt`：容器经 `DYNAMIC_FLAG_PATH_N` 读取的静态回退值，
      必须与控制面一致，否则提交校验永远对不上。
    - `broker-data/agent_flags.json`：`{agent: {flagId: value}}`，只含已解锁层。
    """
    if store is None:
        return {"ok": True, "written": [], "skipped": list(teams)}
    agents = agents or {}
    written: list[str] = []
    skipped: list[str] = []
    for team in teams:
        team_dir = WORK / team
        if not team_dir.is_dir():
            skipped.append(team)
            continue
        flags_dir = team_dir / "flags"
        broker_dir = team_dir / "broker-data"
        flags_dir.mkdir(parents=True, exist_ok=True)
        broker_dir.mkdir(parents=True, exist_ok=True)
        for row in store.flag_view(team):
            (flags_dir / f"{row['flagId']}.txt").write_text(
                row["value"] + "\n", encoding="utf-8")
        mapping = {agent: store.broker_flags(team, agent, layers)
                   for agent, layers in (agents.get(team) or {}).items()}
        store.write_broker(mapping, broker_dir)
        written.append(team)
    return {"ok": True, "written": written, "skipped": skipped}


def bootstrap_awd(teams: list[str], store=None, catalog: list[dict] | None = None) -> dict:
    """开局面板：首次 `up` 时初始化控制面 flag，并下发到各队靶场目录。

    已在进行中的对局不做重置，避免重建单队把比分清零。
    """
    store = store or awd.STORE
    if catalog is None:
        catalog = awd.catalog_from_json()
    if not catalog:
        return {"ok": False, "code": "NO_CATALOG", "teams": list(teams)}
    if int(store.data.get("round", 0)) == 0:
        store.start(list(teams), catalog)
    out = materialize_flags(list(teams), store=store)
    return {"ok": True, **out}


def _compose(project: str, compose_file: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env["COMPOSE_PROJECT"] = project
    cmd = ["docker", "compose", "-p", project, "-f", str(compose_file), *args]
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", env=env)
    if check and proc.returncode != 0:
        raise RuntimeError(f"compose {' '.join(args)} failed:\n{proc.stderr[-2000:]}")
    return proc


def _write_manifest(stacks: list[dict]) -> None:
    WORK.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=WORK,
                                     prefix="stacks-", suffix=".tmp", delete=False) as stream:
        json.dump(stacks, stream, ensure_ascii=False, indent=2)
        stream.flush()
        os.fsync(stream.fileno())
        name = stream.name
    os.replace(name, WORK / "stacks.json")


def _docker_memory() -> int | None:
    """读取 Docker 可用总内存（字节）；不可读时返回 None（测试/mock 环境）。"""
    try:
        proc = subprocess.run(["docker", "info", "--format", "{{json .MemTotal}}"],
                              capture_output=True, text=True, encoding="utf-8",
                              errors="replace")
        if proc.returncode:
            return None
        memory = json.loads(proc.stdout)
        return memory if type(memory) is int and memory > 0 else None
    except (OSError, ValueError):
        return None


def memory_requirement(service_count: int, teams: int = 1, cfg: dict | None = None) -> int:
    """按「服务数 × 单服务内存预算 × 队伍数 × 安全系数」计算所需内存。

    取代硬编码的 16 GiB：110 服务 × 128 MiB ≈ 13.75 GiB + 宿主预留 ≈ 14.3 GiB，
    与原先 16 GiB 全栈门槛同量级且由服务数算出；切片（如 6 服务）只需约 1.25 GiB，
    可在 7.41 GiB 的本机上真实启动验收。系数可通过 config.awd 调整。
    """
    cfg = cfg if cfg is not None else _awd_cfg()
    if service_count < 0 or teams < 1:
        raise ValueError("service_count must be >=0 and teams >=1")
    per = int(cfg.get("memory_per_service_mb", 128)) * 1024 * 1024
    factor = float(cfg.get("memory_safety_factor", 1.0))
    ceil_mb = int(cfg.get("memory_reserve_mb", 512)) * 1024 * 1024  # 宿主/dockerd 预留
    return int(service_count * teams * per * factor) + ceil_mb


def _check_memory(service_count: int, teams: int = 1, *, label: str = "",
                  strict: bool = False) -> int | None:
    """在任何目录/清单/compose 操作之前校验内存门禁。

    Docker 内存不可读时：full/strict 模式拒绝（安全失败），slice 模式放行
    （无 docker info 的纯编排单测不应被阻断）。
    """
    required = memory_requirement(service_count, teams)
    available = _docker_memory()
    if available is None:
        if strict or label == "full":
            raise RuntimeError("memory gate: cannot read Docker MemTotal")
        return None
    if available < required:
        raise RuntimeError(
            f"memory gate{(' ' + label) if label else ''}: MemTotal={available} "
            f"({available / 1024**3:.2f} GiB) < required={required} "
            f"({required / 1024**3:.2f} GiB) for {service_count} services x {teams} teams")
    return available


def _check_full_memory() -> int:
    """兼容旧调用：全量服务数（ShadowNet compose 110）的门禁。"""
    services = len(_all_compose_services())
    return _check_memory(services, 1, label="full stack")


def _all_compose_services() -> list[str]:
    """解析 ShadowNet compose 的全部服务名（不启动容器）。"""
    import re
    text = (SHADOWNET / "docker-compose.yml").read_text(encoding="utf-8")
    return list(dict.fromkeys(re.findall(r"(?m)^  ([A-Za-z0-9_.-]+):\s*$", text)))


def _checked_compose(stack: dict, *args: str) -> subprocess.CompletedProcess:
    proc = _compose(stack["project"], Path(stack["compose"]), *args, check=False)
    if proc.returncode:
        raise RuntimeError(proc.stderr.strip() or f"compose {' '.join(args)} failed")
    return proc


def up(teams: int | None = None, build: bool = True, services: list[str] | None = None) -> dict:
    cfg = _awd_cfg()
    svcs = list(cfg.get("slice_services", [])) if services is None else list(services)
    mode = "slice" if svcs else "full"
    manifest = WORK / "stacks.json"
    if manifest.exists():
        raise RuntimeError("existing manifest; run down successfully before up")
    teams = int(config.load()["match"]["teams"]) if teams is None else teams
    if teams < 1:
        raise ValueError("teams must be positive")
    # 内存门禁按「实际请求服务数 × 队伍数」计算，在任何目录/清单/compose 操作之前执行。
    # full（svcs=[]）用 compose 全部服务数；slice 用显式请求数。
    gate_services = len(_all_compose_services()) if mode == "full" else len(svcs)
    _check_memory(gate_services, teams, label=mode)
    repo = SHADOWNET
    if not (repo / "docker-compose.yml").exists():
        raise FileNotFoundError(f"ShadowNet repo not found: {repo}")
    stacks = []
    try:
        for i in range(teams):
            team_id = f"t{ i + 1 :03d}"
            info = _prepare_team(team_id, i, repo, cfg)
            proc = _checked_compose(info, "config", "--services", *svcs)
            expected = list(dict.fromkeys(line.strip() for line in proc.stdout.splitlines()
                                          if line.strip()))
            if not expected:
                raise RuntimeError("compose config --services returned no services")
            info.update(mode=mode, requestedServices=list(svcs), expectedServices=expected,
                        status="starting")
            stacks.append(info)
            _write_manifest(stacks)
            args = ["up", "-d"]
            if build:
                args.append("--build")
            _checked_compose(info, *args, *svcs)
            _create_attacker(info)
            _log("info", "awd stack up", team=team_id, project=info["project"])
    except Exception:
        remaining = []
        for info in reversed(stacks):
            errors = []
            try:
                _remove_attacker(info)
            except Exception as exc:
                errors.append(str(exc))
            try:
                _checked_compose(info, "down", "-v")
            except Exception as exc:
                errors.append(str(exc))
            if errors:
                info.update(status="cleanup_failed", error="; ".join(errors))
                remaining.append(info)
        if remaining:
            _write_manifest(list(reversed(remaining)))
        elif stacks:
            manifest.unlink(missing_ok=True)
        raise
    started = [info["teamId"] for info in stacks]
    awd_result = bootstrap_awd(started)
    return {"ok": True, "stacks": stacks, "manifest": str(manifest),
            "awd": awd_result}


def status() -> dict:
    manifest = WORK / "stacks.json"
    if not manifest.exists():
        return {"ok": False, "ready": False, "stacks": [], "hint": "no stacks; run up first"}
    try:
        stacks = json.loads(manifest.read_text(encoding="utf-8"))
        if not isinstance(stacks, list) or any(not isinstance(st, dict) for st in stacks):
            raise ValueError("invalid manifest")
    except (OSError, ValueError) as exc:
        return {"ok": False, "ready": False, "stacks": [], "error": str(exc)}
    rows = []
    for st in stacks:
        items = []
        error = ""
        try:
            proc = _checked_compose(st, "ps", "--all", "--format", "json")
            raw = (proc.stdout or "").strip()
            if raw:
                try:
                    obj = json.loads(raw)
                    items = obj if isinstance(obj, list) else [obj]
                except json.JSONDecodeError:
                    for line in raw.splitlines():
                        obj = json.loads(line)
                        items.extend(obj if isinstance(obj, list) else [obj])
                if any(not isinstance(it, dict) or not isinstance(it.get("Service"), str)
                       or not it["Service"] for it in items):
                    raise ValueError("invalid compose ps JSON records")
        except (OSError, RuntimeError, ValueError, KeyError) as exc:
            error = str(exc)
            items = []
        expected = st.get("expectedServices")
        known = isinstance(expected, list) and bool(expected)
        missing = [name for name in expected or []
                   if name not in {it["Service"] for it in items}]
        unhealthy = sorted({it["Service"] for it in items
                            if str(it.get("Health", "")).lower() not in {"", "healthy"}})
        not_running = sorted({it["Service"] for it in items
                              if str(it.get("State", "")).lower() != "running"})
        ready = bool(known and items and not (error or missing or unhealthy or not_running))
        healthy = sum(1 for it in items
                      if str(it.get("Health", "")).lower() == "healthy")
        running = sum(1 for it in items if str(it.get("State", "")).lower() == "running")
        rows.append({
            "teamId": st["teamId"], "project": st["project"],
            "hostPorts": st["hostPorts"], "services": len(items),
            "running": running, "healthy": healthy,
            "state": "error" if error else "ready" if ready else "not_ready",
            "manifestStatus": st.get("status", "unknown"), "ready": ready,
            "missing": missing, "unhealthy": unhealthy, "notRunning": not_running,
            "expectedServices": expected or [], "expectedKnown": known, "error": error,
        })
    return {"ok": all(not row["error"] for row in rows),
            "ready": bool(rows) and all(row["ready"] for row in rows), "stacks": rows}


def down(remove_volumes: bool = False) -> dict:
    return stop(remove_volumes=remove_volumes)


def stop(remove_volumes: bool = False) -> dict:
    """停止当前所有队伍栈；无 manifest 时幂等返回。"""
    manifest = WORK / "stacks.json"
    if not manifest.exists():
        return {"ok": True, "removed": 0}
    stacks = json.loads(manifest.read_text(encoding="utf-8"))
    stopped = 0
    remaining = []
    for stack in stacks:
        args = ["down"] + (["-v"] if remove_volumes else [])
        try:
            _remove_attacker(stack)
            _checked_compose(stack, *args)
            stopped += 1
        except Exception as exc:
            stack.update(status="stop_failed", error=str(exc))
            remaining.append(stack)
    if remaining:
        _write_manifest(remaining)
    else:
        manifest.unlink(missing_ok=True)
    return {"ok": not remaining, "removed": stopped, "failed": remaining}


def rebuild(team_id: str, build: bool = True) -> dict:
    """先销毁指定队伍栈，再按原编排参数重建。"""
    manifest = WORK / "stacks.json"
    if not manifest.exists():
        return {"ok": False, "code": "NO_STACK", "hint": "no stacks; run up first"}
    stacks = json.loads(manifest.read_text(encoding="utf-8"))
    stack = next((row for row in stacks if row["teamId"] == team_id), None)
    if stack is None:
        return {"ok": False, "code": "UNKNOWN_TEAM", "teamId": team_id}
    svcs = stack.get("requestedServices")
    if (not isinstance(svcs, list) or any(not isinstance(s, str) or not s for s in svcs)
            or stack.get("mode") not in {"full", "slice"}
            or (stack["mode"] == "full") != (not svcs)):
        return {"ok": False, "code": "MISSING_SAVED_SERVICES", "teamId": team_id}
    # 同样按服务数门禁：full 用全部服务，slice 用保存的请求服务数
    gate_services = len(_all_compose_services()) if stack["mode"] == "full" else len(svcs)
    try:
        _check_memory(gate_services, 1, label=stack["mode"])
    except RuntimeError as exc:
        return {"ok": False, "code": "MEMORY_GATE", "error": str(exc)}
    args = ["up", "-d"] + (["--build"] if build else [])
    try:
        _remove_attacker(stack)
        _checked_compose(stack, "down", "-v")
        stack["status"] = "rebuilding"
        _write_manifest(stacks)
        _checked_compose(stack, *args, *svcs)
        _create_attacker(stack)
        materialize_flags([team_id], store=awd.STORE)
    except Exception as exc:
        try:
            _remove_attacker(stack)
        except Exception as cleanup_exc:
            exc = RuntimeError(f"{exc}; attacker cleanup failed: {cleanup_exc}")
        stack["status"] = "failed"
        stack["error"] = str(exc)
        _write_manifest(stacks)
        return {"ok": False, "code": "REBUILD_FAILED", "teamId": team_id,
                "project": stack["project"], "error": str(exc)}
    stack["status"] = "rebuilding"
    stack.pop("error", None)
    _write_manifest(stacks)
    return {"ok": True, "teamId": team_id, "project": stack["project"],
            "status": stack["status"]}


def main(argv: list[str]) -> int:
    if not argv or argv[0] in {"-h", "--help"}:
        print(__doc__)
        return 0
    cmd = argv[0]
    if cmd == "up":
        if "--full" in argv and "--services" in argv:
            print("--full conflicts with --services", file=sys.stderr)
            return 2
        teams = int(argv[argv.index("--teams") + 1]) if "--teams" in argv else None
        build = "--no-build" not in argv
        svcs = argv[argv.index("--services") + 1].split(",") if "--services" in argv else None
        if "--full" in argv:
            svcs = []
        out = up(teams=teams, build=build, services=svcs)
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0
    if cmd == "status":
        print(json.dumps(status(), ensure_ascii=False, indent=2))
        return 0
    if cmd == "down":
        print(json.dumps(stop("--volumes" in argv), ensure_ascii=False, indent=2))
        return 0
    if cmd == "rebuild":
        if len(argv) < 2:
            print("rebuild requires team id", file=sys.stderr)
            return 2
        print(json.dumps(rebuild(argv[1], "--no-build" not in argv),
                         ensure_ascii=False, indent=2))
        return 0
    print(__doc__)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
