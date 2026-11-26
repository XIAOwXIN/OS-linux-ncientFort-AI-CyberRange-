const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const { TextEncoder } = require("node:util");

class Element {
  constructor() {
    this.value = "";
    this.textContent = "";
    this.html = "";
    this.disabled = false;
    this.listeners = {};
    this.dataset = {};
    this.classList = { add() {}, remove() {}, toggle() {} };
  }
  set innerHTML(value) { this.html = value; }
  get innerHTML() { return this.html; }
  addEventListener(name, fn) { this.listeners[name] = fn; }
  querySelectorAll() { return []; }
}

const elements = new Map();
const html = fs.readFileSync("web/player.html", "utf8");
const removedIds = new Set(["action-skill", "action-point"]);
const el = (id) => {
  assert.ok(!removedIds.has(id), `不应引用已移除 DOM：${id}`);
  if (!elements.has(id)) elements.set(id, new Element());
  return elements.get(id);
};

const calls = [];
const pending = [];
const signatures = [];
const fakeCrypto = {
  getRandomValues(buf) {
    for (let i = 0; i < buf.length; i++) buf[i] = (i + 7) % 256;
    return buf;
  },
  subtle: {
    importKey: async () => ({}),
    sign: async (algorithm, key, payload) => {
      signatures.push(Buffer.from(payload).toString("utf8"));
      return new Uint8Array(32).fill(9).buffer;
    },
  },
};

const context = {
  document: { getElementById: el },
  window: { confirm: () => true },
  setInterval: () => 1,
  clearInterval() {},
  TextEncoder,
  crypto: fakeCrypto,
  fetch: (path, options = {}) => {
    calls.push({ path, options });
    return new Promise((resolve) => pending.push({ path, resolve }));
  },
};
vm.runInNewContext(fs.readFileSync("web/ui.js", "utf8"), context);
assert.equal(typeof context.window.YLUI.apiFetch, "function");
assert.equal(context.window.YLUI.apiUrl("/api/health"), "/api/health");
context.window.YL_API_BASE = "https://api.example.test/";
assert.equal(context.window.YLUI.apiUrl("/api/health"), "https://api.example.test/api/health");
context.window.YL_API_BASE = "";
vm.runInNewContext(fs.readFileSync("web/player.js", "utf8"), context);

const flush = async () => { for (let i = 0; i < 20; i++) await Promise.resolve(); };
const click = (id) => el(id).listeners.click();
const respond = async (path, data, status = 200) => {
  const idx = pending.findIndex((p) => p.path === path);
  assert.notEqual(idx, -1, `缺少待响应请求：${path}（在途 ${pending.map((p) => p.path)}）`);
  const [item] = pending.splice(idx, 1);
  item.resolve({ ok: status < 400, status, json: async () => data });
  await flush();
};
const lastCall = (path) => [...calls].reverse().find((c) => c.path === path);

const me = {
  agent_id: "agent-00001", player_name: "选手甲", model_name: "deepseek-chat",
  model_group: "deepseek", shard: "shard-1", verified: true,
  team_id: null, role: null, trace_id: "tr_abc", paused_until: 0,
};
const stateWith = (over = {}) => ({
  tick: 3, ended: false, matchId: "agent_1", myTeamId: "t001",
  playbook: { mode: "review", phase: "preparing" },
  teams: {
    t001: {
      name: "红队", alive: true, score: 12.5, quotaPool: 4,
      analysisTier: 2, stage: 1, hostPoint: "p01",
      resources: { food: 20, stone: 8, iron: 3 },
      agents: {
        scout: { quota: 3, used: 1, remaining: 2 },
        builder: { quota: 2, used: 0, remaining: 2 },
        striker: { quota: 2, used: 0, remaining: 2 },
      },
    },
  },
  catalogChallenges: [{ challengeId: "c-1s-web", star: 1, stages: ["S01"],
                        allowedTools: ["base.curl"], maxCalls: 2 }],
  reservations: [{ attemptId: "a_000001", state: "RESERVED", cost: 1, consumed: 0,
                   tick: 3, startedTick: null }],
  events: [{ seq: 1, tick: 2, type: "CHALLENGE_RESERVED", team_id: "t001", payload: { skill: "recon_area" } },
           { seq: 2, tick: 2, type: "OTHER_TEAM", team_id: "t002", payload: {} }],
  ...over,
});

(async () => {
  await flush();
  // 启动即加载技能表（与引擎共用一份角色/配额表）
  assert.equal(pending[0].path, "/api/public/skills");
  await respond("/api/public/skills", { ok: true, skills: [
    { skill: "recon_area", roles: ["scout"], cost: 1, implemented: true },
    { skill: "fortify", roles: ["builder"], cost: 1, implemented: true },
    { skill: "team_msg", roles: ["scout", "builder", "striker"], cost: 0, implemented: true },
    { skill: "future_<skill>", roles: ["future_<role>"], cost: 0.5, implemented: false },
  ]});
  assert.match(html, /<h2>队内短讯<\/h2>/);
  assert.match(html, /零配额.*每队每时辰一条/);
  assert.match(html, /id="btn-action">发送短讯/);
  assert.doesNotMatch(html, /id="action-(skill|point)"/);
  for (const id of ["action-role", "challenge-role"]) {
    const select = html.match(new RegExp(`<select id="${id}">([\\s\\S]*?)</select>`))[1];
    assert.match(select, /value="scout">斥候（scout）/);
    assert.match(select, /value="builder">司工（builder）/);
    assert.match(select, /value="striker">锐士（striker）/);
  }
  assert.match(el("challenge-skill").innerHTML, /value="recon_area">全盘侦察 · 斥候 · 配额 1/);
  assert.match(el("challenge-skill").innerHTML, /value="fortify">加固工事 · 司工 · 配额 1/);
  assert.match(el("challenge-skill").innerHTML, /future_&lt;skill&gt;.*future_&lt;role&gt; · 配额 0.5（未实现）/);
  el("challenge-skill").value = "recon_area";
  el("challenge-skill").listeners.change();
  assert.match(el("challenge-skill-description").textContent, /点亮地图/);
  el("challenge-skill").value = "fortify";
  el("challenge-skill").listeners.change();
  assert.match(el("challenge-skill-description").textContent, /工事/);
  el("challenge-skill").value = "future_<skill>";
  el("challenge-skill").listeners.change();
  assert.match(el("challenge-skill-description").textContent, /future_<skill>.*暂无.*说明/);

  el("player-token").value = "tok-1";
  el("player-secret").value = "sec-1";
  click("btn-connect");
  await flush();
  await respond("/agent/me", { agent: me, teamId: null });
  await respond("/api/public/skills", { ok: true, skills: [] });
  assert.match(el("challenge-skill").innerHTML, /技能表读取失败/);
  assert.match(el("challenge-skill-description").textContent, /暂无.*说明/);
  await respond("/agent/state?after=0", stateWith({ teams: {}, events: [], reservations: [] }));
  // 未认领时不请求作战书，直接给出可读提示
  assert.match(el("player-playbook").innerHTML, /先认领队伍/);
  assert.equal(pending.some((p) => p.path === "/agent/playbook"), false);
  assert.match(el("player-identity").innerHTML, /agent-00001/);
  assert.match(el("conn-text").textContent, /已连接/);
  assert.match(el("player-team").innerHTML, /尚未认领队伍/);
  assert.equal(lastCall("/agent/me").options.headers.Authorization, "Bearer tok-1");
  assert.equal(lastCall("/agent/me").options.credentials, "include");

  // 未认领时提供认领入口（四队四 Agent：role=all）
  click("btn-claim");
  await flush();
  const claimCall = lastCall("/agent/claim");
  assert.equal(claimCall.options.method, "POST");
  assert.equal(JSON.parse(claimCall.options.body).role, "all");
  assert.equal(claimCall.options.headers["X-Trace-Id"], "tr_abc");
  // 签名用小写十六进制，长度固定 64
  assert.equal(claimCall.options.headers["X-Agent-Signature"], "09".repeat(32));
  await respond("/agent/claim", { ok: true, teamId: "t001", role: "all" });
  assert.match(el("player-msg").textContent, /已认领 t001/);
  await respond("/agent/state?after=0", stateWith());
  await respond("/agent/playbook", { ok: true, enabled: true, playbook: null });
  assert.match(el("team-name").textContent, /红队/);
  assert.match(el("player-team").innerHTML, /额度 3 · 已用 1 · 余 2/);
  assert.match(el("tick-text").textContent, /时辰 3/);
  assert.match(el("reservations-body").innerHTML, /a_000001/);
  // 事件只显示本队
  assert.match(el("player-events").innerHTML, /CHALLENGE_RESERVED/);
  assert.doesNotMatch(el("player-events").innerHTML, /OTHER_TEAM/);
  assert.match(el("challenge-catalog").innerHTML, /c-1s-web/);

  // 同步技能：all 身份带 roleContext
  el("action-role").value = "scout";
  el("action-text").value = "  保持队形  ";
  click("btn-action");
  await flush();
  const actionBody = JSON.parse(lastCall("/agent/action").options.body);
  assert.equal(actionBody.skill, "team_msg");
  assert.deepEqual(actionBody.params, { roleContext: "scout", text: "保持队形" });
  const actionHeaders = lastCall("/agent/action").options.headers;
  assert.equal(actionHeaders.Authorization, "Bearer tok-1");
  assert.equal(actionHeaders["X-Trace-Id"], "tr_abc");
  assert.equal(signatures.at(-1), `POST\n/agent/action\n${actionHeaders["X-Agent-Timestamp"]}\n${actionHeaders["X-Agent-Nonce"]}`);
  await respond("/agent/action", { ok: true, code: "OK", data: { point: "p12" } });
  await respond("/agent/state?after=0", stateWith());
  assert.match(el("action-msg").textContent, /成功：OK/);

  // 门禁错误原样透出（不吞掉 code 与 hint）
  click("btn-action");
  await flush();
  await respond("/agent/action", { ok: false, code: "403_ROLE", hint: "roleContext 需为 ['builder']" }, 403);
  assert.match(el("action-msg").textContent, /403_ROLE：roleContext 需为/);
  assert.match(el("action-msg").textContent, /失败/);
  const failCall = lastCall("/agent/action");
  await respond("/agent/state?after=0", stateWith());

  // 异步挑战全链路：预留 → 绑定 → 启动 → 轮询 → 取消
  el("challenge-skill").value = "recon_area";
  el("challenge-role").value = "scout";
  el("challenge-point").value = "p12";
  click("btn-reserve");
  await flush();
  const reserveBody = JSON.parse(lastCall("/agent/challenge/reserve").options.body);
  const reserveHeaders = lastCall("/agent/challenge/reserve").options.headers;
  assert.equal(signatures.at(-1), `POST\n/agent/challenge/reserve\n${reserveHeaders["X-Agent-Timestamp"]}\n${reserveHeaders["X-Agent-Nonce"]}`);
  assert.equal(reserveBody.skill, "recon_area");
  assert.deepEqual(reserveBody.params, { roleContext: "scout", pointId: "p12" });
  assert.ok(reserveBody.idempotencyKey);
  await respond("/agent/challenge/reserve", {
    ok: true, code: "OK", challenge: { attemptId: "a_000009", state: "RESERVED", cost: 1 },
  });
  await respond("/agent/state?after=0", stateWith());
  assert.match(el("player-challenge").innerHTML, /a_000009/);
  assert.equal(el("btn-bind").disabled, false);
  assert.equal(el("btn-start").disabled, true, "未绑定前不能启动");

  el("challenge-catalog").value = "c-1s-web";
  click("btn-bind");
  await flush();
  assert.deepEqual(JSON.parse(lastCall("/agent/challenge/bind").options.body),
    { attemptId: "a_000009", challengeId: "c-1s-web", pointId: "p12" });
  await respond("/agent/challenge/bind", {
    ok: true, code: "OK",
    challenge: { instanceId: "ins-1", generation: 1, challengeId: "c-1s-web", pointId: "p12" },
  });
  assert.match(el("player-challenge").innerHTML, /代次（generation）/);
  assert.equal(el("btn-start").disabled, false);

  click("btn-start");
  await flush();
  assert.deepEqual(JSON.parse(lastCall("/agent/challenge/start").options.body),
    { attemptId: "a_000009" });
  await respond("/agent/challenge/start", { ok: true, code: "OK", challenge: { queueState: "RUNNING" } });
  await respond("/agent/state?after=0", stateWith());
  assert.equal(el("btn-poll").disabled, false);

  click("btn-poll");
  await flush();
  await respond("/agent/challenge/poll", {
    ok: true, code: "OK", challenge: { state: "PASS", attempts: 1, refunded: 0, error: "" },
  });
  await respond("/agent/state?after=0", stateWith());
  assert.match(el("challenge-msg").textContent, /任务状态：PASS/);

  click("btn-cancel");
  await flush();
  await respond("/agent/challenge/cancel", {
    ok: true, code: "OK", challenge: { state: "CANCELLED", refunded: 1 },
  });
  await respond("/agent/state?after=0", stateWith());
  assert.match(el("challenge-msg").textContent, /已取消，退回 1 配额/);

  // 作战书：review 模式展示冻结门禁说明
  el("player-match").value = "agent_1";
  click("btn-playbook");
  await flush();
  await respond("/agent/playbook", { ok: true, enabled: true, playbook: {
    playbookId: "pb-1", teamId: "t001", revision: 2, status: "APPROVED",
    contentHash: "hash-abcdef123456", reviewReason: "补充侦察节奏", content: "先侦察再攻坚",
  }});
  assert.match(el("player-playbook").innerHTML, /v2/);
  assert.match(el("player-playbook").innerHTML, /先侦察再攻坚/);
  assert.match(el("player-playbook").innerHTML, /作战书未冻结，行动被门禁拦截/);

  // 提交作战书
  el("player-playbook-content").value = "新的计划";
  click("btn-submit-playbook");
  await flush();
  const submitBody = JSON.parse(lastCall("/api/playbook/submit").options.body);
  assert.equal(submitBody.matchId, "agent_1");
  assert.equal(submitBody.content, "新的计划");
  await respond("/api/playbook/submit", { playbookId: "pb-2", revision: 3, status: "PENDING" });
  await respond("/agent/playbook", { ok: true, enabled: true, playbook: null });
  assert.match(el("player-msg").textContent, /已提交 v3/);

  // 弃赛释放槽位
  click("btn-forfeit");
  await flush();
  await respond("/agent/forfeit", { forfeited: true });
  await respond("/agent/state?after=0", stateWith({ teams: {}, events: [], reservations: [] }));
  assert.match(el("player-msg").textContent, /已弃赛/);
  assert.match(el("player-team").innerHTML, /尚未认领队伍/);
  assert.ok(failCall, "门禁失败路径已请求后端");

  console.log("选手操作页交互测试通过");
})().catch((error) => { console.error(error); process.exitCode = 1; });
