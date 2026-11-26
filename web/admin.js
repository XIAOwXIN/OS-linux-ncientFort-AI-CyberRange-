/* 管理台：开局编排、对局列表与运行态概览。无框架、无构建。
   鉴权依赖服务端登录会话 Cookie（/api/admin/login），页面不再持有管理口令。 */
(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const app = { runs: [], current: null, selected: null, timer: null };
  const STATUS_LABEL = {
    pending: "等待启动", running: "进行中", interrupted: "已中断", ended: "已结束", unknown: "状态未知",
  };
  const statusLabel = (status) => Object.hasOwn(STATUS_LABEL, status) ? STATUS_LABEL[status] : STATUS_LABEL.unknown;
  const isLive = (status) => status === "pending" || status === "running";
  const officialRuns = (runs) => (runs || []).filter((run) => run.runType === "official");

  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const num = (v) => (v === null || v === undefined || v === "" ? "—" : v);

  function sessionExpired() {
    clearInterval(app.timer);
    location.href = "admin.html";
  }

  function isLoginExpired(status, data) {
    return status === 401 && (data.code === "401_LOGIN_REQUIRED" || data.error === "unauthorized");
  }

  async function api(path, options) {
    const res = await window.YLUI.apiFetch(path, options);
    if (res.status === 401) {
      const data = await res.json().catch(() => ({}));
      if (isLoginExpired(res.status, data)) { sessionExpired(); throw new Error("登录已失效"); }
    }
    if (!res.ok) {
      let detail = "";
      try { detail = (await res.json()).error || ""; } catch (err) { /* 忽略非 JSON */ }
      throw new Error(detail || `HTTP ${res.status}`);
    }
    return res.json();
  }

  async function logout() {
    try { await window.YLUI.apiFetch("/api/admin/logout", { method: "POST" }); } catch (err) { /* 网络失败也跳回登录页 */ }
    clearInterval(app.timer);
    location.href = "admin.html";
  }

  async function refreshHealth() {
    const pill = $("health-pill");
    try {
      const health = await api("/api/health");
      $("health-text").textContent = `服务正常 · v${health.version}`;
      $("cfg-hash").textContent = `配置 ${String(health.configHash || "").slice(0, 10)}`;
      $("current-text").textContent = health.current ? `当前 ${health.current}` : "当前对局 —";
      app.current = health.current;
      pill.classList.toggle("live", !!health.current);
    } catch (err) {
      $("health-text").textContent = "服务不可用";
      pill.classList.remove("live");
      pill.classList.add("ended");
    }
  }

  async function refreshRuns() {
    try {
      const data = await api("/api/runs");
      app.runs = officialRuns(data.runs);
      app.current = data.current;
      renderRuns();
    } catch (err) {
      $("runs-body").innerHTML = `<tr><td colspan="7" class="admin-empty">读取失败：${esc(err.message)}</td></tr>`;
    }
  }

  function renderRuns() {
    if (!app.runs.length) {
      $("runs-body").innerHTML = '<tr><td colspan="7" class="admin-empty">暂无正式对局，先在左侧开局。</td></tr>';
      return;
    }
    $("runs-body").innerHTML = app.runs.map((r) => {
      const state = `<span class="${isLive(r.status) ? "state-live" : "state-done"}">${statusLabel(r.status)}</span>`;
      return `<tr>
        <td class="run-name">${esc(r.run)}</td>
        <td>${num(r.seed)}</td><td>${num(r.teams)}</td><td>${num(r.ticks)}</td>
        <td>${state}</td><td>${esc(r.digest || "—")}</td>
        <td>
          <button class="btn" data-summary="${esc(r.run)}">概览</button>
          <a class="btn" href="index.html?run=${encodeURIComponent(r.run)}">沙盘</a>
        </td>
      </tr>`;
    }).join("");
    $("runs-body").querySelectorAll("[data-summary]").forEach((btn) => {
      btn.addEventListener("click", () => loadSummary(btn.dataset.summary));
    });
    if (app.selected) {
      const row = app.runs.find((r) => r.run === app.selected);
      if (row) $("summary-name").textContent = `${row.run} · ${statusLabel(row.status)}`;
    }
  }

  async function loadSeason() {
    try {
      renderSeason(await api("/api/season"));
    } catch (err) {
      $("season").innerHTML = `<p class="admin-empty">读取失败：${esc(err.message)}</p>`;
    }
  }

  function renderSeason(s) {
    const meta = s.season || {};
    const rows = s.rows || [];
    const head = `<div class="summary-metrics">
      <div class="metric"><span>赛季</span><b>${esc(meta.id || "—")}</b></div>
      <div class="metric"><span>计入对局</span><b>${meta.runs ?? 0}</b></div>
      <div class="metric"><span>每季场次</span><b>${meta.matches ?? 5}</b></div>
      <div class="metric"><span>每日预算</span><b>${meta.dailyBudget ?? "—"}</b></div>
      <div class="metric"><span>赛程日</span><b>${meta.ticksPerDay ?? "—"} 时辰</b></div>
    </div>`;
    const note = meta.excluded
      ? `<p class="admin-hint">另有 ${meta.excluded} 场旧规则对局未计入（配置哈希不同）。</p>`
      : "";
    if (!rows.length) {
      $("season").innerHTML = head + note
        + '<p class="admin-empty">还没有可计入的已结束对局，先开局并在沙盘跑完一局。</p>';
      return;
    }
    const body = rows.map((r) => `<tr>
      <td class="${r.rank === 1 ? "champ" : ""}">${r.rank}</td>
      <td class="${r.rank === 1 ? "champ" : ""}">${esc(r.name)}</td>
      <td>${esc(r.tier)}</td><td>${r.seasonScore}</td>
      <td>${r.matches}${r.fullAttendance ? " · 全勤" : ""}</td>
      <td>${r.combat}</td><td>${r.net}</td><td>${r.elo}</td>
      <td>${r.factor}</td><td>${r.deductions}</td>
    </tr>`).join("");
    $("season").innerHTML = head + note + `
      <table class="rank-table">
        <thead><tr><th>#</th><th>队伍</th><th>段位</th><th>赛季分</th><th>场次</th>
        <th>战斗</th><th>净分</th><th>Elo</th><th>系数</th><th>扣分</th></tr></thead>
        <tbody>${body}</tbody>
      </table>
      <p class="admin-hint">赛季分 = 最近 ${meta.matches ?? 5} 场（战斗分 × Elo 系数）的均值；排名分相同则依次比战斗分与净分，全同则同名次。</p>`;
  }

  async function loadSummary(run) {
    app.selected = run;
    $("summary-name").textContent = `${run} · 读取中`;
    try {
      const s = await api(`/api/summary?run=${encodeURIComponent(run)}`);
      renderSummary(s);
    } catch (err) {
      $("summary").innerHTML = `<p class="admin-empty">读取失败：${esc(err.message)}</p>`;
    }
  }

  function renderSummary(s) {
    const meta = s.meta || {};
    const result = s.result;
    const ranking = result?.ranking || [];
    $("summary-name").textContent = `${s.run} · ${statusLabel(s.status)}`;
    const metrics = [
      ["状态", statusLabel(s.status)],
      ["事件", s.events],
      ["队伍", meta.teams ?? "—"],
      ["时辰", result?.ticks ?? meta.ticks ?? "—"],
      ["种子", meta.seed ?? "—"],
      ["原因", result?.reason || "—"],
    ];
    const typeRows = Object.entries(s.byType || {}).slice(0, 14);
    const max = Math.max(1, ...typeRows.map(([, n]) => n));
    const rankRows = ranking.map((r, i) => `<tr>
      <td class="${i === 0 ? "champ" : ""}">${i + 1}</td>
      <td class="${i === 0 ? "champ" : ""}">${esc(r.name)}</td>
      <td>${r.score}</td><td>${r.points}</td><td>${r.coverage ?? 0}</td>
      <td>${r.mastered ?? 0}</td><td>${r.faded ?? 0}</td><td>${r.breach ?? 0}</td>
    </tr>`).join("");
    $("summary").innerHTML = `
      <div class="summary-metrics">
        ${metrics.map(([k, v]) => `<div class="metric"><span>${k}</span><b>${esc(v)}</b></div>`).join("")}
      </div>
      <div class="summary-cols">
        <div>
          <h3>事件构成</h3>
          <div class="type-bar">
            ${typeRows.length ? typeRows.map(([k, n]) => `<div class="type-row">
              <span>${esc(k)}</span><i style="width:${Math.max(4, (n / max) * 100)}%"></i><b>${n}</b>
            </div>`).join("") : '<p class="admin-empty">暂无事件</p>'}
          </div>
        </div>
        <div>
          <h3>终局排名</h3>
          ${rankRows ? `<table class="rank-table"><thead><tr><th>#</th><th>队伍</th><th>分</th><th>点</th><th>覆盖</th><th>掌握</th><th>失察</th><th>破防</th></tr></thead><tbody>${rankRows}</tbody></table>`
            : `<p class="admin-empty">${statusLabel(s.status)}，暂无终局排名。</p>`}
        </div>
      </div>
      ${s.lastEvent ? `<div class="last-event">最近事件 T${s.lastEvent.tick ?? "—"} · ${esc(s.lastEvent.type)} · ${esc(JSON.stringify(s.lastEvent.payload || {}))}</div>` : ""}`;
  }

  async function startMatch(event) {
    event.preventDefault();
    const form = new FormData($("start-form"));
    const body = {
      seed: form.get("seed") ? Number(form.get("seed")) : undefined,
      teams: Number(form.get("teams")),
      ticks: Number(form.get("ticks")),
      pace: Number(form.get("pace")),
    };
    const btn = $("btn-start");
    btn.disabled = true;
    $("start-msg").classList.remove("bad");
    $("start-msg").textContent = "正在创建对局…";
    try {
      const data = await api("/api/start", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      $("start-msg").textContent = `已开局 ${data.run}`;
      await Promise.all([refreshHealth(), refreshRuns(), loadSeason()]);
      loadSummary(data.run);
    } catch (err) {
      $("start-msg").classList.add("bad");
      $("start-msg").textContent = `开局失败：${err.message}`;
    } finally {
      btn.disabled = false;
    }
  }

  function bind() {
    $("start-form").addEventListener("submit", startMatch);
    $("btn-logout").addEventListener("click", logout);
    $("btn-refresh").addEventListener("click", () => {
      refreshHealth();
      refreshRuns();
      if (app.selected) loadSummary(app.selected);
    });
    $("btn-agent-start").addEventListener("click", agentStart);
    $("btn-agent-status").addEventListener("click", () => loadAgentStatus(true));
    $("btn-agent-tick").addEventListener("click", agentTick);
    $("btn-awd-refresh").addEventListener("click", () => loadAwdState(true));
    $("btn-awd-advance").addEventListener("click", advanceAwd);
    $("btn-playbooks").addEventListener("click", loadPlaybooks);
    $("btn-freeze-playbooks").addEventListener("click", freezePlaybooks);
    $("playbook-match").addEventListener("input", resetPlaybooks);
    $("playbooks-body").addEventListener("click", (event) => {
      const button = event.target.closest("[data-pb]");
      if (button && !pb.busy && !pb.loading) showPlaybook(button.dataset.pb);
    });
    resetPlaybooks();
    renderAgentStatus(null);
    agControls();
  }

  const pb = { epoch: 0, detailSeq: 0, items: [], teamIds: null, loaded: false, loading: false, busy: false, selected: null };
  const pbStatuses = { PENDING: "待审核", APPROVED: "已通过", REJECTED: "已驳回", FROZEN: "已冻结" };
  function playbookMatch() { return $("playbook-match").value.trim(); }
  function pbMessage(message, bad = false) {
    $("playbook-msg").classList.toggle("bad", bad);
    $("playbook-msg").textContent = message;
  }
  function pbContext() { return { epoch: pb.epoch, matchId: playbookMatch() }; }
  function pbCurrent(ctx) { return ctx.epoch === pb.epoch && ctx.matchId === playbookMatch(); }
  async function pbApi(ctx, path, body) {
    const options = {};
    if (body) {
      options.method = "POST";
      options.headers = { "Content-Type": "application/json" };
      options.body = JSON.stringify(body);
    }
    const response = await window.YLUI.apiFetch(path, options);
    let data;
    try { data = await response.json(); } catch (err) { throw new Error(`响应格式错误（HTTP ${response.status}）`); }
    if (!response.ok) {
      if (isLoginExpired(response.status, data)) { sessionExpired(); throw new Error("登录已失效"); }
      throw new Error(data.hint || data.error || data.code || `HTTP ${response.status}`);
    }
    return data;
  }
  function canFreeze() {
    return pb.loaded && Array.isArray(pb.teamIds) && pb.teamIds.length > 0 &&
      pb.items.length === pb.teamIds.length && pb.teamIds.every((id) => pb.items.some((p) => p.teamId === id && p.status === "APPROVED"));
  }
  function pbControls() {
    $("btn-playbooks").disabled = pb.loading || pb.busy;
    $("btn-freeze-playbooks").disabled = pb.loading || pb.busy || !canFreeze();
    $("playbook-detail").querySelectorAll("[data-review]").forEach((button) => { button.disabled = pb.busy || pb.loading; });
  }
  function resetPlaybooks() {
    pb.epoch += 1;
    pb.detailSeq += 1;
    Object.assign(pb, { items: [], teamIds: null, loaded: false, loading: false, busy: false, selected: null });
    renderPlaybookStats();
    $("playbooks-body").innerHTML = '<tr><td colspan="5" class="admin-empty">输入对局 ID 后读取。</td></tr>';
    $("playbook-detail").innerHTML = '<div class="detail-empty">选择作战书查看正文</div>';
    pbMessage("登录会话由服务端维持，无需在页面内填写口令。");
    pbControls();
  }
  async function loadPlaybooks() {
    if (pb.loading || pb.busy) return;
    const ctx = pbContext();
    if (!ctx.matchId) { pbMessage("请输入 matchId", true); return; }
    pb.epoch += 1;
    ctx.epoch = pb.epoch;
    pb.detailSeq += 1;
    Object.assign(pb, { loaded: false, loading: true, items: [], selected: null });
    $("playbook-stats").innerHTML = "";
    $("playbooks-body").innerHTML = '<tr><td colspan="5" class="admin-empty">加载中…</td></tr>';
    $("playbook-detail").innerHTML = '<div class="detail-empty">选择作战书查看正文</div>';
    renderPlaybookStats();
    pbMessage("正在读取最新版本…");
    pbControls();
    try {
      const data = await pbApi(ctx, `/api/admin/playbooks?matchId=${encodeURIComponent(ctx.matchId)}`);
      if (!pbCurrent(ctx)) return;
      pb.items = data.items || [];
      pb.teamIds = data.teamIds;
      pb.loaded = true;
      renderPlaybooks();
      pbMessage(`已读取 ${pb.items.length} 支队伍的当前版本${Array.isArray(pb.teamIds) ? "" : "；非当前对局，无法冻结"}`);
    } catch (err) {
      if (!pbCurrent(ctx)) return;
      $("playbooks-body").innerHTML = '<tr><td colspan="5" class="admin-empty">读取失败，请检查对局 ID 后重试。</td></tr>';
      pbMessage(`读取失败：${err.message}`, true);
    } finally {
      if (pbCurrent(ctx)) { pb.loading = false; pbControls(); }
    }
  }
  function renderPlaybookStats() {
    const loaded = pb.loaded;
    const counts = pb.items.reduce((acc, item) => {
      acc.total += 1;
      const status = String(item.status || "").toUpperCase();
      if (status === "PENDING") acc.pending += 1;
      if (status === "APPROVED") acc.approved += 1;
      if (status === "REJECTED") acc.rejected += 1;
      if (status === "FROZEN") acc.frozen += 1;
      return acc;
    }, { total: 0, pending: 0, approved: 0, rejected: 0, frozen: 0 });
    const missing = Array.isArray(pb.teamIds)
      ? pb.teamIds.filter((id) => !pb.items.some((p) => p.teamId === id)).length : null;
    $("playbook-stats").innerHTML = [
      ["队伍版本", counts.total], ["待审核", counts.pending], ["已通过", counts.approved],
      ["已驳回", counts.rejected], ["已冻结", counts.frozen], ["未提交", missing],
    ].map(([label, value]) => `<div class="playbook-stat"><span>${label}</span><b>${loaded ? (value ?? "—") : "—"}</b></div>`).join("");
  }
  function renderPlaybooks() {
    renderPlaybookStats();
    $("playbooks-body").innerHTML = pb.items.length ? pb.items.map((p) => `<tr>
      <td>${esc(p.teamId)}</td><td>v${esc(p.revision)}</td><td><span class="pb-state ${pbStatuses[p.status] ? p.status.toLowerCase() : ""}">${esc(pbStatuses[p.status] || "未知状态")}</span></td>
      <td title="${esc(p.contentHash)}">${esc(String(p.contentHash).slice(0, 12))}…</td>
      <td><button class="btn" data-pb="${esc(p.playbookId)}">查看</button></td></tr>`).join("") : '<tr><td colspan="5" class="admin-empty">暂无作战书</td></tr>';
  }
  async function showPlaybook(id) {
    if (!pb.loaded || pb.busy || !pb.items.some((p) => p.playbookId === id)) return;
    const ctx = pbContext();
    const seq = ++pb.detailSeq;
    pb.selected = null;
    $("playbook-detail").innerHTML = '<div class="detail-empty">正在加载正文…</div>';
    try {
      const data = await pbApi(ctx, `/api/admin/playbook?matchId=${encodeURIComponent(ctx.matchId)}&playbookId=${encodeURIComponent(id)}`);
      if (!pbCurrent(ctx) || seq !== pb.detailSeq) return;
      const p = data.playbook;
      pb.selected = p;
      $("playbook-detail").innerHTML = `<h3>${esc(p.teamId)} · 作战书 v${esc(p.revision)}</h3><div class="playbook-meta"><span>状态<b>${esc(pbStatuses[p.status] || "未知状态")}</b></span><span>摘要<b>${esc(p.contentHash)}</b></span></div><pre>${esc(p.content || "")}</pre><p>审核理由：${esc(p.reviewReason || "—")}</p>${p.status === "FROZEN" ? '<p class="admin-hint">版本已冻结，不可审核。</p>' : '<label class="playbook-reason">驳回理由<textarea id="playbook-reason" rows="3" placeholder="驳回时必填"></textarea></label><div class="playbook-actions"><button class="btn primary" data-review="APPROVED">审核通过</button><button class="btn" data-review="REJECTED">驳回</button></div>'}`;
      $("playbook-detail").querySelectorAll("[data-review]").forEach((b) => b.addEventListener("click", () => reviewPlaybook(p, b.dataset.review)));
    } catch (err) {
      if (!pbCurrent(ctx) || seq !== pb.detailSeq) return;
      $("playbook-detail").innerHTML = '<div class="detail-empty">正文读取失败，请重新选择。</div>';
      pbMessage(`读取详情失败：${err.message}`, true);
    }
  }
  async function reviewPlaybook(p, decision) {
    if (pb.busy || pb.loading || pb.selected !== p || p.status === "FROZEN") return;
    const reason = decision === "REJECTED" ? $("playbook-reason").value.trim() : "审核通过";
    if (!reason) { pbMessage("请填写驳回理由", true); return; }
    const ctx = pbContext();
    pb.busy = true;
    pbControls();
    pbMessage("正在提交审核…");
    try {
      await pbApi(ctx, "/api/admin/playbook/review", { matchId: ctx.matchId, playbookId: p.playbookId, decision, reason });
      if (!pbCurrent(ctx)) return;
      pb.busy = false;
      await loadPlaybooks();
      if (ctx.matchId === playbookMatch() && pb.loaded) await showPlaybook(p.playbookId);
    } catch (err) {
      if (pbCurrent(ctx)) pbMessage(`审核失败：${err.message}；请重新读取核对最新版本`, true);
    } finally {
      if (pbCurrent(ctx)) { pb.busy = false; pbControls(); }
    }
  }
  async function freezePlaybooks() {
    if (pb.busy || pb.loading || !canFreeze()) return;
    const ctx = pbContext();
    if (!window.confirm(`确认冻结对局 ${ctx.matchId} 的全部 ${pb.teamIds.length} 支队伍最新版本？冻结后不能修改。`)) return;
    pb.busy = true;
    pb.detailSeq += 1;
    pbControls();
    pbMessage("正在冻结全部队伍版本…");
    try {
      await pbApi(ctx, "/api/admin/playbook/freeze", { matchId: ctx.matchId, expected: Object.fromEntries(pb.items.map((p) => [p.teamId, p.playbookId])), idempotencyKey: `freeze-${ctx.matchId}` });
      if (!pbCurrent(ctx)) return;
      pb.busy = false;
      await loadPlaybooks();
      // 冻结成功后刷新开赛门禁，允许推进时辰
      loadAgentStatus(false);
    } catch (err) {
      if (pbCurrent(ctx)) pbMessage(`冻结失败：${err.message}；请重新读取核对最新版本`, true);
    } finally {
      if (pbCurrent(ctx)) { pb.busy = false; pbControls(); }
    }
  }

  // ---------------- Agent 对局：创建、就绪态与开赛门禁 ----------------
  const ag = { busy: false, status: null };

  function agMessage(message, bad = false) {
    $("agent-msg").classList.toggle("bad", bad);
    $("agent-msg").textContent = message;
  }

  async function loadAwdState(announce = false) {
    try {
      const data = await api("/api/awd/state");
      const ranking = data.ranking || [];
      $("awd-metrics").innerHTML = [
        ["轮次", `${data.round}/${data.maxRounds}`],
        ["状态", data.ended ? "已结束" : "进行中"],
        ["队伍", ranking.length],
        ["夺旗事件", data.captures ?? 0],
        ["提交次数", data.submissions ?? 0],
      ].map(([label, value]) => `<div class="playbook-stat"><span>${label}</span><b>${esc(value)}</b></div>`).join("");
      $("awd-ranking").innerHTML = ranking.length ? ranking.map((row, index) => `<tr><td>${index + 1}</td><td>${esc(row.team)}</td><td>${esc(row.score)}</td></tr>`).join("") : '<tr><td colspan="3" class="admin-empty">尚未启动 AWD。</td></tr>';
      $("btn-awd-advance").disabled = !!data.ended;
      if (announce) $("awd-msg").textContent = `已刷新 AWD 第 ${data.round} 轮`;
    } catch (err) {
      $("awd-msg").classList.add("bad");
      $("awd-msg").textContent = `读取 AWD 失败：${esc(err.message)}`;
    }
  }

  async function advanceAwd() {
    if (!window.confirm("确认推进 AWD 下一轮并轮换全部 flag？")) return;
    const button = $("btn-awd-advance");
    button.disabled = true;
    try {
      const result = await pbApi(pbContext(), "/api/awd/round/advance", {});
      $("awd-msg").classList.remove("bad");
      $("awd-msg").textContent = `已推进至第 ${result.round} 轮`;
      await loadAwdState(false);
    } catch (err) {
      $("awd-msg").classList.add("bad");
      $("awd-msg").textContent = `推进失败：${esc(err.message)}`;
      await loadAwdState(false);
    }
  }
  function agBadge(text, tone) { return `<span class="agent-badge ${tone}">${esc(text)}</span>`; }
  function agControls() {
    const d = ag.status;
    $("btn-agent-start").disabled = ag.busy;
    $("btn-agent-status").disabled = ag.busy;
    $("btn-agent-tick").disabled = ag.busy || !(d && d.ok && d.canRunTick);
  }
  function renderAgentStatus(data) {
    const ok = !!(data && data.ok);
    $("agent-metrics").innerHTML = [
      ["对局", ok ? data.run : "—"],
      ["已认领", ok ? `${data.claimed}/${data.teamCount}` : "—"],
      ["已自证", ok ? `${data.verified}/${data.teamCount}` : "—"],
      ["就绪队伍", ok ? `${data.ready}/${data.teamCount}` : "—"],
      ["当前时辰", ok ? (data.ended ? "已结束" : data.tick) : "—"],
      ["作战书阶段", ok ? `${data.playbookMode}/${data.playbookPhase}` : "—"],
    ].map(([label, value]) => `<div class="playbook-stat"><span>${label}</span><b>${esc(value)}</b></div>`).join("");
    if (!ok) {
      $("agent-teams").innerHTML = `<p class="admin-empty">${esc((data && data.hint) || "尚无 Agent 对局，先点击「创建 Agent 对局」。")}</p>`;
      $("agent-blockers").innerHTML = "";
      return;
    }
    $("agent-teams").innerHTML = data.teamStates.map((team) => {
      const tags = [
        team.alive ? agBadge("存活", "ok") : agBadge("已出局", "bad"),
        team.claimed ? agBadge(`已认领 ${Object.keys(team.slots || {}).length}/${data.agentsPerTeam}`, "ok")
          : agBadge("未认领", "warn"),
        team.verified ? agBadge("已自证", "ok") : agBadge("未自证", "warn"),
      ].join("");
      const agents = (team.agents || []).length ? team.agents.map((a) => `<li class="agent-item">
          <span class="agent-role">${esc(a.role)}</span>
          <span class="agent-name">${esc(a.playerName)}</span>
          <span class="agent-model">${esc(a.model)}</span>
          ${a.verified ? agBadge("已自证", "ok") : agBadge("待自证", "warn")}
          ${a.paused ? agBadge("已暂停", "bad") : ""}
        </li>`).join("") : '<li class="agent-item empty">暂无 Agent 认领</li>';
      const need = data.agentsPerTeam === 1 ? "all（兼管 scout / builder / striker）" : "scout / builder / striker";
      return `<article class="agent-team${team.alive ? "" : " dead"}">
        <header class="agent-team-head"><b>${esc(team.name)}</b><span>${esc(team.id)}</span></header>
        <div class="agent-badges">${tags}</div>
        <ul class="agent-list">${agents}</ul>
        <p class="agent-need">槽位：${need}</p>
      </article>`;
    }).join("");
    const blockers = data.blockers || [];
    $("agent-blockers").innerHTML = blockers.length
      ? `<div class="agent-blocked"><b>开赛门禁未通过</b><ul>${blockers.map((b) => `<li>${esc(b)}</li>`).join("")}</ul></div>`
      : '<div class="agent-ok">四队已就位且作战书已冻结，可推进时辰。</div>';
  }
  async function loadAgentStatus(announce = false) {
    try {
      const data = await pbApi(pbContext(), "/api/agent-match/status");
      ag.status = data;
      renderAgentStatus(data);
      if (announce) {
        agMessage(data.ok ? `就绪态已刷新：${data.ready}/${data.teamCount} 支队伍就绪` : (data.hint || "尚无 Agent 对局"));
      }
    } catch (err) {
      ag.status = null;
      renderAgentStatus(null);
      if (announce) agMessage(`读取就绪态失败：${err.message}`, true);
    } finally {
      agControls();
    }
  }
  async function agentStart() {
    if (ag.busy) return;
    const body = { playbookMode: $("agent-playbook-mode").value };
    const seed = $("agent-seed").value.trim();
    if (seed !== "") body.seed = Number(seed);
    ag.busy = true;
    agControls();
    agMessage("正在创建 Agent 对局…");
    try {
      const data = await pbApi(pbContext(), "/api/agent-match/start", body);
      // 新对局 ID 自动带入作战书面板，便于直接审核
      $("playbook-match").value = data.run;
      resetPlaybooks();
      ag.busy = false;
      await loadAgentStatus(false);
      agMessage(`已创建 Agent 对局 ${data.run}（作战书 ${data.playbookPhase}）`);
      await Promise.all([refreshHealth(), refreshRuns()]);
      loadPlaybooks();
    } catch (err) {
      ag.busy = false;
      agControls();
      agMessage(`创建失败：${err.message}`, true);
    }
  }
  async function agentTick() {
    if (ag.busy || !(ag.status && ag.status.ok && ag.status.canRunTick)) return;
    ag.busy = true;
    agControls();
    agMessage("正在推进时辰…");
    try {
      const data = await pbApi(pbContext(), "/api/agent-match/tick", {});
      ag.busy = false;
      await loadAgentStatus(false);
      await Promise.all([refreshHealth(), refreshRuns()]);
      const ended = !!(data.state && data.state.ended);
      if (ended) {
        agMessage("对局已结束，结果见下方运行态概览");
        if (ag.status && ag.status.run) loadSummary(ag.status.run);
      } else {
        agMessage(`已推进到时辰 ${data.state ? data.state.tick : "—"}；等待 Agent 提交行动`);
      }
    } catch (err) {
      ag.busy = false;
      await loadAgentStatus(false);
      agMessage(`推进失败：${err.message}`, true);
    }
  }

  async function boot() {
    bind();
    await Promise.all([refreshHealth(), refreshRuns(), loadSeason(), loadAgentStatus(false), loadAwdState(false)]);
    if (app.runs.length) loadSummary(app.current || app.runs[0].run);
    app.timer = setInterval(async () => {
      refreshHealth();
      const previous = app.runs.find((r) => r.run === app.selected)?.status;
      await refreshRuns();
      loadSeason();
      loadAgentStatus(false);
      loadAwdState(false);
      if (app.selected) {
        const row = app.runs.find((r) => r.run === app.selected);
        if (row && (isLive(row.status) || row.status !== previous)) await loadSummary(app.selected);
      }
    }, 4000);
  }

  boot();
})();
