const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const { test } = require("node:test");

const source = fs.readFileSync("web/app.js", "utf8");

class Element {
  constructor() {
    this.textContent = "";
    this.innerHTML = "";
    this.hidden = false;
    this.value = "";
    this.listeners = {};
    this.classList = { values: new Set(), add: (...v) => v.forEach((x) => this.classList.values.add(x)), remove: (...v) => v.forEach((x) => this.classList.values.delete(x)), toggle() {} };
  }
  addEventListener(name, fn) { this.listeners[name] = fn; }
  querySelectorAll() { return []; }
  setAttribute() {}
  getBoundingClientRect() { return { left: 0, right: 0, top: 0, bottom: 0 }; }
}

const flush = async () => { for (let i = 0; i < 30; i++) await Promise.resolve(); };
const labels = { pending: "等待启动", running: "进行中", interrupted: "已中断", ended: "已结束", unknown: "状态未知" };

const makeContext = (status, includeStatus = true, empty = false, runType = "official") => {
  const elements = new Map();
  const intervals = [];
  const clearCalls = [];
  const calls = [];
  let live = { events: [], done: status === "ended", ...(includeStatus ? { status } : {}) };
  const get = (id) => {
    if (!elements.has(id)) elements.set(id, new Element());
    return elements.get(id);
  };
  const row = { run: "run-1", runType, done: status === "ended", ...(includeStatus ? { status } : {}) };
  const payload = {
    run: "run-1",
    meta: { seed: 1, teams: 0, ticks: 1, done: status === "ended", ...(includeStatus ? { status } : {}) },
    result: null, points: [], teams: [], events: [], routes: {}, river: [],
    config: { resource: { initial_per_team: {} }, container: {} },
  };
  const fetch = async (path) => {
    calls.push(path);
    if (path === "/api/runs") return { ok: true, json: async () => ({ runs: empty ? [] : [row], current: "run-1" }) };
    if (path.startsWith("/api/run?")) return { ok: true, json: async () => payload };
    if (path.startsWith("/api/live?")) return { ok: true, json: async () => live };
    throw new Error(`unexpected request: ${path}`);
  };
  const context = {
    document: { getElementById: get, querySelector: () => null, createElement: () => new Element() },
    location: { search: "" },
    localStorage: { getItem: () => null, setItem() {} },
    URLSearchParams,
    URL,
    window: { YLUI: { apiFetch: fetch, viewTransform: () => "", bindMapZoom() {}, makeDraggable() {}, makeDraggableElement() {} }, addEventListener() {}, setInterval: (fn) => { intervals.push(fn); return intervals.length; }, clearInterval: (id) => { clearCalls.push(id); } },
    setInterval: (fn) => { intervals.push(fn); return intervals.length; },
    clearInterval: (id) => { clearCalls.push(id); },
    fetch,
    console,
    Date,
    Math,
    JSON,
    encodeURIComponent,
  };
  context.YLUI = context.window.YLUI;
  vm.runInNewContext(source, context);
  return { get, calls, payload, intervals, clearCalls,
    setLive: (data) => { live = data; row.status = data.status; },
    active: () => intervals.filter((fn, i) => !clearCalls.includes(i + 1)),
  };
};

for (const [status, label] of Object.entries(labels)) {
  test(`初始 ${status} 列表、顶部、实时提示和轮询一致`, async () => {
    const ctx = makeContext(status);
    await flush();
    assert.match(ctx.get("run-picker").innerHTML, new RegExp(label));
    assert.match(ctx.get("live-text").textContent, new RegExp(label));
    const active = status === "pending" || status === "running";
    assert.equal(ctx.get("live-pill").classList.values.has("live"), active);
    assert.equal(ctx.active().length, active ? 3 : 1);
    assert.equal(ctx.get("btn-report").hidden, status !== "ended");
    assert.equal(ctx.get("meta-chips").innerHTML.includes("实时"), active);
  });
}

for (const done of [false, true]) {
  test(`旧 API 无 status 且 done=${done} 保守显示 unknown`, async () => {
    const ctx = makeContext(done ? "ended" : "unknown", false);
    await flush();
    assert.match(ctx.get("run-picker").innerHTML, /状态未知/);
    assert.match(ctx.get("live-text").textContent, /状态未知/);
    assert.equal(ctx.active().length, 1);
    assert.equal(ctx.get("btn-report").hidden, true);
  });
}

for (const status of ["pending", "running", "interrupted", "unknown", "ended", undefined, "invalid"]) {
  test(`live 更新 ${status} 同步顶部并正确保留或停止轮询`, async () => {
    const ctx = makeContext("running");
    await flush();
    const poll = ctx.intervals[1];
    const drain = ctx.intervals[2];
    ctx.setLive({ status, done: status === "ended", events: [{ seq: 1, tick: 2, type: "TEST_EVENT", payload: {} }] });
    await poll();
    await flush();
    const active = status === "pending" || status === "running";
    assert.equal(ctx.clearCalls.includes(2), !active);
    assert.match(ctx.get("run-picker").innerHTML, new RegExp(labels[status] || labels.unknown));
    drain();
    await flush();
    assert.match(ctx.get("live-text").textContent, new RegExp(labels[status] || labels.unknown));
    assert.equal(ctx.get("live-pill").classList.values.has("live"), active);
    assert.equal(ctx.active().length, active ? 3 : 1);
    assert.match(ctx.get("ev-count").textContent, /1 条/);
    assert.equal(ctx.get("btn-report").hidden, status !== "ended");
    const before = ctx.calls.length;
    await poll();
    if (!active) assert.equal(ctx.calls.length, before);
  });
}

for (const status of ["interrupted", "unknown", "ended"]) {
  test(`空增量 ${status} 立即停止轮询且不依赖事件队列`, async () => {
    const ctx = makeContext("pending");
    await flush();
    ctx.setLive({ status, done: false, events: [] });
    await ctx.intervals[1]();
    await flush();
    assert.match(ctx.get("live-text").textContent, new RegExp(labels[status]));
    assert.equal(ctx.active().length, 1);
    assert.equal(ctx.get("btn-report").hidden, status !== "ended");
  });
}

test("正式列表为空时忽略失效 current 并显示空态", async () => {
  const ctx = makeContext("unknown", true, true);
  await flush();
  assert.equal(ctx.get("run-picker").hidden, true);
  assert.match(ctx.get("empty-state").innerHTML, /暂无正式对局/);
  assert.equal(ctx.get("live-text").textContent, "未开局");
  assert.equal(ctx.get("btn-report").hidden, true);
  assert.equal(ctx.active().length, 1);
  assert.deepEqual(ctx.calls, ["/api/runs"]);
});

test("前端保守隐藏未分类历史局", async () => {
  const ctx = makeContext("unknown", true, false, "unknown");
  await flush();
  assert.equal(ctx.get("run-picker").hidden, true);
  assert.match(ctx.get("empty-state").innerHTML, /暂无正式对局/);
});

for (const status of ["interrupted", "unknown", "ended"]) {
  test(`暂停时空增量 ${status} 仍同步状态并清理轮询`, async () => {
    const ctx = makeContext("running");
    await flush();
    ctx.get("btn-pause").listeners.click();
    ctx.setLive({ status, done: status === "ended", events: [] });
    await ctx.intervals[1]();
    await flush();
    assert.equal(ctx.active().length, 1);
    assert.match(ctx.get("live-text").textContent, new RegExp(labels[status]));
    assert.equal(ctx.get("btn-report").hidden, status !== "ended");
  });
}

const adminSource = fs.readFileSync("web/admin.js", "utf8");
const makeAdminContext = (status, done = false, empty = false, runType = "official") => {
  const elements = new Map();
  const calls = [];
  const intervals = [];
  const get = (id) => {
    if (!elements.has(id)) elements.set(id, new Element());
    return elements.get(id);
  };
  const row = { run: "run-1", runType, status, done };
  const fetch = async (path) => {
    calls.push(path);
    let data = {};
    if (path === "/api/runs") data = { runs: empty ? [] : [{ ...row }], current: "run-1" };
    else if (path.startsWith("/api/summary?")) data = { ...row, events: 0 };
    return { ok: true, status: 200, json: async () => data };
  };
  vm.runInNewContext(adminSource, {
    document: { getElementById: get },
    window: { YLUI: { apiFetch: fetch } },
    location: {},
    setInterval: (fn) => { intervals.push(fn); return intervals.length; },
    clearInterval() {},
    console,
  });
  return { get, calls, intervals, row };
};

for (const status of [...Object.keys(labels), undefined, "invalid"]) {
  test(`管理台 ${status} 列表和概览按五态显示并限定概览轮询`, async () => {
    const ctx = makeAdminContext(status, status !== "ended");
    await flush();
    const label = labels[status] || labels.unknown;
    assert.match(ctx.get("runs-body").innerHTML, new RegExp(label));
    assert.match(ctx.get("summary-name").textContent, new RegExp(label));
    assert.match(ctx.get("summary").innerHTML, new RegExp(`<span>状态</span><b>${label}</b>`));
    if (status !== "running") assert.doesNotMatch(ctx.get("summary").innerHTML, /对局进行中/);
    const before = ctx.calls.filter((path) => path.startsWith("/api/summary?")).length;
    await ctx.intervals[0]();
    await flush();
    const after = ctx.calls.filter((path) => path.startsWith("/api/summary?")).length;
    assert.equal(after - before, status === "pending" || status === "running" ? 1 : 0);
  });
}

test("管理台空列表提示暂无正式对局", async () => {
  const ctx = makeAdminContext("unknown", false, true);
  await flush();
  assert.match(ctx.get("runs-body").innerHTML, /暂无正式对局/);
});

test("管理台保守隐藏未分类历史局", async () => {
  const ctx = makeAdminContext("unknown", false, false, "unknown");
  await flush();
  assert.match(ctx.get("runs-body").innerHTML, /暂无正式对局/);
});

test("管理台运行局转中断后概览同步且后续不再轮询概览", async () => {
  const ctx = makeAdminContext("running");
  await flush();
  ctx.row.status = "interrupted";
  await ctx.intervals[0]();
  await flush();
  assert.match(ctx.get("summary-name").textContent, /已中断/);
  assert.match(ctx.get("summary").innerHTML, /<span>状态<\/span><b>已中断<\/b>/);
  const before = ctx.calls.filter((path) => path.startsWith("/api/summary?")).length;
  await ctx.intervals[0]();
  await flush();
  assert.equal(ctx.calls.filter((path) => path.startsWith("/api/summary?")).length, before);
});
