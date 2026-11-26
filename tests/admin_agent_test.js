const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");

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
const el = (id) => {
  if (!elements.has(id)) elements.set(id, new Element());
  return elements.get(id);
};
const pending = [];
const calls = [];
const redirects = [];
const context = {
  document: { getElementById: el },
  window: { confirm: () => true },
  location: { set href(v) { redirects.push(v); } },
  setInterval() {},
  clearInterval() {},
  fetch: (path, options = {}) => {
    calls.push({ path, options });
    if (path.startsWith("/api/admin/") || path.startsWith("/api/agent-match/")) {
      return new Promise((resolve) => pending.push((data, status = 200) =>
        resolve({ ok: status < 400, status, json: async () => data })));
    }
    return Promise.resolve({ ok: true, json: async () => ({ runs: [], rows: [], season: {}, rows: [] }) });
  },
};
vm.runInNewContext(fs.readFileSync("web/ui.js", "utf8"), context);
vm.runInNewContext(fs.readFileSync("web/admin.js", "utf8"), context);
const flush = async () => { for (let i = 0; i < 12; i++) await Promise.resolve(); };
const click = (id) => el(id).listeners.click();
const input = (id, value) => { el(id).value = value; el(id).listeners.input(); };

const EMPTY = { ok: false, code: "404_NO_MATCH", hint: "尚无 Agent 对局，请先创建" };
const statusPayload = (over = {}) => ({
  ok: true, run: "agent_1", seed: 7, teams: 4, agentsPerTeam: 1,
  tick: 0, started: false, ended: false,
  playbookMode: "review", playbookPhase: "preparing",
  claimed: 0, verified: 0, ready: 0, teamCount: 4,
  frozen: false, canRunTick: false,
  blockers: ["4 支队伍尚无 Agent 认领", "作战书尚未冻结，冻结后才允许推进时辰"],
  teamStates: [1, 2, 3, 4].map((i) => ({
    id: `t00${i}`, name: `队伍${i}`, color: "红", alive: true,
    claimed: false, verified: false, slots: {}, agents: [],
  })),
  ...over,
});

(async () => {
  await flush();
  // 启动时自动读取就绪态：无对局时展示空态且禁用推进
  assert.equal(pending.length >= 1, true, "启动应读取就绪态");
  pending.shift()(EMPTY);
  await flush();
  assert.match(el("agent-teams").innerHTML, /尚无 Agent 对局/);
  assert.equal(el("btn-agent-tick").disabled, true);

  el("agent-seed").value = "7";
  el("agent-playbook-mode").value = "review";
  const started = click("btn-agent-start");
  await flush();
  const startCall = calls.at(-1);
  assert.equal(startCall.path, "/api/agent-match/start");
  assert.equal(startCall.options.headers["X-Admin-Token"], undefined, "页面不再携带管理口令，依赖登录会话");
  assert.deepEqual(JSON.parse(startCall.options.body), { playbookMode: "review", seed: 7 });
  pending.shift()({ run: "agent_1", playbookPhase: "preparing", state: {} });
  await flush();
  pending.shift()(statusPayload());
  await started;
  // 创建成功后自动读取作战书面板
  if (pending.length) pending.pop()({ items: [], teamIds: null });
  await flush();
  // 新对局 ID 自动带入作战书面板
  assert.equal(el("playbook-match").value, "agent_1");
  assert.match(el("agent-msg").textContent, /已创建 Agent 对局 agent_1/);
  assert.match(el("agent-metrics").innerHTML, /0\/4/);
  assert.match(el("agent-teams").innerHTML, /未认领/);
  assert.match(el("agent-teams").innerHTML, /all（兼管/);
  assert.match(el("agent-blockers").innerHTML, /开赛门禁未通过/);
  assert.equal(el("btn-agent-tick").disabled, true);

  const refreshed = click("btn-agent-status");
  await flush();
  pending.shift()(statusPayload({
    claimed: 4, verified: 4, ready: 4,
    teamStates: [1, 2, 3, 4].map((i) => ({
      id: `t00${i}`, name: `队伍${i}`, color: "红", alive: true,
      claimed: true, verified: true, slots: { all: `agent-0000${i}` },
      agents: [{ agentId: `agent-0000${i}`, role: "all", playerName: `选手${i}`,
                 model: "deepseek-chat", verified: true, paused: false }],
    })),
    blockers: ["作战书尚未冻结，冻结后才允许推进时辰"],
  }));
  await refreshed;
  assert.match(el("agent-metrics").innerHTML, /4\/4/);
  assert.match(el("agent-teams").innerHTML, /已认领/);
  assert.match(el("agent-teams").innerHTML, /选手1/);
  assert.equal(el("btn-agent-tick").disabled, true, "未冻结时不得推进");

  const beforeTick = calls.length;
  click("btn-agent-tick");
  await flush();
  assert.equal(calls.length, beforeTick, "门禁未通过时点击不应请求后端");

  const unlocked = click("btn-agent-status");
  await flush();
  pending.shift()(statusPayload({
    claimed: 4, verified: 4, ready: 4, frozen: true, canRunTick: true,
    playbookPhase: "running", blockers: [],
  }));
  await unlocked;
  assert.equal(el("btn-agent-tick").disabled, false);
  assert.match(el("agent-blockers").innerHTML, /可推进时辰/);

  const ticked = click("btn-agent-tick");
  await flush();
  assert.equal(calls.at(-1).path, "/api/agent-match/tick");
  pending.shift()({ ok: true, state: { tick: 1, ended: false } });
  await flush();
  pending.shift()(statusPayload({ tick: 1, started: true, claimed: 4, verified: 4, ready: 4,
    frozen: true, canRunTick: true, playbookPhase: "running", blockers: [] }));
  await ticked;
  assert.match(el("agent-msg").textContent, /已推进到时辰 1/);

  const failed = click("btn-agent-start");
  await flush();
  pending.shift()({ error: "server_error", hint: "服务暂不可用" }, 500);
  await failed;
  assert.match(el("agent-msg").textContent, /创建失败：服务暂不可用/);
  // 会话失效（401 unauthorized）应直接跳回登录页
  const beforeRedirect = redirects.length;
  const expired = click("btn-agent-start");
  await flush();
  pending.shift()({ error: "unauthorized", hint: "需要 X-Admin-Token" }, 401);
  await expired.catch(() => {});
  assert.equal(redirects.length, beforeRedirect + 1);
  assert.equal(redirects.at(-1), "admin.html");

  console.log("管理台 Agent 开局交互测试通过");
})().catch((error) => { console.error(error); process.exitCode = 1; });
