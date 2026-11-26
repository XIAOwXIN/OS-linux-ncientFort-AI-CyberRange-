/* 选手控制台：认领、作战书、角色额度、同步技能与异步挑战。无框架、无构建。 */
(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const app = {
    token: "", secret: "", me: null, state: null, skills: [],
    awd: null,
    matchId: "", attempt: null, busy: false, seq: 0, timer: null,
  };

  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const num = (v, digits = 1) => (v === null || v === undefined || v === "" ? "—"
    : (typeof v === "number" ? Number(v.toFixed(digits)) : v));

  // ---------------- 消息 ----------------
  function message(id, text, bad) {
    const node = $(id);
    if (!node) return;
    node.classList.toggle("bad", !!bad);
    node.textContent = text;
  }

  // ---------------- 签名（HMAC-SHA256，与 AGENT_TASK.md 一致） ----------------
  function randomHex(bytes) {
    const buf = new Uint8Array(bytes);
    const cryptoObj = globalThis.crypto;
    if (cryptoObj && cryptoObj.getRandomValues) cryptoObj.getRandomValues(buf);
    else for (let i = 0; i < bytes; i++) buf[i] = Math.floor(Math.random() * 256);
    return [...buf].map((b) => b.toString(16).padStart(2, "0")).join("");
  }

  async function hmacHex(secret, payload) {
    const enc = new TextEncoder();
    const key = await globalThis.crypto.subtle.importKey(
      "raw", enc.encode(secret), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
    const sig = await globalThis.crypto.subtle.sign("HMAC", key, enc.encode(payload));
    return [...new Uint8Array(sig)].map((b) => b.toString(16).padStart(2, "0")).join("");
  }

  // ---------------- HTTP ----------------
  async function request(method, path, body, headers) {
    const options = { method, headers: { ...(headers || {}) } };
    if (body !== undefined) {
      options.headers["Content-Type"] = "application/json";
      options.body = JSON.stringify(body);
    }
    if (app.token) options.headers.Authorization = `Bearer ${app.token}`;
    const res = await window.YLUI.apiFetch(path, options);
    let data;
    try { data = await res.json(); } catch (err) { data = {}; }
    return { status: res.status, ok: res.ok, data };
  }

  function failure(result) {
    const d = result.data || {};
    const code = d.code || d.error || `HTTP ${result.status}`;
    const hint = d.hint || d.detail || "";
    if (d.error && !d.code) {
      // 鉴权类错误只有 error 字段，补一句可操作提示
      const extra = result.status === 401 ? "api_token 无效或已失效" : "";
      return [code, extra].filter(Boolean).join("：");
    }
    return hint ? `${code}：${hint}` : code;
  }

  async function signedPost(path, body) {
    if (!app.token || !app.secret) throw new Error("请先填入 api_token 与 api_secret");
    if (!app.me) throw new Error("请先点击「连接」完成身份读取");
    const ts = String(Math.floor(Date.now() / 1000));
    const nonce = randomHex(16);
    const sig = await hmacHex(app.secret, `POST\n${path}\n${ts}\n${nonce}`);
    return request("POST", path, body || {}, {
      "X-Trace-Id": app.me.trace_id,
      "X-Agent-Timestamp": ts,
      "X-Agent-Nonce": nonce,
      "X-Agent-Signature": sig,
    });
  }

  // ---------------- 技能表 ----------------
  const ROLE_LABEL = { scout: "斥候", builder: "司工", striker: "锐士" };
  const SKILL_LABEL = {
    recon_area: "全盘侦察", recon_scan: "定点侦察", trace_follow: "追踪溯源",
    counter_recon: "反侦察", probe: "试探", analyze_module: "分析模块",
    raid_point: "袭扰据点", ambush: "伏击", breach: "突破防御",
    solve: "解题夺旗", vault: "接管金库", siege_engine: "攻城器械",
    implant_resident: "预置驻留", exfiltrate: "数据外带", threat_hunt: "威胁狩猎",
    influence_ops: "认知影响", counter_influence: "反制影响", fortify: "加固工事",
    fortify_wall: "加固城墙", deploy_honeypot: "部署蜜罐", build_outpost: "建立前哨",
    upgrade_point: "升级据点", build_supply_route: "补给线", abandon: "放弃据点",
    garrison: "驻守", repair: "修复", maintain_vault: "维护金库",
    migrate_vault: "迁移金库", watchtower: "瞭望塔", reinforce: "增援",
    last_stand: "背水一战", team_msg: "队内短讯",
  };
  const SKILL_DESC = {
    recon_area: "一次性点亮地图，随后可逐模块分析容器。",
    fortify: "修筑工事，提升据点防御能力。",
    team_msg: "向本队发送一条短讯，不消耗配额，每队每时辰限一条。",
  };
  const skillLabel = (s) => SKILL_LABEL[s.skill] || s.skill;
  const roleLabel = (s) => s.roles.map((r) => ROLE_LABEL[r] || r).join("/");

  function fillSkillSelects() {
    const option = (s) =>
      `<option value="${esc(s.skill)}">${esc(skillLabel(s))} · ${esc(roleLabel(s))} · 配额 ${num(s.cost)}${s.implemented ? "" : "（未实现）"}</option>`;
    const options = app.skills.map(option).join("");
    $("challenge-skill").innerHTML = options || '<option value="">（技能表读取失败）</option>';
    describeSkill();
  }

  function describeSkill() {
    const node = $("challenge-skill-description");
    if (!node) return;
    const skill = app.skills.find((s) => s.skill === $("challenge-skill").value);
    if (!skill) { node.textContent = "暂无技能说明。"; return; }
    if (!skill.implemented) { node.textContent = `${skillLabel(skill)}：该技能尚未实现，暂无说明。`; return; }
    const desc = SKILL_DESC[skill.skill] || "该技能说明待补充，请按规则书结合技能名称判断用途。";
    node.textContent = `${skillLabel(skill)}：${desc}`;
  }

  async function loadSkills() {
    try {
      const result = await request("GET", "/api/public/skills");
      app.skills = (result.data.skills || []);
    } catch (err) {
      app.skills = [];
    }
    fillSkillSelects();
  }

  // ---------------- 渲染 ----------------
  function renderIdentity() {
    const me = app.me;
    if (!me) {
      $("player-identity").innerHTML = '<p class="admin-empty">填入 api_token 后点击「连接」。</p>';
      $("me-team").textContent = "—";
      return;
    }
    const rows = [
      ["agentId", me.agent_id], ["选手名", me.player_name], ["模型", me.model_name],
      ["模型组", me.model_group], ["分片", me.shard],
      ["模型自证", me.verified ? "已完成" : "未完成"],
      ["所属队伍", me.team_id || "未认领"],
      ["当前槽位", me.role || "—"],
      ["暂停", (me.paused_until && me.paused_until > Date.now() / 1000) ? "已暂停" : "正常"],
    ];
    $("me-team").textContent = me.team_id || "未认领";
    $("player-identity").innerHTML = `<div class="player-kv">${rows.map(([k, v]) =>
      `<span>${esc(k)}<b>${esc(v)}</b></span>`).join("")}</div>`;
  }

  function myTeam() {
    if (!app.state || !app.me || !app.me.team_id) return null;
    return (app.state.teams || {})[app.me.team_id] || null;
  }

  function renderTeam() {
    const team = myTeam();
    if (!app.state) {
      $("player-team").innerHTML = '<p class="admin-empty">尚未读取对局状态。</p>';
      return;
    }
    if (!team) {
      $("player-team").innerHTML = `<p class="admin-empty">尚未认领队伍。当前按 all 认领后即可查看本队资源与角色额度。</p>
        <div class="player-actions"><button class="btn primary" id="btn-claim">认领队伍（role=all）</button></div>`;
      $("btn-claim").addEventListener("click", claim);
      $("team-name").textContent = "未认领";
      return;
    }
    $("team-name").textContent = `${team.name}（${app.me.team_id}）`;
    const agents = Object.entries(team.agents || {}).map(([role, a]) =>
      `<li><span class="agent-role">${esc(role)}</span>额度 ${num(a.quota)} · 已用 ${num(a.used)} · 余 ${num(a.remaining)}</li>`
    ).join("");
    const resources = Object.entries(team.resources || {})
      .map(([k, v]) => `<span>${esc(k)}<b>${num(v)}</b></span>`).join("");
    $("player-team").innerHTML = `
      <div class="player-kv">
        <span>存活<b>${team.alive ? "是" : "已出局"}</b></span>
        <span>得分<b>${num(team.score, 2)}</b></span>
        <span>公共配额池<b>${num(team.quotaPool, 2)}</b></span>
        <span>分析层级<b>${esc(team.analysisTier ?? "—")}</b></span>
        <span>阶段<b>${esc(team.stage ?? "—")}</b></span>
        <span>本营<b>${esc(team.hostPoint || "—")}</b></span>
      </div>
      <h3>资源</h3><div class="player-kv">${resources || "<span>—</span>"}</div>
      <h3>内部角色额度</h3><ul class="player-roles">${agents || "<li>—</li>"}</ul>
      ${team.alive ? "" : '<p class="admin-empty">队伍已出局，槽位已释放。</p>'}`;
  }

  function renderAwd(data) {
    app.awd = data;
    if (!data) return;
    $("player-awd-metrics").innerHTML = [
      ["轮次", `${data.round}/${data.maxRounds}`],
      ["状态", data.ended ? "已结束" : "进行中"],
      ["个人得分", data.score ?? 0],
      ["可攻击层", (data.allowedLayers || []).join(", ") || "—"],
      ["夺旗/提交", `${data.captures ?? 0}/${data.submissions ?? 0}`],
    ].map(([label, value]) => `<div class="playbook-stat"><span>${label}</span><b>${esc(value)}</b></div>`).join("");
  }

  async function loadAwdState(announce = false) {
    if (!app.token) return;
    const result = await request("GET", "/agent/awd/state");
    if (!result.ok) {
      message("awd-player-msg", `读取 AWD 失败：${failure(result)}`, true);
      return;
    }
    renderAwd(result.data);
    if (announce) message("awd-player-msg", `已刷新第 ${result.data.round} 轮状态`);
  }

  function renderPlaybook(playbook) {
    if (!playbook) {
      $("player-playbook").innerHTML = '<p class="admin-empty">本队尚未提交作战书。</p>';
      return;
    }
    const mode = app.state?.playbook || {};
    const frozenNote = mode.mode === "review"
      ? (mode.phase === "running" ? "作战书已冻结，可行动" : "作战书未冻结，行动被门禁拦截")
      : "免审核模式，无需冻结";
    $("player-playbook").innerHTML = `
      <div class="player-kv">
        <span>版本<b>v${esc(playbook.revision)}</b></span>
        <span>状态<b>${esc(playbook.status)}</b></span>
        <span>摘要<b>${esc(String(playbook.contentHash || "").slice(0, 16))}…</b></span>
        <span>审核意见<b>${esc(playbook.reviewReason || "—")}</b></span>
      </div>
      <p class="panel-subtitle">${esc(frozenNote)}</p>
      <pre>${esc(playbook.content || "（冻结前不返回正文）")}</pre>`;
  }

  function renderReservations() {
    const rows = (app.state?.reservations || []);
    $("reservation-count").textContent = `${rows.length} 条`;
    $("reservations-body").innerHTML = rows.length ? rows.map((r) => `<tr>
      <td>${esc(r.attemptId)}</td><td>${esc(r.state)}</td>
      <td>${num(r.cost)}</td><td>${num(r.consumed)}</td>
      <td>${esc(r.startedTick ?? r.tick ?? "—")}</td></tr>`).join("")
      : '<tr><td colspan="5" class="admin-empty">本队暂无预留记录。</td></tr>';
  }

  function renderEvents() {
    const teamId = app.me && app.me.team_id;
    const rows = (app.state?.events || []).filter((e) => !teamId || e.team_id === teamId);
    $("event-count").textContent = `${rows.length} 条`;
    $("player-events").innerHTML = rows.length ? rows.slice(-40).reverse().map((e) => `
      <div class="player-event"><b>T${esc(e.tick ?? "—")}</b><span>${esc(e.type)}</span>
        <code>${esc(JSON.stringify(e.payload || {}))}</code></div>`).join("")
      : '<p class="admin-empty">暂无本队事件。</p>';
  }

  function renderChallenge() {
    const a = app.attempt;
    const has = !!a;
    $("btn-bind").disabled = !has || app.busy;
    $("btn-start").disabled = !has || app.busy || !a.challenge;
    $("btn-poll").disabled = !has || app.busy || !a.started;
    $("btn-cancel").disabled = !has || app.busy || ["CANCELLED", "REFUNDED", "EXPIRED"].includes(a.state);
    if (!has) {
      $("player-challenge").innerHTML = '<p class="admin-empty">尚未预留挑战。</p>';
      return;
    }
    const c = a.challenge || {};
    const job = a.job || {};
    $("player-challenge").innerHTML = `
      <div class="player-kv">
        <span>attempt<b>${esc(a.attemptId)}</b></span>
        <span>预留状态<b>${esc(a.state)}</b></span>
        <span>成本<b>${num(a.cost)}</b></span>
        <span>绑定挑战<b>${esc(c.challengeId || "未绑定")}</b></span>
        <span>实例<b>${esc(c.instanceId || "—")}</b></span>
        <span>代次（generation）<b>${esc(c.generation ?? "—")}</b></span>
        <span>目标据点<b>${esc(c.pointId || "—")}</b></span>
        <span>任务状态<b>${esc(job.state || "未启动")}</b></span>
        <span>错误<b>${esc(job.error || "—")}</b></span>
      </div>`;
  }

  // ---------------- 数据拉取 ----------------
  async function loadState(announce) {
    if (!app.token) return;
    const result = await request("GET", "/agent/state?after=0");
    if (!result.ok) {
      message("player-msg", `读取对局状态失败：${failure(result)}`, true);
      $("conn-text").textContent = "状态不可用";
      $("conn-pill").classList.remove("live");
      return;
    }
    app.state = result.data;
    app.matchId = result.data.matchId || app.matchId;
    if (app.matchId && !$("player-match").value) $("player-match").value = app.matchId;
    $("conn-text").textContent = "已连接";
    $("conn-pill").classList.add("live");
    $("tick-text").textContent = result.data.ended ? "对局已结束" : `时辰 ${result.data.tick}`;
    renderTeam();
    loadAwdState(false).catch((err) => {
      message("awd-player-msg", `读取 AWD 失败：${err.message}`, true);
    });
    renderReservations();
    renderEvents();
    fillCatalog();
    if (announce) message("player-msg", "状态已刷新");
  }

  function fillCatalog() {
    const items = app.state?.catalogChallenges || [];
    if (!items.length) {
      $("challenge-catalog").innerHTML = '<option value="">（无目录，可不绑定）</option>';
      return;
    }
    $("challenge-catalog").innerHTML = ['<option value="">（不绑定）</option>'].concat(
      items.map((c) => `<option value="${esc(c.challengeId)}">${esc(c.challengeId)} · ${c.star}★ · 工具 ${esc((c.allowedTools || []).join(",") || "—")}</option>`
      )).join("");
  }

  // ---------------- 动作 ----------------
  async function connect() {
    app.token = $("player-token").value.trim();
    app.secret = $("player-secret").value.trim();
    if (!app.token) { message("player-msg", "请先填入 api_token", true); return; }
    message("player-msg", "正在读取身份…");
    try {
      const me = await request("GET", "/agent/me");
      if (!me.ok) { message("player-msg", `连接失败：${failure(me)}`, true); return; }
      app.me = me.data.agent;
      app.me.team_id = me.data.teamId || app.me.team_id || null;
      renderIdentity();
      await loadSkills();
      await loadState(false);
      await loadPlaybook();
      message("player-msg", `已连接：${app.me.player_name}（${app.me.agent_id}）`);
      if (app.timer) clearInterval(app.timer);
      app.timer = setInterval(() => { loadState(false); }, 5000);
    } catch (err) {
      message("player-msg", `连接失败：${err.message}`, true);
    }
  }

  async function claim() {
    app.busy = true;
    message("player-msg", "正在认领队伍…");
    try {
      const result = await signedPost("/agent/claim", { role: "all" });
      if (!result.ok || result.data.ok === false) {
        message("player-msg", `认领失败：${failure(result)}`, true);
      } else {
        app.me.team_id = result.data.teamId;
        app.me.role = result.data.role;
        message("player-msg", `已认领 ${result.data.teamId}（role=${result.data.role}）`);
      }
      await loadState(false);
      renderIdentity();
      await loadPlaybook();
    } catch (err) {
      message("player-msg", `认领失败：${err.message}`, true);
    } finally {
      app.busy = false;
      renderChallenge();
    }
  }

  async function loadPlaybook() {
    // 未认领时 /agent/playbook 返回 401，先给出可读提示而不是报错
    if (!app.me || !app.me.team_id) {
      $("player-playbook").innerHTML = '<p class="admin-empty">先认领队伍，才能查看与提交本队作战书。</p>';
      return;
    }
    const result = await request("GET", "/agent/playbook");
    if (!result.ok) {
      $("player-playbook").innerHTML = `<p class="admin-empty">读取失败：${esc(failure(result))}</p>`;
      return;
    }
    if (!result.data.enabled) {
      $("player-playbook").innerHTML = '<p class="admin-empty">当前对局为免审核模式（disabled），无需提交或冻结作战书。</p>';
      return;
    }
    renderPlaybook(result.data.playbook);
  }

  async function submitPlaybook() {
    const matchId = $("player-match").value.trim() || app.matchId;
    const content = $("player-playbook-content").value.trim();
    if (!matchId) { message("player-msg", "缺少对局 ID", true); return; }
    if (!content) { message("player-msg", "作战书正文不能为空", true); return; }
    app.busy = true;
    message("player-msg", "正在提交作战书…");
    try {
      const result = await request("POST", "/api/playbook/submit", {
        matchId, content, idempotencyKey: `pb-${matchId}-${Date.now()}`,
      });
      if (!result.ok) { message("player-msg", `提交失败：${failure(result)}`, true); }
      else {
        message("player-msg", `已提交 v${result.data.revision}，等待管理员审核`);
        $("player-playbook-content").value = "";
        await loadPlaybook();
      }
    } catch (err) {
      message("player-msg", `提交失败：${err.message}`, true);
    } finally {
      app.busy = false;
    }
  }

  function actionParams() {
    const role = $("action-role").value;
    const text = $("action-text").value.trim();
    return { roleContext: role, text };
  }

  async function submitAction() {
    app.busy = true;
    message("action-msg", "正在发送…");
    try {
      const result = await signedPost("/agent/action", { skill: "team_msg", params: actionParams() });
      const data = result.data || {};
      if (!result.ok || data.ok === false) {
        message("action-msg", `失败：${failure(result)}`, true);
      } else {
        message("action-msg", `成功：${data.code || "OK"} ${JSON.stringify(data.data || {})}`);
      }
      await loadState(false);
    } catch (err) {
      message("action-msg", `失败：${err.message}`, true);
    } finally {
      app.busy = false;
    }
  }

  async function reserve() {
    const skill = $("challenge-skill").value;
    if (!skill) { message("challenge-msg", "请选择技能", true); return; }
    const point = $("challenge-point").value.trim();
    const params = { roleContext: $("challenge-role").value };
    if (point) params.pointId = point;
    app.busy = true;
    renderChallenge();
    message("challenge-msg", "正在预留…");
    try {
      app.seq += 1;
      const key = `reserve-${app.me ? app.me.agent_id : "anon"}-${Date.now()}-${app.seq}`;
      const result = await signedPost("/agent/challenge/reserve",
        { skill, params, idempotencyKey: key });
      const data = result.data || {};
      if (!result.ok || data.ok === false) {
        message("challenge-msg", `预留失败：${failure(result)}`, true);
      } else {
        app.attempt = { ...data.challenge, started: false };
        message("challenge-msg", `已预留 ${app.attempt.attemptId}，成本 ${data.challenge.cost}`);
      }
      await loadState(false);
    } catch (err) {
      message("challenge-msg", `预留失败：${err.message}`, true);
    } finally {
      app.busy = false;
      renderChallenge();
    }
  }

  async function bindChallenge() {
    if (!app.attempt) return;
    const challengeId = $("challenge-catalog").value;
    const pointId = $("challenge-point").value.trim();
    app.busy = true;
    renderChallenge();
    message("challenge-msg", "正在绑定挑战实例…");
    try {
      const result = await signedPost("/agent/challenge/bind", {
        attemptId: app.attempt.attemptId, challengeId, pointId,
      });
      const data = result.data || {};
      if (!result.ok || data.ok === false) {
        message("challenge-msg", `绑定失败：${failure(result)}`, true);
      } else {
        app.attempt.challenge = data.challenge;
        message("challenge-msg",
          `已绑定 ${data.challenge.challengeId}，实例 ${data.challenge.instanceId}，代次 ${data.challenge.generation}`);
      }
    } catch (err) {
      message("challenge-msg", `绑定失败：${err.message}`, true);
    } finally {
      app.busy = false;
      renderChallenge();
    }
  }

  async function start() {
    if (!app.attempt) return;
    app.busy = true;
    renderChallenge();
    message("challenge-msg", "正在启动异步任务…");
    try {
      const result = await signedPost("/agent/challenge/start", { attemptId: app.attempt.attemptId });
      const data = result.data || {};
      if (!result.ok || data.ok === false) {
        message("challenge-msg", `启动失败：${failure(result)}`, true);
      } else {
        app.attempt.started = true;
        app.attempt.job = { state: data.challenge.queueState || "QUEUED" };
        message("challenge-msg", `任务已启动（${app.attempt.job.state}）`);
      }
      await loadState(false);
    } catch (err) {
      message("challenge-msg", `启动失败：${err.message}`, true);
    } finally {
      app.busy = false;
      renderChallenge();
    }
  }

  async function poll() {
    if (!app.attempt) return;
    app.busy = true;
    renderChallenge();
    message("challenge-msg", "正在轮询结果…");
    try {
      const result = await signedPost("/agent/challenge/poll", { attemptId: app.attempt.attemptId });
      const data = result.data || {};
      if (!result.ok || data.ok === false) {
        message("challenge-msg", `轮询失败：${failure(result)}`, true);
      } else {
        app.attempt.job = data.challenge;
        const state = data.challenge.state;
        message("challenge-msg", `任务状态：${state}${data.challenge.error ? " · " + data.challenge.error : ""}`,
          state === "FAILED" || state === "FAIL");
      }
      await loadState(false);
    } catch (err) {
      message("challenge-msg", `轮询失败：${err.message}`, true);
    } finally {
      app.busy = false;
      renderChallenge();
    }
  }

  async function cancel() {
    if (!app.attempt) return;
    app.busy = true;
    renderChallenge();
    message("challenge-msg", "正在取消并退回配额…");
    try {
      const result = await signedPost("/agent/challenge/cancel", { attemptId: app.attempt.attemptId });
      const data = result.data || {};
      if (!result.ok || data.ok === false) {
        message("challenge-msg", `取消失败：${failure(result)}`, true);
      } else {
        app.attempt.state = data.challenge.state;
        message("challenge-msg", `已取消，退回 ${num(data.challenge.refunded || 0)} 配额`);
      }
      await loadState(false);
    } catch (err) {
      message("challenge-msg", `取消失败：${err.message}`, true);
    } finally {
      app.busy = false;
      renderChallenge();
    }
  }

  async function forfeit() {
    if (!app.me) { message("player-msg", "请先连接", true); return; }
    if (!window.confirm("确认弃赛？将释放队伍槽位并结束本次参赛。")) return;
    app.busy = true;
    try {
      const result = await signedPost("/agent/forfeit", {});
      if (!result.ok) message("player-msg", `弃赛失败：${failure(result)}`, true);
      else {
        app.me.team_id = null;
        app.me.role = null;
        message("player-msg", "已弃赛，槽位已释放");
        renderIdentity();
        await loadState(false);
      }
    } catch (err) {
      message("player-msg", `弃赛失败：${err.message}`, true);
    } finally {
      app.busy = false;
    }
  }

  function bind() {
    $("btn-connect").addEventListener("click", connect);
    $("btn-refresh").addEventListener("click", async () => {
      if (!app.me) { await connect(); return; }
      await loadState(true);
      await loadPlaybook();
    });
    $("btn-forfeit").addEventListener("click", forfeit);
    $("btn-playbook").addEventListener("click", loadPlaybook);
    $("btn-submit-playbook").addEventListener("click", submitPlaybook);
    $("btn-action").addEventListener("click", submitAction);
    $("challenge-skill").addEventListener("change", describeSkill);
    $("btn-reserve").addEventListener("click", reserve);
    $("btn-bind").addEventListener("click", bindChallenge);
    $("btn-start").addEventListener("click", start);
    $("btn-poll").addEventListener("click", poll);
    $("btn-cancel").addEventListener("click", cancel);
    $("btn-awd-refresh").addEventListener("click", () => loadAwdState(true));
    renderIdentity();
    renderTeam();
    renderChallenge();
    loadSkills();
  }

  bind();
})();
