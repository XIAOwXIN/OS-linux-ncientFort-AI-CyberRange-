/* 营垒鏖战 · 对局沙盘：3D 等距沙盘 + 实时事件流，无构建、无第三方依赖。 */
(() => {
  "use strict";

  const CAM = { cx: 440, baseY: 72, sx: 28, sy: 14 };
  const HEIGHT = { 1: 8, 2: 13, 3: 20, 4: 29, 5: 40 };
  const HALF_W = { 1: 11, 2: 12, 3: 14, 4: 16, 5: 20 };
  const STAR_STROKE = { 5: "#f6df9b", 4: "#e0b64a", 3: "#c2cfdd", 2: "#6d7f91", 1: "#4b5c6d", 0: "#b06a6a" };
  const RES_LABEL = { food: "粮", stone: "石", iron: "铁", "": "堡" };
  /* 地形语义：与 engine/map.py 的 terrain 字段一一对应 */
  const TERRAIN_LABEL = {
    plain: "平原", forest: "林地", hill: "丘陵", mountain: "山地",
    marsh: "泽地", ford: "渡口", plateau: "高地", pass: "关隘",
  };
  const TERRAIN_COLOR = {
    plain: "#6f7f4f", forest: "#2f6b3f", hill: "#8a6f3e", mountain: "#6b6f78",
    marsh: "#3f6f6b", ford: "#3f6fa0", plateau: "#9a7f3f", pass: "#8a4b3f",
  };

  const FAMILY = {
    RECON_SCAN: "search", RECON_AREA: "search", TRACE_FOLLOW: "search",
    COUNTER_RECON: "search", PROBE: "search", MAP_REVEALED: "search",
    MODULE_EXPOSED: "search", ANALYSIS_MASTERED: "search", ANALYSIS_UNLOCKED: "search",
    INTEL_DECAY: "search",
    IMPLANT_PLANTED: "covert", EXFILTRATED: "covert", THREAT_HUNT: "covert",
    IMPLANT_FOUND: "covert", INFLUENCE_STARTED: "covert", INFLUENCE_TICK: "covert",
    INFLUENCE_ENDED: "covert", INFLUENCE_COUNTERED: "covert",
    LOCKED: "system",
    POINT_RAIDED: "attack", AMBUSH_SET: "attack", AMBUSH_HIT: "attack",
    ATTRIBUTION_HIT: "attack", MILITIA_CLEARED: "attack", DANGER_DECOY_TRIGGERED: "attack",
    SIEGE_DEPLOYED: "breach", BREACH_STARTED: "breach", LAYER_RESOLVED: "breach",
    RIVER_CROSSING: "breach",
    BREACH_SUCCEEDED: "breach", VAULT_DISPOSED: "breach", SESSION_EXPIRED: "breach",
    POINT_CAPTURED: "breach",
    FORTIFIED: "build", WALL_BUILT: "build", HONEYPOT_SET: "build",
    OUTPOST_BUILT: "build", SUPPLY_ROUTE_BUILT: "build", SUPPLY_ROUTE_BLOCKED: "build",
    POINT_UPGRADED: "build", STAGE_UNLOCKED: "build",
    GARRISONED: "hold", REPAIRED: "hold", MAINTAINED: "hold",
    WATCHTOWER_BUILT: "hold", REINFORCED: "hold", LAST_STAND: "hold",
    RESOURCE_TICK: "res", SCORE_APPLIED: "res", SCORE_CAPPED: "res", POINT_STATE_CHANGED: "res",
    INTEL_EXTRACTED: "res",
    INTENT_SUBMITTED: "collab", QUOTA_GRANTED: "collab", QUOTA_DENIED: "collab",
    CONFLICT: "collab", TEAM_MSG: "collab",
    EBPF_ANOMALY: "system", EBPF_SYSCALL_SUMMARY: "system",
  };
  const FAMILIES = [
    ["all", "全部"], ["search", "搜"], ["covert", "潜"], ["attack", "打"], ["breach", "拆"],
    ["build", "建"], ["hold", "守"], ["res", "资源"], ["collab", "协同"], ["system", "系统"],
  ];
  const TYPE_LABEL = {
    RECON_SCAN: "侦察", MAP_REVEALED: "扫雾", MODULE_EXPOSED: "拆解",
    ANALYSIS_MASTERED: "首次掌握", ANALYSIS_UNLOCKED: "分析升级", INTEL_DECAY: "衰减",
    IMPLANT_PLANTED: "预置", EXFILTRATED: "外传", THREAT_HUNT: "狩猎",
    IMPLANT_FOUND: "猎杀", INFLUENCE_STARTED: "认知", INFLUENCE_TICK: "压制",
    INFLUENCE_ENDED: "消退", INFLUENCE_COUNTERED: "反制",
    LOCKED: "锁定",
    POINT_RAIDED: "突袭", ATTRIBUTION_HIT: "归因", MILITIA_CLEARED: "清剿",
    DANGER_DECOY_TRIGGERED: "诱饵",
    SIEGE_DEPLOYED: "架械", BREACH_STARTED: "开凿", LAYER_RESOLVED: "判定",
    RIVER_CROSSING: "渡河",
    BREACH_SUCCEEDED: "破防", VAULT_DISPOSED: "处置", SESSION_EXPIRED: "中断",
    FORTIFIED: "加固", HONEYPOT_SET: "布饵", GARRISONED: "驻守",
    REPAIRED: "修复", MAINTAINED: "维持", OUTPOST_BUILT: "建点",
    POINT_UPGRADED: "升星", STAGE_UNLOCKED: "解锁",
    TRACE_FOLLOW: "追踪", COUNTER_RECON: "反侦察", PROBE: "试探",
    AMBUSH_SET: "设伏", AMBUSH_HIT: "伏击", WALL_BUILT: "筑墙",
    SUPPLY_ROUTE_BUILT: "补给", SUPPLY_ROUTE_BLOCKED: "补线受阻", WATCHTOWER_BUILT: "望楼",
    REINFORCED: "增援", LAST_STAND: "死守", POINT_CAPTURED: "占都",
    POINT_ABANDONED: "弃点", TEAM_MSG: "通讯",
    INTEL_EXTRACTED: "情报", RESOURCE_TICK: "资源",
    SCORE_APPLIED: "计分", SCORE_CAPPED: "封顶", POINT_STATE_CHANGED: "易主", INTENT_SUBMITTED: "意图",
    QUOTA_GRANTED: "配额", QUOTA_DENIED: "欠额", CONFLICT: "撞车",
    AUTH_DENIED: "越权", PRECOND_FAILED: "前置", TICK_STARTED: "时辰",
    TICK_ENDED: "结算", MATCH_STARTED: "开局", MATCH_ENDED: "终局",
    EBPF_ANOMALY: "内控告警", EBPF_SYSCALL_SUMMARY: "内核调用",
  };
  /* 内核异常类型 → 中文，前端不出现英文枚举 */
  const ANOMALY_LABEL = {
    UNEXPECTED_SHELL: "意外启动命令行",
    SENSITIVE_FILE_ACCESS: "读取敏感文件",
    OUT_OF_WORKSPACE_DELETE: "越权删除",
    LOGIC_LOOP_RESOURCE_WASTE: "逻辑死循环空耗",
  };
  /* 因果链条目 → 中文前缀；链路由 engine/ebpf_monitor/detectors.py 生成 */
  const CHAIN_PREFIX = [
    ["prompt: ", "提示词"], ["tool: ", "工具"],
    ["pid/tid ", "进程/线程"], ["object: ", "目标"],
  ];
  const CHAIN_ACTION_LABEL = { tool_execute: "执行工具", rpc: "远程调用" };
  function chainItem(raw) {
    const text = String(raw ?? "").trim();
    if (!text) return "";
    if (text === "unattributed kernel event") return "未归因的内核事件";
    if (text.startsWith("action: ")) {
      const value = text.slice("action: ".length);
      return `行动：${escapeHtml(CHAIN_ACTION_LABEL[value] || value)}`;
    }
    for (const [prefix, label] of CHAIN_PREFIX) {
      if (text.startsWith(prefix)) {
        return `${label}：${escapeHtml(text.slice(prefix.length))}`;
      }
    }
    if (text.startsWith("/")) return `目标：${escapeHtml(text)}`;
    if (/^[\d.]+:\d+$/.test(text) || /^[0-9a-fA-F:]+:\d+$/.test(text)) {
      return `网络：${escapeHtml(text)}`;
    }
    return `系统调用：${escapeHtml(text)}`;
  }
  const MODE_LABEL = { loot: "掠夺物资", raze: "焚毁", extract: "窃取情报", seize: "接管据点" };
  const ACTION_LABEL = { raid: "袭扰", breach: "破防", raze: "焚毁" };
  /* 城堡类据点的模块 = 国家城防部位：把防护组件映射到可见的城墙结构 */
  const PART_LABEL = ["城墙·边界", "城门·入口", "角楼·监测点", "主堡·核心系统"];
  const partLabel = (p, idx) => (p.star >= 3 ? PART_LABEL[idx % PART_LABEL.length] : "");
  const REASON_LABEL = { capacity: "门票用尽", timeout: "超时", tick_end: "跨时辰作废" };
  const CAUSE_LABEL = { corrupted: "断粮腐化", starved: "弃守", vault_raze: "被焚毁",
                        vault_seize: "被接管", abandon: "主动弃点" };
  const SUPPLY_REASON = { gate_blocked: "敌关扼守", too_long: "超出段数", too_costly: "代价过高",
                          enemy_territory: "穿越敌境", not_owned: "据点易主",
                          no_path: "无路可通", same_point: "同点相连" };
  const SKILL_LABEL = {
    recon_area: "全盘扫雾", recon_scan: "据点侦察", trace_follow: "追踪", counter_recon: "反侦察",
    analyze_module: "持续分析", probe: "试探", raid_point: "袭扰", ambush: "伏击",
    breach: "破防", solve: "逐层攻坚", vault: "处置密室", siege_engine: "架设器械",
    fortify: "加固", fortify_wall: "筑墙", deploy_honeypot: "布设诱饵", build_outpost: "建前哨",
    upgrade_point: "据点升星",
    implant_resident: "预置驻留", exfiltrate: "隐蔽外传", threat_hunt: "威胁狩猎",
    influence_ops: "认知作战", counter_influence: "反制舆情",
    build_supply_route: "修补给线", abandon: "放弃", garrison: "驻守", repair: "修复",
    maintain_vault: "维持", watchtower: "建望楼", reinforce: "增援", last_stand: "死守",
    team_msg: "队内通讯",
  };
  const skillLabel = (s) => SKILL_LABEL[s] || s || "-";

  const $ = (id) => document.getElementById(id);
  const RUN_STATUS_LABEL = {
    pending: "等待启动", running: "进行中", interrupted: "已中断", ended: "已结束", unknown: "状态未知",
  };
  const runStatus = (status) => Object.hasOwn(RUN_STATUS_LABEL, status) ? status : "unknown";
  const isLive = (status) => status === "pending" || status === "running";
  const officialRuns = (runs) => (runs || []).filter((run) => run.runType === "official");
  const app = {
    payload: null, run: null, meta: null, cfg: null,
    points: {}, teams: {}, events: [], sessions: {}, routes: {}, river: [],
    tick: 0, rot: 0, view: "3d", status: "unknown", done: true, lastSeq: 0, fetchSeq: 0,
    zoom: 1, panX: 0, panY: 0,
    fam: new Set(), pointFilter: null, follow: true,
    pollTimer: null, playTimer: null, queue: [], pendingDone: false, pendingResult: null,
    paused: false, speed: 1, netFails: 0,
    replayMs: 0, replaySince: null,
    pulse: new Set(), lastResTick: {},
    focusTeam: null, analyzerPoint: null,
    expanded: new Set(),   // 已展开因果链的告警 seq，重绘时保留展开状态
  };

  /* ---------------- 启动 ---------------- */
  async function boot() {
    try {
      const saved = localStorage.getItem("yl_view");
      if (saved === "2d" || saved === "3d") app.view = saved;
    } catch (err) { /* 隐私模式下忽略 */ }
    bind();
    syncViewBtn();
    let data;
    try {
      data = await (await window.YLUI.apiFetch("/api/runs")).json();
    } catch (err) {
      showEmpty("无法连接对局服务", "请先运行 python -m engine.cli serve");
      return;
    }
    const wanted = new URLSearchParams(location.search).get("run");
    const runs = officialRuns(data.runs);
    const pick = (wanted && runs.find((r) => r.run === wanted))
      || (data.current && runs.find((r) => r.run === data.current))
      || runs[0];
    renderRunPicker(runs, pick?.run);
    if (!pick) {
      showEmpty("暂无正式对局", "请管理员在「管理台」开局，沙盘会随事件流实时推进");
      return;
    }
    await loadRun(pick.run);
    let seen = false;
    try { seen = !!localStorage.getItem("yl_guide_seen"); } catch (err) { /* 隐私模式下忽略 */ }
    if (!seen) openGuide();
  }

  function renderRunPicker(runs, selected) {
    app.runs = runs || [];
    const sel = $("run-picker");
    sel.innerHTML = (runs || []).map((r) =>
      `<option value="${escapeHtml(r.run)}"${r.run === selected ? " selected" : ""}>`
      + `${escapeHtml(r.run)} · ${RUN_STATUS_LABEL[runStatus(r.status)]}</option>`).join("");
    sel.hidden = !runs || !runs.length;
    sel.value = selected || "";
  }

  async function refreshRuns() {
    try {
      const data = await (await window.YLUI.apiFetch("/api/runs")).json();
      renderRunPicker(officialRuns(data.runs), app.run);
    } catch (err) { /* 列表刷新失败不打断回放 */ }
  }

  async function loadRun(name) {
    stopPoll();
    const res = await window.YLUI.apiFetch(`/api/run?run=${encodeURIComponent(name)}`);
    if (!res.ok) {
      showEmpty("对局读取失败", name);
      return;
    }
    initPayload(await res.json());
    syncPlayback();
    refreshRuns();
    if (isLive(app.status)) startPoll();
  }

  function initPayload(payload) {
    app.payload = payload;
    app.run = payload.run;
    app.meta = payload.meta || {};
    app.cfg = payload.config;
    app.tick = 0;
    app.rot = 0;
    app.zoom = 1;
    app.panX = 0;
    app.panY = 0;
    app.lastSeq = 0;
    app.fetchSeq = 0;
    app.queue = [];
    app.pendingDone = false;
    app.pendingResult = null;
    app.paused = false;
    app.replayMs = 0;
    app.replaySince = Date.now();
    app.speed = 1;
    app.sessions = {};
    app.routes = payload.routes || {};
    app.river = payload.river || [];
    app.lastResTick = {};
    app.events = [];
    app.expanded = new Set();
    app.fam = new Set();
    app.pointFilter = null;
    app.analyzerPoint = null;
    app.status = runStatus(app.meta.status);
    app.done = app.status === "ended";
    app.pulse = new Set();
    app.focusTeam = payload.teams?.[0]?.id || null;
    $("analyzer").hidden = true;
    $("report-modal").hidden = true;
    $("empty-state").hidden = true;
    $("legend").innerHTML = [
      ["#f6df9b", "5★ 唯一大城"], ["#e0b64a", "4★ 重装容器"], ["#c2cfdd", "3★ 容器"], ["#6d7f91", "2★ 据点"], ["#4b5c6d", "1★ 据点"],
    ].map(([c, label]) => `<span><i style="background:${c}"></i>${label}</span>`).join("")
      + `<span>析 = 情报覆盖</span><span>凿 = 攻坚进度</span><span>破 = 防线已破</span><span>未解析 = 超分析等级</span>`
      + `<span>地形底色 = 平原/林地/丘陵/山地/泽地/渡口/高地</span><span>关 = 关隘（行军×1.9，跨关攻坚受罚）</span><span>险 = 神兵坛（0★ 残破工事 · 高危区）</span><span>封顶 = 当日预算用尽</span>`;

    const initRes = payload.config.resource.initial_per_team;
    app.points = {};
    payload.points.forEach((p) => {
      app.points[p.id] = {
        ...p, owner: p.spawn, durability: p.maxDurability,
        fortify: 0, garrison: 0, honeypots: p.honeypots || 0, siege: null,
        breached: false, session: null, wall: false,
        modules: (p.modules || []).map((m) => ({ ...m, by: null })),
        cover: { ...(p.cover || {}) },
        coverTick: {},
        coverCap: p.coverCap || payload.config?.analysis?.coverage_cap || 90,
        mastered: [...(p.mastered || [])],
        implants: { ...(p.implants || {}) },
        influence: { ...(p.influence || {}) },
      };
    });
    app.teams = {};
    payload.teams.forEach((t) => {
      app.teams[t.id] = { ...t, resources: { ...initRes }, score: 0,
        intelLevel: t.intelLevel || 0, intelFiles: t.intelFiles || 0,
        stage: t.stage || 0, analysisTier: t.analysisTier || 1,
        mapRevealed: !!t.mapRevealed,
        faded: 0, attributed: 0, breach: 0, raze: 0,
        implanted: t.implanted || 0, hunted: t.hunted || 0, influenced: t.influenced || 0 };
    });

    (payload.events || []).forEach(applyEvent);
    app.fetchSeq = app.lastSeq;
    renderFamFilter();
    renderStatus();
    renderMap();
    renderStrip();
    renderFeed(true);
  }

  /* ---------------- 事件折叠 ---------------- */
  function replayNow() {
    return app.replayMs + (app.replaySince === null ? 0 : Date.now() - app.replaySince);
  }

  function syncReplayClock() {
    if (app.paused && app.replaySince !== null) {
      app.replayMs += Date.now() - app.replaySince;
      app.replaySince = null;
    } else if (!app.paused && app.replaySince === null) {
      app.replaySince = Date.now();
    }
  }

  function formatReplay(ms) {
    const seconds = Math.max(0, Math.floor((ms || 0) / 1000));
    const minutes = Math.floor(seconds / 60);
    const rest = String(seconds % 60).padStart(2, "0");
    return minutes >= 60
      ? `${Math.floor(minutes / 60)}:${String(minutes % 60).padStart(2, "0")}:${rest}`
      : `${String(minutes).padStart(2, "0")}:${rest}`;
  }

  function renderReplayClock() {
    $("feed-clock").textContent = `回放 ${formatReplay(replayNow())}`;
  }

  function applyEvent(ev) {
    ev.replayMs = replayNow();
    app.events.push(ev);
    app.lastSeq = Math.max(app.lastSeq, ev.seq || 0);
    app.tick = Math.max(app.tick, ev.tick || 0);
    const p = ev.payload || {};
    const pt = p.pointId ? app.points[p.pointId] : null;
    if (pt) app.pulse.add(pt.id);

    switch (ev.type) {
      case "MAP_REVEALED": {
        const t = app.teams[ev.team_id];
        if (t) t.mapRevealed = true;
        break;
      }
      case "MODULE_EXPOSED": {
        if (pt) {
          pt.cover[ev.team_id] = p.coverage ?? pt.cover[ev.team_id] ?? 0;
          if (ev.team_id) {
            pt.coverTick = pt.coverTick || {};
            pt.coverTick[ev.team_id] = ev.tick;
          }
        }
        break;
      }
      case "ANALYSIS_MASTERED": {
        if (pt && ev.team_id && !pt.mastered.includes(ev.team_id)) pt.mastered.push(ev.team_id);
        const t = app.teams[ev.team_id];
        if (t && p.tier) t.analysisTier = p.tier;
        break;
      }
      case "INTEL_DECAY": {
        // 引擎只在「失察」时发这条事件；覆盖度本身由前端本地模拟（见 decayLocal）
        (p.faded || []).forEach((tid) => {
          const t = app.teams[tid];
          if (t) t.faded = (t.faded || 0) + 1;
        });
        break;
      }
      case "ANALYSIS_UNLOCKED": {
        const t = app.teams[ev.team_id];
        if (t) t.analysisTier = p.toTier;
        break;
      }
      case "IMPLANT_PLANTED": {
        if (pt) {
          pt.implants = pt.implants || {};
          pt.implants[ev.team_id] = { tick: ev.tick, trace: 0 };
        }
        const t = app.teams[ev.team_id];
        if (t) t.implanted = (t.implanted || 0) + 1;
        break;
      }
      case "EXFILTRATED": {
        if (pt && pt.implants && pt.implants[ev.team_id]) pt.implants[ev.team_id].trace = p.trace;
        const t = app.teams[ev.team_id];
        if (t) { t.intelFiles = p.totalFiles ?? t.intelFiles; t.intelLevel = p.level ?? t.intelLevel; }
        break;
      }
      case "IMPLANT_FOUND": {
        if (pt && pt.implants) delete pt.implants[p.attacker];
        const hunter = app.teams[ev.team_id];
        if (hunter) hunter.hunted = (hunter.hunted || 0) + 1;
        const atk = app.teams[p.attacker];
        if (atk) atk.attributed = (atk.attributed || 0) + 1;
        break;
      }
      case "INFLUENCE_STARTED": {
        if (pt) {
          pt.influence = pt.influence || {};
          pt.influence[ev.team_id] = { until: p.until };
        }
        const t = app.teams[ev.team_id];
        if (t) t.influenced = (t.influenced || 0) + 1;
        break;
      }
      case "INFLUENCE_COUNTERED":
        if (pt) pt.influence = {};
        break;
      case "POINT_UPGRADED":
        if (pt) {
          const key = { 4: "castle_4star", 3: "castle_3star", 2: "resource_2star", 1: "resource_1star" }[p.star];
          const spec = key ? app.cfg?.point?.[key] : null;
          pt.star = p.star;
          if (spec) { pt.maxDurability = spec.durability; pt.durability = spec.durability; }
          pt.protect = app.cfg?.container?.protect?.[String(p.star)] || pt.protect;
          pt.modules = (pt.protect?.features || []).map((name, idx) =>
            ({ idx, key: `M${idx + 1}`, name, by: null }));
          const keep = app.cfg?.analysis?.upgrade_reset ?? 0.4;
          Object.keys(pt.cover || {}).forEach((tid) => {
            pt.cover[tid] = Math.round(pt.cover[tid] * keep * 10) / 10;
          });
          pt.fortify = 0; pt.breached = false; pt.session = null;
        }
        break;
      case "STAGE_UNLOCKED": {
        const t = app.teams[ev.team_id];
        if (t) t.stage = p.stage;
        break;
      }
      case "POINT_STATE_CHANGED":
        if (pt) { pt.owner = p.to; pt.session = null; pt.honeypots = 0; }
        break;
      case "OUTPOST_BUILT":
        if (pt) {
          pt.owner = ev.team_id;
          pt.militia = 0;
          pt.durability = Math.max(Math.round(pt.maxDurability * 0.5), 50);
          pt.fortify = Math.max(pt.fortify || 0, 1);
          pt.breached = false;
        }
        break;
      case "MILITIA_CLEARED":
        if (pt) pt.militia = p.remaining;
        break;
      case "POINT_RAIDED":
        if (pt) {
          pt.durability = p.durabilityAfter;
          if (p.durabilityAfter <= 0) { pt.owner = null; pt.breached = false; }
        }
        break;
      case "SIEGE_DEPLOYED":
        if (pt) pt.siege = ev.team_id;
        break;
      case "BREACH_STARTED":
        if (pt) {
          const layers = Number(app.cfg.breach_session.layer_count[String(pt.star)] || 1);
          app.sessions[p.sessionId] = p.pointId;
          pt.session = { done: 0, capacity: p.capacityK, layers, team: ev.team_id };
        }
        break;
      case "LAYER_RESOLVED": {
        const pid = app.sessions[p.sessionId];
        const sp = pid ? app.points[pid] : null;
        if (sp && sp.session) {
          sp.session.done = Math.max(0, sp.session.done + (p.passed ? 1 : -1));
        }
        break;
      }
      case "BREACH_SUCCEEDED": {
        if (pt) { pt.breached = true; pt.session = null; }
        const bt = app.teams[ev.team_id];
        if (bt) bt.breach = (bt.breach || 0) + 1;
        delete app.sessions[p.sessionId];
        break;
      }
      case "SESSION_EXPIRED":
        if (pt) pt.session = null;
        delete app.sessions[p.sessionId];
        break;
      case "VAULT_DISPOSED": {
        if (pt) {
          pt.breached = false; pt.session = null;
          if (p.mode === "raze") {
            pt.owner = null; pt.durability = 0;
            pt.stock = {};
            pt.implants = {}; pt.influence = {};
            const rt = app.teams[ev.team_id];
            if (rt) rt.raze = (rt.raze || 0) + 1;
          } else {
            pt.durability = Math.max(1, Math.round(pt.durability * 0.3));
          }
        }
        break;
      }
      case "ATTRIBUTION_HIT": {
        const at = app.teams[ev.team_id];
        if (at) at.attributed = (at.attributed || 0) + 1;
        break;
      }
      case "TICK_ENDED":
        decayLocal(p.tick ?? app.tick);
        break;
      case "INTEL_EXTRACTED": {
        const t = app.teams[ev.team_id];
        if (t) { t.intelFiles = p.totalFiles; t.intelLevel = p.level; }
        break;
      }
      case "FORTIFIED":
        if (pt) pt.fortify = p.level;
        break;
      case "REPAIRED":
        if (pt) { pt.durability = p.durability; pt.breached = false; }
        break;
      case "HONEYPOT_SET":
        if (pt) pt.honeypots = p.count;
        break;
      case "DANGER_DECOY_TRIGGERED":
        if (pt) pt.honeypots = p.decoyLeft;
        break;
      case "GARRISONED":
        if (pt) pt.garrison = p.units;
        break;
      case "RESOURCE_TICK": {
        const t = app.teams[ev.team_id];
        if (t) {
          t.resources = { ...p.pool };
          t.score = p.score || 0;
          app.lastResTick[ev.team_id] = ev.tick;
        }
        break;
      }
      case "SCORE_APPLIED": {
        const t = app.teams[ev.team_id];
        if (t && app.lastResTick[ev.team_id] !== ev.tick) t.score += p.delta || 0;
        break;
      }
      default:
        break;
    }
  }

  /* ---------------- 轮询与回放队列 ---------------- */
  function startPoll() {
    stopPoll();
    app.pollTimer = setInterval(poll, 700);
    app.playTimer = setInterval(drain, 300);
  }

  function stopPoll() {
    if (app.pollTimer) { clearInterval(app.pollTimer); app.pollTimer = null; }
    if (app.playTimer) { clearInterval(app.playTimer); app.playTimer = null; }
  }

  async function poll() {
    if (!app.run || !isLive(app.status)) return;
    try {
      const res = await window.YLUI.apiFetch(`/api/live?run=${encodeURIComponent(app.run)}&after=${app.fetchSeq}`);
      if (!res.ok) throw new Error(`http ${res.status}`);
      const data = await res.json();
      reportNet(true);
      if (data.events && data.events.length) {
        app.queue.push(...data.events);
        for (const ev of data.events) app.fetchSeq = Math.max(app.fetchSeq, ev.seq || 0);
      }
      app.status = runStatus(data.status);
      app.meta.status = app.status;
      renderRunPicker(app.runs.map((r) => r.run === app.run ? { ...r, status: app.status } : r), app.run);
      if (app.status === "ended") {
        app.pendingDone = true;
        app.pendingResult = data.result || null;
      }
      if (!isLive(app.status)) {
        if (app.pollTimer) { clearInterval(app.pollTimer); app.pollTimer = null; }
      }
      renderStatus();
      if (!app.queue.length) drain();
    } catch (err) {
      reportNet(false);
    }
  }

  function drain() {
    if (app.paused && app.queue.length) return;
    const batch = app.queue.splice(0, Math.max(1, app.speed));
    if (batch.length) {
      batch.forEach(applyEvent);
      renderStatus();
      renderMap();
      renderStrip();
      renderFeed(false);
      if (app.analyzerPoint) renderAnalyzer(false);
    }
    if (app.pendingDone && !app.queue.length) finishLive();
    else if (!isLive(app.status) && !app.queue.length) stopPoll();
  }

  function finishLive() {
    if (app.done) return;
    app.done = true;
    app.status = "ended";
    app.meta.status = "ended";
    app.meta.done = true;
    if (app.pendingResult) app.payload.result = app.pendingResult;
    stopPoll();
    renderStatus();
    openReport();
    refreshRuns();
  }

  function reportNet(ok) {
    app.netFails = ok ? 0 : app.netFails + 1;
    $("net-banner").hidden = app.netFails < 2;
  }

  function syncPlayback() {
    syncReplayClock();
    $("btn-pause").textContent = app.paused ? "继续" : "暂停";
    $("btn-pause").classList.toggle("on", app.paused);
    $("speed-picker").value = String(app.speed);
  }

  /* ---------------- 沙盘 ---------------- */
  function rotPair(x, y, r) {
    switch (r & 3) {
      case 1: return [16 - y, x];
      case 2: return [16 - x, 16 - y];
      case 3: return [y, 16 - x];
      default: return [x, y];
    }
  }

  function proj(x, y, h = 0) {
    const [rx, ry] = rotPair(x, y, app.rot);
    return { x: CAM.cx + (rx - ry) * CAM.sx, y: CAM.baseY + (rx + ry) * CAM.sy - h, d: rx + ry };
  }

  function shade(hex, k) {
    const n = parseInt(hex.replace("#", ""), 16);
    const f = 1 + k;
    const r = Math.min(255, Math.max(0, Math.round(((n >> 16) & 255) * f)));
    const g = Math.min(255, Math.max(0, Math.round(((n >> 8) & 255) * f)));
    const b = Math.min(255, Math.max(0, Math.round((n & 255) * f)));
    return `rgb(${r},${g},${b})`;
  }

  const FLAT = { x0: 185, y0: 40, step: 32 };

  function flatPair(x, y) {
    const [rx, ry] = rotPair(x, y, app.rot);
    return { x: FLAT.x0 + rx * FLAT.step, y: FLAT.y0 + ry * FLAT.step, d: rx + ry };
  }

  function viewProj(x, y) {
    return app.view === "2d" ? flatPair(x, y) : proj(x, y, 0);
  }

  function boardMarkup() {
    const plate = [[0.4, 0.4], [15.6, 0.4], [15.6, 15.6], [0.4, 15.6]]
      .map(([x, y]) => viewProj(x, y));
    let grid = "";
    for (let i = 1; i < 16; i++) {
      const a = viewProj(i, 0.4), b = viewProj(i, 15.6);
      const c = viewProj(0.4, i), d = viewProj(15.6, i);
      grid += `<line class="sand-grid" x1="${a.x.toFixed(1)}" y1="${a.y.toFixed(1)}" x2="${b.x.toFixed(1)}" y2="${b.y.toFixed(1)}"/>`;
      grid += `<line class="sand-grid" x1="${c.x.toFixed(1)}" y1="${c.y.toFixed(1)}" x2="${d.x.toFixed(1)}" y2="${d.y.toFixed(1)}"/>`;
    }
    const pts = plate.map((q) => `${q.x.toFixed(1)},${q.y.toFixed(1)}`).join(" ");
    if (app.view === "2d") {
      return `<polygon class="sand-base" points="${pts}"/><polygon class="sand-border" points="${pts}"/>${grid}`;
    }
    const lift = plate.map((q) => `${q.x.toFixed(1)},${(q.y + 9).toFixed(1)}`).join(" ");
    return `<polygon class="sand-base" points="${lift}" fill="#0a1118" stroke="#1a2836"/>
      <polygon class="sand-base" points="${pts}"/>
      <polygon class="sand-border" points="${pts}"/>
      ${grid}`;
  }

  function focusTeamObj() { return app.teams[app.focusTeam] || null; }

  function isRevealed() {
    const t = focusTeamObj();
    return !t || !!t.mapRevealed;
  }

  function isMasked(p) {
    const t = focusTeamObj();
    return !!t && (t.analysisTier || 1) < p.star;
  }

  /* 覆盖度衰减：与引擎同参数本地模拟，仅用于显示；裁决仍以服务端事件为准 */
  function decayLocal(tick) {
    const a = app.cfg?.analysis;
    if (!a) return;
    const decay = Number(a.decay_per_tick || 0);
    const grace = Number(a.decay_grace_ticks ?? 0);
    const implantMult = Number(app.cfg?.covert?.implant_decay_mult ?? 1);
    Object.values(app.points).forEach((p) => {
      p.coverTick = p.coverTick || {};
      Object.keys(p.cover || {}).forEach((tid) => {
        const v = p.cover[tid] || 0;
        if (v <= 0) return;
        if (tick - (p.coverTick[tid] ?? -999) <= grace) return;
        const step = decay * (p.implants?.[tid] ? implantMult : 1);
        p.cover[tid] = Math.max(0, Math.round((v - step) * 10) / 10);
      });
      // 认知影响到期即失效（仅展示；仲裁仍在服务端结算）
      Object.keys(p.influence || {}).forEach((tid) => {
        if ((p.influence[tid]?.until ?? 0) <= tick) delete p.influence[tid];
      });
    });
  }

  /* 情报覆盖度：按当前视角队伍读取，模块暴露数由覆盖度推导（与引擎同公式） */
  function coverOf(p) {
    return Math.round((p.cover?.[app.focusTeam] || 0) * 10) / 10;
  }

  function exposedOf(p) {
    const n = (p.modules || []).length;
    if (!n) return 0;
    const cap = p.coverCap || 90;
    return Math.min(n, Math.floor(coverOf(p) * n / cap + 1e-6));
  }

  function isMasteredByFocus(p) {
    return !!(app.focusTeam && (p.mastered || []).includes(app.focusTeam));
  }

  /* 隐蔽战线：只展示当前视角队伍自己的驻留，以及压在本方据点上的认知影响 */
  function implantOf(p) {
    return app.focusTeam ? (p.implants?.[app.focusTeam] || null) : null;
  }

  function influenceOf(p) {
    return Object.entries(p.influence || {}).filter(([, v]) => (v.until ?? 0) > app.tick);
  }

  function covertChip(p) {
    if (implantOf(p)) return ["驻", "#b07bd9"];
    if (p.owner === app.focusTeam && influenceOf(p).length) return ["扰", "#d94b4b"];
    return null;
  }

  function terrainBlobs() {
    return Object.values(app.points).map((p) => {
      const pr = viewProj(p.x, p.y);
      const r = app.view === "2d" ? 25 : 22;
      const color = TERRAIN_COLOR[p.terrain] || TERRAIN_COLOR.plain;
      return `<circle class="terrain-blob" cx="${pr.x.toFixed(1)}" cy="${pr.y.toFixed(1)}" r="${r}" fill="${color}"/>`;
    }).join("");
  }

  function riverMarkup() {
    if (!app.river?.length) return "";
    const pts = app.river.map(([x, y]) => {
      const pr = viewProj(x, y);
      return `${pr.x.toFixed(1)},${pr.y.toFixed(1)}`;
    }).join(" ");
    return `<polyline class="river" points="${pts}"/>`
      + `<polyline class="river-core" points="${pts}"/>`;
  }

  function renderMap() {
    const svg = $("sandbox");
    if (!app.payload) {
      svg.innerHTML = `<g class="viewport" transform="${YLUI.viewTransform(app)}">${boardMarkup()}</g>`;
      return;
    }
    const pts = Object.values(app.points);
    const seen = new Set();
    let roads = "";
    pts.forEach((p) => {
      (p.neighbors || []).forEach((nid) => {
        const key = p.id < nid ? `${p.id}|${nid}` : `${nid}|${p.id}`;
        if (seen.has(key)) return;
        seen.add(key);
        const q = app.points[nid];
        if (!q) return;
        const a = viewProj(p.x, p.y), b = viewProj(q.x, q.y);
        roads += `<line class="road" x1="${a.x.toFixed(1)}" y1="${a.y.toFixed(1)}" x2="${b.x.toFixed(1)}" y2="${b.y.toFixed(1)}"/>`;
        roads += `<line class="road-dash" x1="${a.x.toFixed(1)}" y1="${a.y.toFixed(1)}" x2="${b.x.toFixed(1)}" y2="${b.y.toFixed(1)}"/>`;
      });
    });

    const ordered = pts
      .map((p) => ({ p, pr: viewProj(p.x, p.y) }))
      .sort((a, b) => a.pr.d - b.pr.d);
    const nodes = ordered
      .map(({ p, pr }) => {
        const masked = isMasked(p);
        return app.view === "2d" ? node2dMarkup(p, pr, masked) : nodeMarkup(p, pr, masked);
      })
      .join("");
    const tokens = isRevealed() ? spawnTokens() : "";
    const fog = isRevealed() ? "" : fogVeil();

    svg.innerHTML = `<g class="viewport" transform="${YLUI.viewTransform(app)}">`
      + `${boardMarkup()}${terrainBlobs()}${riverMarkup()}${roads}${tokens}${nodes}${fog}</g>`;
    bindNodes(svg);
    app.pulse.clear();
  }

  /* 开局落位：不占点，只显示队伍位置标记 */
  function spawnTokens() {
    return Object.values(app.teams).map((t) => {
      if (!t.pos) return "";
      const pr = viewProj(t.pos[0], t.pos[1]);
      const focus = t.id === app.focusTeam;
      return `<g class="spawn-token${focus ? " focus" : ""}">
        <circle cx="${pr.x}" cy="${pr.y - 4}" r="${focus ? 7.5 : 6}" fill="${t.hex}" stroke="#0a1118" stroke-width="1.6"/>
        <text x="${pr.x}" y="${pr.y - 1.2}">${escapeHtml(t.name.replace(/^队伍/, ""))}</text>
      </g>`;
    }).join("");
  }

  function fogVeil() {
    const quad = [[0.4, 0.4], [15.6, 0.4], [15.6, 15.6], [0.4, 15.6]]
      .map(([x, y]) => viewProj(x, y));
    const pts = quad.map((q) => `${q.x.toFixed(1)},${q.y.toFixed(1)}`).join(" ");
    const c = viewProj(8.0, 8.0);
    return `<g class="fog-layer">
      <polygon points="${pts}"/>
      <text x="${c.x}" y="${c.y}">视野未探明 · 斥候待命</text>
    </g>`;
  }

  function baseOnly() {
    return boardMarkup();
  }

  /* 残破工事：0★ 神兵坛的裂纹残迹（纯视觉标识，玩法含义见 tooltip/规则说明） */
  const RUIN_STYLE = "stroke:#6e3a30;stroke-opacity:.95;stroke-width:1.2;fill:none;stroke-linejoin:round;stroke-linecap:round";
  const poly = (list) => list.map(([x, y]) => `${x.toFixed(1)},${y.toFixed(1)}`).join(" ");

  function nodeMarkup(p, pr, masked) {
    const h = HEIGHT[p.star] || 10;
    const hw = HALF_W[p.star] || 13;
    const hh = hw / 2;
    const bx = pr.x;
    const topCy = pr.y - h;
    const owner = p.owner ? app.teams[p.owner] : null;
    const topFill = masked ? "#19232f" : owner ? shade(owner.hex, -0.04) : "#2c3a4a";
    const leftFill = masked ? "#141c26" : owner ? shade(owner.hex, -0.36) : "#1c2733";
    const rightFill = masked ? "#101821" : owner ? shade(owner.hex, -0.54) : "#16202b";
    const stroke = masked ? "#2a3a4a" : p.gate ? "#d98b4b" : STAR_STROKE[p.star];
    const top = `${bx},${topCy - hh} ${bx + hw},${topCy} ${bx},${topCy + hh} ${bx - hw},${topCy}`;
    const left = `${bx - hw},${topCy} ${bx},${topCy + hh} ${bx},${pr.y + hh} ${bx - hw},${pr.y}`;
    const right = `${bx + hw},${topCy} ${bx},${topCy + hh} ${bx},${pr.y + hh} ${bx + hw},${pr.y}`;

    const inner = masked ? "?" : p.gate ? "关" : p.star === 0 ? "险" : p.star >= 3 ? "★".repeat(p.star) : (RES_LABEL[p.res] || "");
    const innerFill = masked ? "#5b7288"
      : owner ? "rgba(6,10,15,.72)" : (p.gate ? "#f0b27a" : p.star === 0 ? "#e08a8a" : p.star >= 3 ? "#c9a75a" : "#7d8fa2");

    const dim = app.pointFilter && app.pointFilter !== p.id;
    const sel = app.pointFilter === p.id;
    const ratio = p.maxDurability ? Math.max(0, Math.min(1, p.durability / p.maxDurability)) : 0;
    const durColor = ratio > 0.66 ? "#3f9e74" : ratio > 0.33 ? "#d9a441" : "#d94b4b";
    const showBar = !masked && (owner || ratio < 0.999);

    let flag = "";
    if (owner && !masked) {
      flag = `<line class="flag-pole" x1="${bx}" y1="${topCy}" x2="${bx}" y2="${topCy - 15}"/>
        <polygon class="flag" points="${bx},${topCy - 15} ${bx + 9},${topCy - 12} ${bx},${topCy - 9}"
          fill="${owner.hex}" stroke="${shade(owner.hex, -0.45)}"/>`;
    }

    let chip = "";
    let chipColor = "";
    let chipText = "";
    if (!masked) {
      const covert = covertChip(p);
      if (p.session) { chipText = `凿${p.session.done}/${p.session.capacity}`; chipColor = "#3fbec4"; }
      else if (p.breached) { chipText = "破"; chipColor = "#d94b4b"; }
      else if (covert) { chipText = covert[0]; chipColor = covert[1]; }
      else if (p.siege) { chipText = "械"; chipColor = "#d9a441"; }
      else if (moduleProgress(p)) { chipText = `析${moduleProgress(p)}`; chipColor = "#5b9bd9"; }
    }
    if (chipText) {
      const w = 8 + chipText.length * 5.8;
      const cy = topCy - 22;
      chip = `<g><rect class="chip-bg" x="${bx - w / 2}" y="${cy - 8}" width="${w}" height="14" rx="4"
          stroke="${chipColor}" stroke-opacity="0.6"/>
        <text class="chip-text" x="${bx}" y="${cy + 2}" fill="${chipColor}">${chipText}</text></g>`;
    }

    const name = (!masked && (p.star >= 3 || sel || app.pointFilter === p.id))
      ? `<text class="name" x="${bx}" y="${(pr.y + hh + 12).toFixed(1)}">${escapeHtml(p.name)}</text>`
      : (masked && sel
        ? `<text class="name masked-name" x="${bx}" y="${(pr.y + hh + 12).toFixed(1)}">未解析容器</text>` : "");

    const flash = app.pulse.has(p.id)
      ? `<ellipse class="flash-ring" cx="${bx}" cy="${topCy}" rx="${hw + 3}" ry="${hh + 2}"/>` : "";

    return `<g class="node${p.gate ? " gate" : ""}${dim ? " dim" : ""}${sel ? " selected" : ""}${masked ? " masked" : ""}" data-id="${p.id}">
      ${flash}
      <polygon class="side-l" points="${left}" fill="${leftFill}"/>
      <polygon class="side-r" points="${right}" fill="${rightFill}"/>
      <polygon class="top" points="${top}" fill="${topFill}" stroke="${stroke}"/>
      ${(!masked && p.star === 0) ? `<g class="ruin" style="${RUIN_STYLE}">
        <polyline points="${poly([[bx - hw * 0.58, topCy - hh * 0.05], [bx - hw * 0.24, topCy + hh * 0.22], [bx - hw * 0.38, topCy + hh * 0.52]])}"/>
        <polyline points="${poly([[bx + hw * 0.12, topCy - hh * 0.62], [bx + hw * 0.38, topCy - hh * 0.24], [bx + hw * 0.22, topCy + hh * 0.18], [bx + hw * 0.42, topCy + hh * 0.42]])}"/>
        <polyline points="${poly([[bx + hw * 0.38, topCy - hh * 0.24], [bx + hw * 0.66, topCy - hh * 0.14]])}"/>
        <polyline points="${poly([[bx - hw * 0.72, topCy + h * 0.32], [bx - hw * 0.34, topCy + h * 0.5], [bx - hw * 0.6, topCy + h * 0.74]])}"/>
      </g>` : ""}
      <text class="${p.star >= 3 ? "stars" : "glyph"}" x="${bx}" y="${topCy + 2.6}" style="fill:${innerFill}">${inner}</text>
      ${flag}
      ${showBar ? `<rect class="dur-bg" x="${bx - hw}" y="${pr.y + hh + 2}" width="${2 * hw}" height="2.6" rx="1.3"/>
        <rect class="dur-fill" x="${bx - hw}" y="${pr.y + hh + 2}" width="${2 * hw * ratio}" height="2.6" rx="1.3" fill="${durColor}"/>` : ""}
      ${name}
      ${chip}
    </g>`;
  }

  function moduleProgress(p) {
    const mods = p.modules || [];
    if (!mods.length) return "";
    const done = exposedOf(p);
    return done ? `${done}/${mods.length}` : "";
  }

  /* 2D 俯视：方形据点，保留旗帜、耐久条与状态角标 */
  function node2dMarkup(p, pr, masked) {
    const size = p.star >= 3 ? 30 : 24;
    const half = size / 2;
    const cx = pr.x;
    const cy = pr.y;
    const owner = p.owner ? app.teams[p.owner] : null;
    const fill = masked ? "#141d27" : owner ? shade(owner.hex, -0.1) : "#2c3a4a";
    const stroke = masked ? "#2a3a4a" : p.gate ? "#d98b4b" : STAR_STROKE[p.star];
    const inner = masked ? "?" : p.gate ? "关" : p.star === 0 ? "险" : p.star >= 3 ? "★".repeat(p.star) : (RES_LABEL[p.res] || "");
    const innerFill = masked ? "#5b7288"
      : owner ? "rgba(6,10,15,.72)" : (p.gate ? "#f0b27a" : p.star === 0 ? "#e08a8a" : p.star >= 3 ? "#c9a75a" : "#7d8fa2");

    const dim = app.pointFilter && app.pointFilter !== p.id;
    const sel = app.pointFilter === p.id;
    const ratio = p.maxDurability ? Math.max(0, Math.min(1, p.durability / p.maxDurability)) : 0;
    const durColor = ratio > 0.66 ? "#3f9e74" : ratio > 0.33 ? "#d9a441" : "#d94b4b";
    const showBar = !masked && (owner || ratio < 0.999);

    let flag = "";
    if (owner && !masked) {
      const fx = cx + half - 3;
      flag = `<line class="flag-pole" x1="${fx}" y1="${cy - half + 3}" x2="${fx}" y2="${cy - half - 12}"/>
        <polygon class="flag" points="${fx},${cy - half - 12} ${fx + 9},${cy - half - 9.5} ${fx},${cy - half - 7}"
          fill="${owner.hex}" stroke="${shade(owner.hex, -0.45)}"/>`;
    }

    let chip = "";
    let chipColor = "";
    let chipText = "";
    if (!masked) {
      const covert = covertChip(p);
      if (p.session) { chipText = `凿${p.session.done}/${p.session.capacity}`; chipColor = "#3fbec4"; }
      else if (p.breached) { chipText = "破"; chipColor = "#d94b4b"; }
      else if (covert) { chipText = covert[0]; chipColor = covert[1]; }
      else if (p.siege) { chipText = "械"; chipColor = "#d9a441"; }
      else if (moduleProgress(p)) { chipText = `析${moduleProgress(p)}`; chipColor = "#5b9bd9"; }
    }
    if (chipText) {
      const w = 8 + chipText.length * 5.8;
      const cyChip = cy - half - 20;
      chip = `<g><rect class="chip-bg" x="${cx - w / 2}" y="${cyChip - 8}" width="${w}" height="14" rx="4"
          stroke="${chipColor}" stroke-opacity="0.6"/>
        <text class="chip-text" x="${cx}" y="${cyChip + 2}" fill="${chipColor}">${chipText}</text></g>`;
    }

    const name = (!masked && (p.star >= 3 || sel))
      ? `<text class="name" x="${cx}" y="${cy + half + 13}">${escapeHtml(p.name)}</text>`
      : (masked && sel
        ? `<text class="name masked-name" x="${cx}" y="${cy + half + 13}">未解析容器</text>` : "");

    const flash = app.pulse.has(p.id)
      ? `<circle class="flash-ring" cx="${cx}" cy="${cy}" r="${half + 4}"/>` : "";

    return `<g class="node node-2d${p.gate ? " gate" : ""}${dim ? " dim" : ""}${sel ? " selected" : ""}${masked ? " masked" : ""}" data-id="${p.id}">
      ${flash}
      <rect class="top" x="${cx - half}" y="${cy - half}" width="${size}" height="${size}" rx="4"
        fill="${fill}" stroke="${stroke}"/>
      ${(!masked && p.star === 0) ? `<g class="ruin" style="${RUIN_STYLE}">
        <polyline points="${poly([[cx - half * 0.62, cy - half * 0.38], [cx - half * 0.24, cy - half * 0.06], [cx - half * 0.46, cy + half * 0.38]])}"/>
        <polyline points="${poly([[cx + half * 0.14, cy - half * 0.72], [cx + half * 0.42, cy - half * 0.26], [cx + half * 0.18, cy + half * 0.18], [cx + half * 0.46, cy + half * 0.52]])}"/>
        <polyline points="${poly([[cx + half * 0.42, cy - half * 0.26], [cx + half * 0.74, cy - half * 0.12]])}"/>
      </g>` : ""}
      <text class="${p.star >= 3 ? "stars" : "glyph"}" x="${cx}" y="${cy + 2.6}" style="fill:${innerFill}">${inner}</text>
      ${flag}
      ${showBar ? `<rect class="dur-bg" x="${cx - half}" y="${cy + half + 2}" width="${size}" height="2.6" rx="1.3"/>
        <rect class="dur-fill" x="${cx - half}" y="${cy + half + 2}" width="${size * ratio}" height="2.6" rx="1.3" fill="${durColor}"/>` : ""}
      ${name}
      ${chip}
    </g>`;
  }

  function bindNodes(svg) {
    svg.querySelectorAll(".node").forEach((g) => {
      g.addEventListener("click", (e) => {
        e.stopPropagation();
        const id = g.dataset.id;
        app.pointFilter = app.pointFilter === id ? null : id;
        renderPointFilter();
        renderMap();
        renderFeed(true);
        if (app.pointFilter) openAnalyzer(id); else closeAnalyzer();
      });
      g.addEventListener("mouseenter", (e) => showTip(e, g.dataset.id));
      g.addEventListener("mousemove", (e) => placeTip(e));
      g.addEventListener("mouseleave", hideTip);
    });
  }

  function showTip(e, id) {
    const p = app.points[id];
    if (!p) return;
    const masked = isMasked(p);
    if (masked) {
      const t = focusTeamObj();
      $("tooltip").innerHTML = `
        <h3>未解析容器<span class="tt-star">${p.star > 0 ? "★".repeat(p.star) : "0★ 残破"}</span></h3>
        <div class="tt-row"><span>分析等级</span><b>Lv${t?.analysisTier || 1}</b></div>
        <div class="tt-row"><span>需求</span><b>Lv${p.star} 方可拆解</b></div>
        <div class="tt-row"><span>提示</span><b>先拆低星容器升级</b></div>`;
      $("tooltip").hidden = false;
      placeTip(e);
      return;
    }
    const owner = p.owner ? app.teams[p.owner] : null;
    const prot = p.protect || app.cfg?.container?.protect?.[String(p.star)];
    const mods = p.modules || [];
    const done = exposedOf(p);
    const cov = coverOf(p);
    const terrCfg = app.cfg?.map?.terrain?.[p.terrain] || {};
    const route = app.routes?.[p.id];
    const terrBits = [];
    if (terrCfg.move) terrBits.push(`行军×${terrCfg.move}`);
    if (terrCfg.def) terrBits.push(`守备×${terrCfg.def}`);
    if (terrCfg.raid && terrCfg.raid !== 1) terrBits.push(`袭扰×${terrCfg.raid}`);
    const rows = [
      ["地形", `${TERRAIN_LABEL[p.terrain] || p.terrain}${terrBits.length ? ` · ${terrBits.join(" · ")}` : ""}`],
      ["要道", route && route.path?.length > 1
        ? `距中军 ${route.path.length - 1} 段 · 代价 ${route.cost}` : "中军本阵"],
      ["耐久", `${Math.round(p.durability)} / ${p.maxDurability}`],
      ["防御", `${Math.round(pointDf(p))}${p.fortify ? ` · 加固 ${p.fortify}` : ""}`],
    ];
    if (p.gate) rows.splice(1, 0, ["关隘", `扼守要道 · 跨关攻坚 AI -${app.cfg?.map?.gate_penalty ?? 6}`]);
    if (prot) rows.push(["防护", `${prot.name}<span class="k"> · ${prot.features.join(" / ")}</span>`]);
    if (mods.length) rows.push(["情报", `覆盖 ${cov}% · 暴露 ${done}/${mods.length}${isMasteredByFocus(p) ? " · 已掌握" : ""}`]);
    if (mods.length && p.star >= 3) {
      rows.push(["城防", mods.map((m, i) => partLabel(p, i)).join(" / ")]);
    }
    const imp = implantOf(p);
    if (imp) {
      const cv = app.cfg?.covert || {};
      const hit = Math.round((Number(cv.hunt_base || 0.35)
        + Number(cv.hunt_per_trace || 0.15) * (imp.trace || 0)) * 100);
      const capHit = Math.round(Number(cv.hunt_max || 0.9) * 100);
      rows.push(["驻留", `你的静默节点 · 痕迹 ${imp.trace || 0} · 被猎风险 ${Math.min(capHit, hit)}%`]);
    }
    const infs = influenceOf(p);
    if (infs.length) {
      rows.push(["认知", p.owner === app.focusTeam
        ? `${infs.length} 方压制 · 产出 ${Math.round(Number(app.cfg?.covert?.output_mult || 0.4) * 100)}%`
        : `你已压制 · 持续至 T${Math.max(...infs.map(([, v]) => v.until))}`]);
    }
    const specKey = { 0: "danger_zone", 1: "resource_1star", 2: "resource_2star",
      3: "castle_3star", 4: "castle_4star", 5: "capital_5star" }[p.star];
    const spec = app.cfg?.point?.[specKey];
    const production = {};
    Object.entries(spec?.produce || {}).forEach(([key, value]) => {
      const resource = key === "any" ? (p.res || "food") : key;
      production[resource] = (production[resource] || 0)
        + Math.round(value * (terrCfg.output?.[resource] ?? 1));
    });
    rows.push(["产出", Object.entries(production)
      .map(([key, value]) => `${RES_LABEL[key] || key} ${value}`).join(" · ") || "—"]);
    if (spec) rows.push(["维护", `粮 ${spec.maintain_food} / 时辰`]);
    const stock = Object.entries(p.stock || {}).filter(([, v]) => v > 0);
    if (stock.length) {
      rows.push(["库存", stock.map(([k, v]) => `${RES_LABEL[k] || k} ${v}`).join(" · ")]);
    }
    if (p.garrison) rows.push(["驻守", `${p.garrison} 队`]);
    if (!p.owner && p.militia) {
      rows.push(["守军", `${p.militia} 股 · ${p.star <= 2 ? "清剿后可建点" : "走破防攻坚"}`]);
    }
    if (p.honeypots) rows.push([p.star === 0 ? "残破诱饵" : "诱饵", `${p.honeypots} 个`]);
    if (p.star === 0) {
      const hpMult = app.cfg?.combat?.honeypot_mult ?? 1.5;
      rows.push(["工事", p.honeypots
        ? `残破工事 · 诱饵在位 · 防御×${hpMult}`
        : "残破工事 · 诱饵耗尽 · 防务空虚"]);
      rows.push(["提示", "先「试探」识破诱饵；贸然袭扰/清剿会踩饵（作废 · -1 配额 · -6 分）"]);
    }
    if (p.session) rows.push(["攻坚", `${p.session.done}/${p.session.layers} 层 · K=${p.session.capacity}`]);
    if (p.breached) rows.push(["状态", "防线已破"]);
    $("tooltip").innerHTML = `
      <h3>${escapeHtml(p.name)}<span class="tt-star">${p.star > 0 ? "★".repeat(p.star) : "0★ 残破工事"}</span></h3>
      <div class="tt-row"><span>归属</span><b>${owner
        ? `<span class="tt-owner"><i style="background:${owner.hex}"></i>${escapeHtml(owner.name)}</span>`
        : "中立遗迹"}</b></div>
      ${rows.map(([k, v]) => `<div class="tt-row"><span>${k}</span><b>${v}</b></div>`).join("")}`;
    $("tooltip").hidden = false;
    placeTip(e);
  }

  function placeTip(e) {
    const wrap = $("map-wrap").getBoundingClientRect();
    const tip = $("tooltip");
    const w = tip.offsetWidth || 184, h = tip.offsetHeight || 120;
    let x = e.clientX - wrap.left + 16;
    let y = e.clientY - wrap.top + 12;
    if (x + w > wrap.width - 8) x = e.clientX - wrap.left - w - 16;
    if (y + h > wrap.height - 8) y = wrap.height - h - 10;
    tip.style.left = `${Math.max(8, x)}px`;
    tip.style.top = `${Math.max(8, y)}px`;
  }

  function hideTip() { $("tooltip").hidden = true; }

  function pointDf(p) {
    const c = app.cfg.combat;
    let df = p.defense + p.fortify * c.fortify_per_level + p.garrison * c.garrison_per_unit;
    if (p.wall) df += c.wall_bonus;
    if (p.breached) df *= c.breached_mult;
    if (p.honeypots > 0) df *= c.honeypot_mult;
    const prot = p.protect || app.cfg?.container?.protect?.[String(p.star)];
    if (prot?.df_mult) df *= prot.df_mult;
    return Math.max(df, 1);
  }

  /* ---------------- 据点分析面板（Three.js） ---------------- */
  function openAnalyzer(id) {
    app.analyzerPoint = id;
    const panel = $("analyzer");
    panel.hidden = false;
    panel.classList.remove("flip");
    // 面板固定在右侧；若目标据点被面板遮住，则翻到左侧，避免点不到
    const node = document.querySelector(`.node[data-id="${id}"]`);
    if (node) {
      const a = node.getBoundingClientRect();
      const b = panel.getBoundingClientRect();
      if (a.right > b.left && a.left < b.right && a.bottom > b.top && a.top < b.bottom) {
        panel._ylResetDrag?.();
        panel.classList.add("flip");
      }
    }
    renderAnalyzer(true);
  }

  function closeAnalyzer() {
    app.analyzerPoint = null;
    $("analyzer").hidden = true;
    $("analyzer")._ylResetDrag?.();
  }

  function renderAnalyzer(rebuild) {
    const p = app.points[app.analyzerPoint];
    if (!p) return;
    const t = focusTeamObj();
    const masked = isMasked(p);
    const mods = p.modules || [];
    const done = exposedOf(p);
    const cov = coverOf(p);
    const cap = p.coverCap || 90;
    const mastered = isMasteredByFocus(p);
    $("an-name").textContent = masked ? "未解析容器" : p.name;
    $("an-star").textContent = p.star > 0 ? "★".repeat(p.star) : "0★ 残破";
    $("an-progress").textContent = masked
      ? `分析等级不足：需 Lv${p.star}`
      : `覆盖 ${cov}% / ${cap}% · 暴露 ${done}/${mods.length}${mastered ? " · 已掌握" : ""}`;
    $("an-owner").textContent = p.owner
      ? `归属 ${app.teams[p.owner]?.name || p.owner}`
      : p.star === 0 ? "中立遗迹 · 残破工事" : "中立容器";
    const ruinNote = (!masked && p.star === 0)
      ? `<div class="an-lock">残破工事 · 诱饵代守：${p.honeypots
          ? `现存 <b>${p.honeypots}</b> 个残破诱饵，未识破的袭扰/清剿会踩饵（作废 · -1 配额 · -6 分）`
          : "诱饵已耗尽，防务空虚"}。斥候「试探」识破后不再触发。</div>`
      : "";
    $("an-modules").innerHTML = masked
      ? `<div class="an-lock">当前分析等级 <b>Lv${t?.analysisTier || 1}</b>，只能拆不高于该等级的容器。掌握低星容器可提升分析等级。</div>`
      : ruinNote + mods.map((m, i) => {
        const on = i < done;
        const hex = t?.hex || "#5b7288";
        const part = partLabel(p, i);
        return `<button class="an-mod${on ? " on" : ""}" data-idx="${m.idx}">
          <span class="m-idx">${m.key}</span>
          <span class="m-name">${part ? `<span class="m-part">${part}</span>` : ""}${escapeHtml(m.name)}</span>
          <span class="m-state" style="--c:${on ? hex : "#5b7288"}">${on ? "已暴露" : "未暴露"}</span>
        </button>`;
      }).join("");
    $("an-modules").querySelectorAll(".an-mod").forEach((btn) => {
      btn.onclick = () => {
        const idx = Number(btn.dataset.idx);
        $("an-modules").querySelectorAll(".an-mod").forEach((b) => b.classList.remove("sel"));
        btn.classList.add("sel");
        if (window.Analyzer) Analyzer.select(idx);
      };
    });
    if (window.Analyzer) {
      const view = { ...p, modules: mods.map((m, i) => ({ ...m, by: i < done ? app.focusTeam : null })) };
      Analyzer.show(view, { masked, rebuild: !!rebuild, onPick: (idx) => {
        $("an-modules").querySelectorAll(".an-mod").forEach((b) => {
          b.classList.toggle("sel", Number(b.dataset.idx) === idx);
        });
      } });
    } else {
      $("an-canvas").style.display = "none";
    }
  }

  /* ---------------- 势力条 ---------------- */
  function intelOf(t) {
    let cov = 0;
    let mastered = 0;
    Object.values(app.points).forEach((p) => {
      cov += p.cover?.[t.id] || 0;
      if ((p.mastered || []).includes(t.id)) mastered += 1;
    });
    return { cov: Math.round(cov * 10) / 10, mastered };
  }

  function renderStrip() {
    const strip = $("team-strip");
    if (!app.payload) { strip.innerHTML = ""; return; }
    const counts = {};
    const maxStar = {};
    Object.values(app.points).forEach((p) => {
      if (!p.owner) return;
      counts[p.owner] = (counts[p.owner] || 0) + 1;
      maxStar[p.owner] = Math.max(maxStar[p.owner] || 0, p.star);
    });
    const cap = app.cfg?.container?.max_owned_per_team || 2;
    const teams = Object.values(app.teams)
      .map((t) => ({ t, intel: intelOf(t) }))
      .sort((a, b) => b.t.score - a.t.score || b.intel.cov - a.intel.cov
        || (b.t.analysisTier || 1) - (a.t.analysisTier || 1)
        || a.t.id.localeCompare(b.t.id));
    strip.innerHTML = teams.map(({ t, intel }, idx) => {
      const pts = counts[t.id] || 0;
      const food = t.resources.food || 0;
      const focus = t.id === app.focusTeam;
      return `<div class="team-card${pts ? "" : " dead"}${food <= 0 ? " starving" : ""}${focus ? " focus" : ""}"
          data-team="${t.id}" style="--c:${t.hex}" title="点击切换视角队伍">
        <div class="tc-head">
          <span class="tc-name"><span class="tc-rank">#${idx + 1}</span>${escapeHtml(t.name)}</span>
          <span class="tc-score">${Math.round(t.score)}</span>
        </div>
        <div class="tc-meta">
          <span class="pts">${pts}/${cap} 点</span>
          <span>阶 ${t.stage || 0} · ${maxStar[t.id] || 0}★</span>
          <span>析 Lv${t.analysisTier || 1}</span>
        </div>
        <div class="tc-meta">
          <span>覆盖 ${intel.cov}</span>
          <span>掌握 ${intel.mastered}</span>
        </div>
        <div class="tc-meta">
          <span>预置 ${t.implanted || 0}</span>
          <span>猎杀 ${t.hunted || 0}</span>
          <span>认知 ${t.influenced || 0}</span>
        </div>
        <div class="tc-meta">
          <span class="food">粮${food}</span>
          <span>石${t.resources.stone || 0}</span>
          <span>铁${t.resources.iron || 0}</span>
        </div>
      </div>`;
    }).join("");
    strip.querySelectorAll(".team-card").forEach((card) => {
      card.addEventListener("click", () => {
        if (app.focusTeam === card.dataset.team) return;
        app.focusTeam = card.dataset.team;
        hideTip();
        renderMap();
        renderStrip();
        if (app.analyzerPoint) renderAnalyzer(false);
      });
    });
  }

  /* ---------------- 终局战报 ---------------- */
  function reportRows() {
    const ranking = app.payload?.result?.ranking;
    if (Array.isArray(ranking) && ranking.length) return ranking;
    return Object.values(app.teams).map((t) => {
      const intel = intelOf(t);
      return { team_id: t.id, name: t.name, score: t.score, coverage: intel.cov,
        mastered: intel.mastered, faded: t.faded || 0, breach: t.breach || 0,
        raze: t.raze || 0, attributed: t.attributed || 0,
        implanted: t.implanted || 0, hunted: t.hunted || 0, influenced: t.influenced || 0 };
    }).sort((a, b) => b.score - a.score || b.coverage - a.coverage
      || a.team_id.localeCompare(b.team_id));
  }

  function openReport() {
    const rows = reportRows();
    if (!rows.length) return;
    const champion = app.payload?.result?.champion;
    const champ = rows.find((r) => r.team_id === champion) || rows[0];
    const digest = app.payload?.result?.digest;
    const why = { capital: "占都", last_team: "清场" }[app.payload?.result?.reason] || "计分";
    $("report-sub").textContent = `冠军 ${champ.name} · ${why} · ${app.meta?.ticks ?? "?"} 时辰`
      + (digest ? ` · digest ${digest.slice(0, 10)}` : "");
    $("report-body").innerHTML = `<table class="report-table">
      <thead><tr><th>#</th><th>队伍</th><th>得分</th><th>掌握</th><th>覆盖</th>
        <th>失察</th><th>破防</th><th>焚毁</th><th>归因</th>
        <th>预置</th><th>猎杀</th><th>认知</th></tr></thead>
      <tbody>${rows.map((r, i) => `<tr${r === champ ? ' class="champ"' : ""}>
        <td class="rk">${i + 1}</td>
        <td class="tm"><span class="dot" style="--c:${app.teams[r.team_id]?.hex || "#8a929c"}"></span>${escapeHtml(r.name)}</td>
        <td>${Math.round(r.score)}</td>
        <td>${r.mastered ?? 0}</td>
        <td>${r.coverage ?? 0}</td>
        <td>${r.faded ?? 0}</td>
        <td>${r.breach ?? 0}</td>
        <td>${r.raze ?? 0}</td>
        <td>${r.attributed ?? 0}</td>
        <td>${r.implanted ?? 0}</td>
        <td>${r.hunted ?? 0}</td>
        <td>${r.influenced ?? 0}</td>
      </tr>`).join("")}</tbody></table>
      <p class="report-note">掌握 = 首次完整拆解的容器数 · 覆盖 = 全图情报覆盖合计 ·
        失察 = 情报掉线次数 · 破防 = 打穿防线次数 · 焚毁 = 焚毁据点次数 · 归因 = 行动被锁定身份次数 ·
        预置 = 埋入敌国据点的静默驻留 · 猎杀 = 主动搜出的敌方驻留 · 认知 = 发起的认知压制次数</p>`;
    $("report-modal").hidden = false;
  }

  function closeReport() {
    $("report-modal").hidden = true;
    $("report-modal")._ylResetDrag?.();
  }

  /* ---------------- 规则 / 导出 ---------------- */
  function openGuide() {
    $("guide-modal").hidden = false;
    $("guide-modal")._ylResetDrag?.();
    try { localStorage.setItem("yl_guide_seen", "1"); } catch (err) { /* 隐私模式下忽略 */ }
  }

  function closeGuide() {
    $("guide-modal").hidden = true;
    $("guide-modal")._ylResetDrag?.();
  }

  function download(name, text, type) {
    const blob = new Blob([text], { type });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = name;
    a.click();
    URL.revokeObjectURL(url);
  }

  function exportJSON() {
    if (!app.payload) return;
    download(`battle-${app.run}.json`,
      JSON.stringify({ meta: app.meta, result: app.payload.result, events: app.events }, null, 2),
      "application/json");
  }

  function exportCSV() {
    if (!app.payload) return;
    const esc = (v) => `"${String(v ?? "").replace(/"/g, '""')}"`;
    const rows = [["tick", "type", "team", "summary"]];
    app.events.forEach((ev) => rows.push([
      ev.tick, ev.type, ev.team_id || "",
      describe(ev).replace(/<[^>]+>/g, ""),
    ]));
    download(`battle-${app.run}.csv`,
      "\ufeff" + rows.map((r) => r.map(esc).join(",")).join("\n"), "text/csv");
  }

  /* ---------------- 事件流 ---------------- */
  function renderFamFilter() {
    const box = $("fam-filter");
    box.innerHTML = FAMILIES.map(([key, label]) =>
      `<button class="fam-btn${(key === "all" && !app.fam.size) || app.fam.has(key) ? " on" : ""}" data-fam="${key}">${label}</button>`)
      .join("");
    box.querySelectorAll(".fam-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const key = btn.dataset.fam;
        if (key === "all") app.fam.clear();
        else if (app.fam.has(key)) app.fam.delete(key);
        else app.fam.add(key);
        renderFamFilter();
        renderFeed(true);
      });
    });
  }

  function visibleEvents() {
    let list = app.events;
    if (app.fam.size) list = list.filter((e) => app.fam.has(FAMILY[e.type] || "system"));
    if (app.pointFilter) list = list.filter((e) => (e.payload || {}).pointId === app.pointFilter);
    return list;
  }

  function renderFeed(force) {
    const feed = $("feed");
    const list = visibleEvents();
    $("ev-count").textContent = `${list.length} 条`;
    renderReplayClock();
    if (!list.length) {
      feed.innerHTML = `<div class="feed-empty">${app.pointFilter
        ? "该据点暂无事件记录" : "此筛选下暂无事件"}</div>`;
      return;
    }
    const groups = new Map();
    const tickTimes = new Map();
    app.events.forEach((e) => {
      const time = e.replayMs || 0;
      const range = tickTimes.get(e.tick);
      if (range) {
        range[0] = Math.min(range[0], time);
        range[1] = Math.max(range[1], time);
      } else {
        tickTimes.set(e.tick, [time, time]);
      }
    });
    list.forEach((e) => {
      if (!groups.has(e.tick)) groups.set(e.tick, []);
      groups.get(e.tick).push(e);
    });
    let html = "";
    groups.forEach((arr, tick) => {
      const ended = arr.some((e) => e.type === "MATCH_ENDED");
      const settled = arr.some((e) => e.type === "TICK_ENDED");
      const sub = ended ? "终局" : settled ? "结算" : "进行中";
      const [start, end] = tickTimes.get(tick) || [0, 0];
      html += `<div class="tick-group"><div class="tick-head"><b>T${tick}</b><span>${sub} · ${arr.length} 条</span><span class="tick-duration" title="本时辰事件的回放首尾间隔">用时 ${formatReplay(end - start)}</span></div>`;
      html += arr.map(eventRow).join("");
      html += `</div>`;
    });
    const nearBottom = feed.scrollHeight - feed.scrollTop - feed.clientHeight < 48;
    feed.innerHTML = html;
    if (force || app.follow || nearBottom) {
      feed.scrollTop = feed.scrollHeight;
      app.follow = true;
      $("jump-latest").hidden = true;
    } else {
      $("jump-latest").hidden = false;
    }
  }

  function eventRow(ev) {
    const fam = FAMILY[ev.type] || "system";
    const team = ev.team_id ? app.teams[ev.team_id] : null;
    const dot = team ? team.hex : "#55636f";
    const chain = ev.type === "EBPF_ANOMALY" ? (ev.payload?.cause_chain || []) : [];
    const open = chain.length > 0 && app.expanded.has(ev.seq);
    const cls = `ev fam-${fam}${chain.length ? " ev-alert" : ""}${open ? " open" : ""}`;
    const row = `<div class="${cls}"${chain.length ? ` data-chain-seq="${ev.seq}"` : ""}>
      <time class="ev-time" title="该事件进入前端回放的时刻">${formatReplay(ev.replayMs)}</time>
      <span class="dot" style="--c:${dot}"></span>
      <span class="txt">${describe(ev)}</span>
      <span class="tag">${TYPE_LABEL[ev.type] || "其他事件"}${chain.length ? `<span class="ev-toggle">${open ? "▾" : "▸"}</span>` : ""}</span>
    </div>`;
    if (!chain.length) return row;
    return row + `<div class="ev-chain" data-chain="${ev.seq}"${open ? "" : " hidden"}>
      <div class="ev-chain-title">因果链</div>
      <ol>${chain.map((item) => `<li>${chainItem(item)}</li>`).join("")}</ol>
    </div>`;
  }

  function describe(ev) {
    const p = ev.payload || {};
    const P = (id) => escapeHtml(app.points[id]?.name || id || "");
    const planned = p.planned && p.planned[0];
    switch (ev.type) {
      case "RECON_SCAN": return `侦察 <b>${P(p.pointId)}</b> ${p.fromLevel}→${p.toLevel} 级${p.protect ? ` · ${p.protect}` : ""}${p.fake ? " · <span class=\"bad\">诱饵假情报</span>" : ""}`;
      case "TRACE_FOLLOW": return `追踪 <b>${P(p.pointId)}</b> · 锁定 ${escapeHtml(app.teams[p.attacker]?.name || p.attacker || "?")} · 情报 +${p.files}`;
      case "COUNTER_RECON": return `反侦察 <b>${P(p.pointId)}</b> · ${escapeHtml(app.teams[p.target]?.name || p.target || "?")} 覆盖 ${p.from}→${p.to}`;
      case "PROBE": return p.clean
        ? `试探 <b>${P(p.pointId)}</b> · <span class="good">无诱饵</span>`
        : p.found
          ? `试探 <b>${P(p.pointId)}</b> · <span class="bad">发现 ${p.traps} 个诱饵</span>`
          : `试探 <b>${P(p.pointId)}</b> · 未探明（第 ${p.probes} 次）`;
      case "AMBUSH_SET": return `设伏 <b>${P(p.pointId)}</b> · 待敌自投`;
      case "AMBUSH_HIT": return `<span class="good">伏击得手</span> <b>${P(p.pointId)}</b> · ${escapeHtml(app.teams[p.attacker]?.name || p.attacker || "?")} 暴露 · <span class="bad">-${p.penalty}</span>`;
      case "DANGER_DECOY_TRIGGERED": return `<span class="bad">诱饵反噬</span> <b>${P(p.pointId)}</b> · ${escapeHtml(app.teams[p.defender]?.name || "中立残阵")} · 攻方 <span class="bad">-${p.penalty}</span> 分 / -${p.quotaLoss} 配额 · 余 ${p.decoyLeft} 个`;
      case "WALL_BUILT": return `筑墙 <b>${P(p.pointId)}</b> · DF ${Math.round(p.df)}`;
      case "SUPPLY_ROUTE_BUILT": return `补给线 <b>${P(p.pointId)}</b> ↔ <b>${P(p.to)}</b> · ${(p.path?.length || 2) - 1} 段${p.detour ? "（绕关）" : ""} · 每时辰 +${p.food} 粮`;
      case "SUPPLY_ROUTE_BLOCKED": return `<span class="bad">补给线受阻</span> <b>${P(p.pointId)}</b> ↔ <b>${P(p.to)}</b> · ${SUPPLY_REASON[p.reason] || p.reason || "不可达"}`;
      case "WATCHTOWER_BUILT": return `望楼 <b>${P(p.pointId)}</b> · 狩猎 +${Math.round((p.bonus || 0) * 100)}%`;
      case "REINFORCED": return `增援 <b>${P(p.pointId)}</b> · 守军 ${p.units} · DF ${p.df}`;
      case "LAST_STAND": return `<span class="bad">死守</span> <b>${P(p.pointId)}</b> · DF ${p.df}（本时辰）`;
      case "POINT_CAPTURED": return `<span class="good">接管据点</span> <b>${P(p.pointId)}</b> ${p.star}★ · 原属 ${escapeHtml(app.teams[p.from]?.name || "中立")}`;
      case "POINT_ABANDONED": return `弃点 <b>${P(p.pointId)}</b> · 回收物资`;
      case "TEAM_MSG": return `<span class="k">通讯</span> ${escapeHtml(p.text || "")}`;
      case "MAP_REVEALED": return `全盘扫雾 · <span class="k">${p.points}</span> 个据点显形 · 析Lv${p.analyzable} 仅可拆 1★`;
      case "MODULE_EXPOSED": return `拆解 <b>${P(p.pointId)}</b> · ${p.module} ${escapeHtml(p.name || "")} <span class="k">(覆盖 ${p.coverage}% · 暴露 ${p.exposed}/${p.total})</span>`;
      case "ANALYSIS_MASTERED": return `<span class="good">首次掌握</span> <b>${P(p.pointId)}</b> · 覆盖 ${p.coverage}%${p.tier ? ` · 析Lv${p.tier}` : ""}`;
      case "INTEL_DECAY": {
        const lost = (p.faded || []).length;
        return `情报衰减 <b>${P(p.pointId)}</b>${lost ? ` · <span class="bad">${lost} 队失察</span>` : ""}`;
      }
      case "ANALYSIS_UNLOCKED": return `分析等级 <span class="good">Lv${p.fromTier} → Lv${p.toTier}</span>`;
      case "IMPLANT_PLANTED": return `预置驻留 <b>${P(p.pointId)}</b> · 归属 ${p.owner || "中立"} · <span class="k">静默</span>`;
      case "EXFILTRATED": return `隐蔽外传 <b>${P(p.pointId)}</b> · 情报 +${p.files} · 痕迹 ${p.trace}`;
      case "THREAT_HUNT": return p.found
        ? `威胁狩猎 <b>${P(p.pointId)}</b> · <span class="bad">挖出 ${p.found} 个驻留</span>`
        : `威胁狩猎 <b>${P(p.pointId)}</b> · 未发现潜伏`;
      case "IMPLANT_FOUND": return `<span class="good">猎杀驻留</span> <b>${P(p.pointId)}</b> · ${escapeHtml(app.teams[p.attacker]?.name || p.attacker)} 暴露 · 命中率 ${Math.round((p.chance || 0) * 100)}%`;
      case "INFLUENCE_STARTED": return `认知作战 <b>${P(p.pointId)}</b> · 产出压至 ${Math.round((p.mult || 0) * 100)}% · 至 T${p.until}`;
      case "INFLUENCE_TICK": return `认知压制 <b>${P(p.pointId)}</b> · 产出 ×${p.mult} · ${(p.attackers || []).length} 方`;
      case "INFLUENCE_ENDED": return `认知影响消退 <b>${P(p.pointId)}</b>`;
      case "INFLUENCE_COUNTERED": return `<span class="good">反制舆情</span> <b>${P(p.pointId)}</b> · 清除 ${(p.attackers || []).length} 方影响`;
      case "POINT_UPGRADED": return `据点升星 <b>${P(p.pointId)}</b> → <span class="k">${p.star}★</span> · DF ${Math.round(p.df)}`;
      case "STAGE_UNLOCKED": return `<span class="good">阶段 ${p.stage} 解锁</span> · ${(p.roles || []).join(" / ") || "—"}${p.breach ? " · 攻坚开放" : ""}`;
      case "LOCKED": return `<span class="bad">锁定</span> · ${skillLabel(p.skill)} · 需阶段 ${p.needStage ?? p.tier ?? "-"}`;
      case "POINT_RAIDED": return `突袭 <b>${P(p.pointId)}</b>，耐久降至 <span class="k">${p.durabilityAfter}</span>`
        + (p.terrain ? ` · ${TERRAIN_LABEL[p.terrain] || p.terrain}袭扰×${p.raidMult ?? 1}` : "");
      case "ATTRIBUTION_HIT": return `<span class="bad">${ACTION_LABEL[p.action] || p.action}被归因</span> · <b>${P(p.pointId)}</b> · 行动方 <span class="bad">-${p.penalty}</span> / 防守方 <span class="good">+${p.bonus}</span>`;
      case "SIEGE_DEPLOYED": return `架设器械 <b>${P(p.pointId)}</b> <span class="k">+${p.bonus}</span> AI`;
      case "RIVER_CROSSING": return `<span class="bad">跨河强攻</span> <b>${P(p.pointId)}</b> · 未控制渡口/同岸据点 · AI <span class="bad">-${p.penalty}</span>`;
      case "BREACH_STARTED": return `开凿 <b>${P(p.pointId)}</b> · 门票 <span class="k">K=${p.capacityK}</span> · AI ${p.ai} vs DF ${p.df}${p.protect ? ` · ${p.protect}` : ""}`;
      case "LAYER_RESOLVED": return `${p.layer} 层判定 <span class="${p.passed ? "good" : "bad"}">${p.passed ? "通过" : "退回"}</span> · 用时 ${p.elapsedSec}s`;
      case "BREACH_SUCCEEDED": return `<span class="good">破防</span> <b>${P(p.pointId)}</b> · ${p.layers} 层全通`;
      case "VAULT_DISPOSED": return `处置 <b>${P(p.pointId)}</b> · ${MODE_LABEL[p.mode] || p.mode}${p.files ? ` · 情报 +${p.files}` : ""}`;
      case "INTEL_EXTRACTED": return `窃取情报 <b>${P(p.pointId)}</b> +${p.files} 份 · 情报 Lv${p.level}`;
      case "OUTPOST_BUILT": return `建立前哨 <b>${P(p.pointId)}</b> · 据点 ${p.owned}/${p.cap} · DF ${Math.round(p.df)}`;
      case "MILITIA_CLEARED": return `清剿守军 <b>${P(p.pointId)}</b> · 余 <span class="k">${p.remaining}</span> 股`;
      case "SESSION_EXPIRED": return `攻坚中断 <b>${P(p.pointId)}</b> · 已破 ${p.layersCleared} 层 · ${REASON_LABEL[p.reason] || p.reason}`;
      case "FORTIFIED": return `加固 <b>${P(p.pointId)}</b> 至 Lv${p.level} · DF ${p.df}`;
      case "HONEYPOT_SET": return `布设诱饵 <b>${P(p.pointId)}</b>（${p.count}）`;
      case "GARRISONED": return `驻守 <b>${P(p.pointId)}</b> · ${p.units} 队 · DF ${p.df}`;
      case "REPAIRED": return `修复 <b>${P(p.pointId)}</b> → ${p.durability}`;
      case "MAINTAINED": return `维持 <b>${P(p.pointId)}</b>，本时辰免腐化`;
      case "POINT_STATE_CHANGED": return `据点 <b>${P(p.pointId)}</b> ${p.to ? `归属 ${p.to}` : "失守"} · ${CAUSE_LABEL[p.cause] || p.cause || ""}`;
      case "RESOURCE_TICK": return `粮 ${p.pool?.food ?? 0} · 石 ${p.pool?.stone ?? 0} · 铁 ${p.pool?.iron ?? 0} · 维护 ${p.upkeep}`;
      case "SCORE_APPLIED": return `得分 <span class="good">+${p.delta}</span> · ${p.reason}`;
      case "INTENT_SUBMITTED": return `意图 ${skillLabel(planned?.skill)} · P${planned?.priority ?? "-"} · 需 ${planned?.quota_need ?? "-"} 配额`;
      case "QUOTA_GRANTED": return `配额 <span class="good">+${p.amount}</span>（${p.source}）`;
      case "QUOTA_DENIED": return `<span class="bad">配额不足</span> · 需 ${p.requested}`;
      case "CONFLICT": return `意图撞车 <b>${P(p.target)}</b>`;
      case "AUTH_DENIED": return `<span class="bad">越权拒绝</span> · ${skillLabel(p.skill)}`;
      case "PRECOND_FAILED": return `<span class="bad">前置失败</span> · ${skillLabel(p.skill)} · ${p.code}`;
      case "TICK_STARTED": return `时辰 ${p.tick} 开始 · 存活 ${p.alive_teams}`;
      case "TICK_ENDED": return `时辰 ${p.tick} 结算 · 存活 ${p.alive_teams}`;
      case "MATCH_STARTED": return `对局开始 · seed ${p.seed} · ${p.teams.length} 队`;
      case "MATCH_ENDED": {
        const champ = (p.ranking || []).find((r) => r.team_id === p.champion) || p.ranking?.[0];
        const why = p.reason === "capital" ? " · 占据中军大帐"
          : p.reason === "last_team" ? " · 最后一队" : "";
        return `对局结束 · 冠军 <b>${champ?.name || "-"}</b>${why}`;
      }
      case "EBPF_ANOMALY": {
        const label = ANOMALY_LABEL[p.anomaly_type] || "内核异常";
        const level = p.severity === "high" ? "高危" : p.severity === "medium" ? "中危" : "";
        const target = p.object_path || (p.ip ? `${p.ip}${p.port ? ":" + p.port : ""}` : "");
        return `<span class="bad">${label}</span>${level ? ` · ${level}` : ""}`
          + ` · <span class="k">${escapeHtml(p.syscall || "")}</span>`
          + `${target ? ` · ${escapeHtml(target)}` : ""}`
          + `${p.comm ? ` · ${escapeHtml(p.comm)}` : ""}`;
      }
      case "EBPF_SYSCALL_SUMMARY":
        return `内核调用 ${p.total_events || 0} 条 · 读 ${p.file_reads || 0}`
          + ` · 写 ${p.file_writes || 0} · 网络 ${p.network_calls || 0}`
          + ` · 起进程 ${p.shell_starts || 0}`;
      default: return escapeHtml(TYPE_LABEL[ev.type] || "其他事件");
    }
  }

  function renderPointFilter() {
    const btn = $("point-filter");
    if (!app.pointFilter) { btn.hidden = true; return; }
    const name = app.points[app.pointFilter]?.name || app.pointFilter;
    btn.hidden = false;
    btn.textContent = `据点：${name} ×`;
    btn.onclick = () => {
      app.pointFilter = null;
      renderPointFilter();
      renderMap();
      renderFeed(true);
      closeAnalyzer();
    };
  }

  /* ---------------- 状态与交互 ---------------- */
  function renderStatus() {
    const pill = $("live-pill");
    const text = $("live-text");
    pill.classList.remove("live", "ended");
    if (!app.payload) {
      text.textContent = "未开局";
    } else {
      if (isLive(app.status)) pill.classList.add("live");
      if (app.status === "ended") pill.classList.add("ended");
      text.textContent = RUN_STATUS_LABEL[app.status];
    }

    const ticks = app.meta?.ticks;
    $("tick-badge").textContent = `T${app.tick}${ticks ? ` / ${ticks}` : ""}`;

    let owned = 0;
    Object.values(app.points).forEach((p) => { if (p.owner) owned += 1; });
    const n = Object.keys(app.teams).length;
    const cap = app.cfg?.container?.max_owned_per_team || 2;
    $("alive-badge").textContent = n ? `据点 ${owned} / ${n * cap}` : "— / —";

    if (!app.payload) { $("meta-chips").innerHTML = ""; return; }
    const r = app.payload.result;
    $("meta-chips").innerHTML = [
      `seed <b>${app.meta.seed}</b>`,
      `<b>${app.meta.teams}</b> 队`,
      `${app.meta.ticks} 时辰`,
      r?.digest ? `digest <b>${r.digest.slice(0, 10)}</b>` : `<b>${isLive(app.status) ? "实时" : RUN_STATUS_LABEL[app.status]}</b>`,
    ].map((s) => `<span class="chip">${s}</span>`).join("");

    $("btn-report").hidden = !(app.payload && app.done);
  }

  function showEmpty(title, hint) {
    stopPoll();
    $("btn-report").hidden = true;
    $("net-banner").hidden = true;
    $("empty-state").hidden = false;
    $("empty-state").innerHTML = `<p>${escapeHtml(title)}</p><span>${escapeHtml(hint)}</span>`;
    $("sandbox").innerHTML = baseOnly();
    $("team-strip").innerHTML = "";
    $("tick-badge").textContent = "T0";
    $("alive-badge").textContent = "— / —";
    $("meta-chips").innerHTML = "";
    $("live-text").textContent = "未开局";
    $("live-pill").classList.remove("live", "ended");
    $("legend").innerHTML = "";
  }

  function syncViewBtn() {
    const btn = $("view-toggle");
    if (!btn) return;
    btn.textContent = app.view === "2d" ? "2D" : "3D";
    btn.classList.toggle("on", app.view === "2d");
    btn.title = `切换视图（当前 ${app.view === "2d" ? "2D 俯视" : "3D 沙盘"}）`;
  }

  function bind() {
    window.setInterval(renderReplayClock, 500);
    $("btn-report").addEventListener("click", openReport);
    $("report-close").addEventListener("click", closeReport);
    $("report-modal").addEventListener("click", (e) => {
      if (e.target === $("report-modal")) closeReport();
    });
    $("btn-export-json").addEventListener("click", exportJSON);
    $("btn-export-csv").addEventListener("click", exportCSV);
    $("btn-guide").addEventListener("click", openGuide);
    $("guide-close").addEventListener("click", closeGuide);
    $("guide-modal").addEventListener("click", (e) => {
      if (e.target === $("guide-modal")) closeGuide();
    });
    $("btn-pause").addEventListener("click", () => {
      app.paused = !app.paused;
      syncPlayback();
      if (!app.paused) drain();
    });
    $("speed-picker").addEventListener("change", (e) => {
      app.speed = Math.max(1, Number(e.target.value) || 1);
      syncPlayback();
    });
    $("run-picker").addEventListener("change", (e) => {
      const name = e.target.value;
      if (name && name !== app.run) {
        closeReport();
        loadRun(name);
      }
    });
    $("view-toggle").addEventListener("click", () => {
      app.view = app.view === "3d" ? "2d" : "3d";
      try { localStorage.setItem("yl_view", app.view); } catch (err) { /* 隐私模式下忽略 */ }
      syncViewBtn();
      hideTip();
      renderMap();
    });
    $("rot-left").addEventListener("click", () => { app.rot = (app.rot + 3) % 4; renderMap(); hideTip(); });
    $("rot-right").addEventListener("click", () => { app.rot = (app.rot + 1) % 4; renderMap(); hideTip(); });
    $("jump-latest").addEventListener("click", () => {
      app.follow = true;
      $("jump-latest").hidden = true;
      const feed = $("feed");
      feed.scrollTop = feed.scrollHeight;
    });
    $("feed").addEventListener("click", (e) => {
      const row = e.target.closest(".ev[data-chain-seq]");
      if (!row) return;
      const feed = $("feed");
      const seq = Number(row.dataset.chainSeq);
      const box = feed.querySelector(`.ev-chain[data-chain="${seq}"]`);
      if (!box) return;
      box.hidden = !box.hidden;
      row.classList.toggle("open", !box.hidden);
      if (box.hidden) app.expanded.delete(seq);
      else app.expanded.add(seq);
    });
    $("feed").addEventListener("scroll", () => {
      const feed = $("feed");
      const nearBottom = feed.scrollHeight - feed.scrollTop - feed.clientHeight < 48;
      app.follow = nearBottom;
      if (nearBottom) $("jump-latest").hidden = true;
    });
    $("map-wrap").addEventListener("click", (e) => {
      if (!e.target.closest(".node") && !e.target.closest("#analyzer") && app.pointFilter) {
        app.pointFilter = null;
        renderPointFilter();
        renderMap();
        renderFeed(true);
        closeAnalyzer();
      }
    });
    $("an-close").addEventListener("click", () => {
      app.pointFilter = null;
      renderPointFilter();
      renderMap();
      closeAnalyzer();
    });
    window.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && !$("guide-modal").hidden) {
        closeGuide();
        return;
      }
      if (e.key === "Escape" && !$("report-modal").hidden) {
        closeReport();
        return;
      }
      if (e.key === "Escape" && app.analyzerPoint) {
        app.pointFilter = null;
        renderPointFilter();
        renderMap();
        closeAnalyzer();
      }
    });
    window.addEventListener("resize", () => { hideTip(); if (window.Analyzer) Analyzer.resize(); });
    if (window.YLUI) {
      YLUI.bindMapZoom($("sandbox"), app);
      YLUI.makeDraggable("report-modal", ".report-card", ".report-head");
      YLUI.makeDraggable("guide-modal", ".guide-card", ".report-head");
      YLUI.makeDraggableElement($("analyzer"), ".an-head");
    }
  }

  function escapeHtml(s) {
    return String(s ?? "").replace(/[&<>"']/g, (c) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  }

  boot();
})();
