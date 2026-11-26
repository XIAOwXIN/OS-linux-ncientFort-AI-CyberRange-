const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");

class Element {
  constructor() { this.value = ""; this.textContent = ""; this.innerHTML = ""; this.disabled = false; this.listeners = {}; this.dataset = {}; this.classList = { add() {}, remove() {}, toggle() {} }; }
  set innerHTML(value) {
    this.html = value;
    this.buttons = [...value.matchAll(/data-review="([^"]+)"/g)].map((match) => {
      const button = new Element();
      button.dataset.review = match[1];
      return button;
    });
  }
  get innerHTML() { return this.html; }
  addEventListener(name, fn) { this.listeners[name] = fn; }
  querySelectorAll(selector) {
    if (selector === "[data-review]") return this.buttons || [];
    if (selector === "[data-pb]") return [];
    return [];
  }
}

const elements = new Map();
const el = (id) => { if (!elements.has(id)) elements.set(id, new Element()); return elements.get(id); };
const pending = [];
const calls = [];
const redirects = [];
let confirmResult = true;
const context = {
  document: { getElementById: el },
  window: { confirm: () => confirmResult },
  location: { set href(v) { redirects.push(v); } },
  setInterval() {},
  clearInterval() {},
  fetch: (path, options = {}) => {
    calls.push({ path, options });
    if (!path.startsWith("/api/admin/")) return Promise.resolve({ ok: true, json: async () => ({ runs: [], rows: [] }) });
    return new Promise((resolve) => pending.push((data, status = 200) => resolve({ ok: status < 400, status, json: async () => data })));
  },
};
vm.runInNewContext(fs.readFileSync("web/ui.js", "utf8"), context);
vm.runInNewContext(fs.readFileSync("web/admin.js", "utf8"), context);
const flush = async () => { for (let i = 0; i < 12; i++) await Promise.resolve(); };
const click = (id) => el(id).listeners.click();
const input = (id, value) => { el(id).value = value; el(id).listeners.input(); };
const item = (id = "pb-one", status = "PENDING") => ({ playbookId: id, teamId: "t001", revision: 1, status, contentHash: "hash", content: "<script>bad</script>", reviewReason: "" });

(async () => {
  await flush();
  input("playbook-match", "m-1");
  const first = click("btn-playbooks");
  await flush();
  assert.equal(calls.at(-1).options.headers, undefined, "页面不再携带管理口令，依赖登录会话");
  assert.equal(el("btn-playbooks").disabled, true);
  pending.shift()({ items: [item()], teamIds: ["t001", "t002"] });
  await first;
  assert.match(el("playbook-stats").innerHTML, /未提交/);
  assert.match(el("playbooks-body").innerHTML, /待审核/);
  assert.equal(el("btn-freeze-playbooks").disabled, true);

  el("playbooks-body").listeners.click({ target: { closest: () => ({ dataset: { pb: "pb-one" } }) } });
  await flush();
  input("playbook-match", "m-2");
  pending.shift()({ playbook: item() });
  await flush();
  assert.doesNotMatch(el("playbook-detail").innerHTML, /审核通过/);

  const old = click("btn-playbooks");
  input("playbook-match", "m-1-race");  // 修改对局 ID 会重置面板并作废在途请求
  const fresh = click("btn-playbooks");
  pending.pop()({ items: [item("fresh", "APPROVED")], teamIds: ["t001"] });
  await fresh;
  pending.shift()({ items: [item("stale")], teamIds: ["t001"] });
  await old;
  assert.match(el("playbooks-body").innerHTML, /fresh/);
  assert.doesNotMatch(el("playbooks-body").innerHTML, /stale/);
  const select = () => el("playbooks-body").listeners.click({ target: { closest: () => ({ dataset: { pb: "fresh" } }) } });
  select();
  select();
  pending.pop()({ playbook: item("fresh", "APPROVED") });
  await flush();
  pending.shift()({ playbook: item("obsolete") });
  await flush();
  assert.match(el("playbook-detail").innerHTML, /&lt;script&gt;/);
  assert.doesNotMatch(el("playbook-detail").innerHTML, /obsolete/);
  const reject = el("playbook-detail").buttons[1];
  const beforeReview = calls.length;
  await reject.listeners.click();
  assert.equal(calls.length, beforeReview);
  assert.match(el("playbook-msg").textContent, /填写驳回理由/);
  el("playbook-reason").value = "需要补充";
  const review = reject.listeners.click();
  await reject.listeners.click();
  assert.equal(calls.length, beforeReview + 1);
  assert.equal(JSON.parse(calls.at(-1).options.body).reason, "需要补充");
  pending.shift()({ hint: "版本已过期" }, 409);
  await review;
  assert.match(el("playbook-msg").textContent, /版本已过期/);
  assert.equal(reject.disabled, false);
  confirmResult = false;
  const count = calls.length;
  await click("btn-freeze-playbooks");
  assert.equal(calls.length, count);
  confirmResult = true;
  const freeze = click("btn-freeze-playbooks");
  const countBusy = calls.length;
  await click("btn-freeze-playbooks");
  assert.equal(calls.length, countBusy);
  pending.shift()({ phase: "RUNNING" });
  await flush();
  pending.shift()({ items: [item("fresh", "FROZEN")], teamIds: ["t001"] });
  await freeze;

  const error = click("btn-playbooks");
  pending.shift()({ hint: "权限已过期" }, 409);
  await error;
  assert.match(el("playbook-msg").textContent, /权限已过期/);
  assert.equal(el("btn-freeze-playbooks").disabled, true);
  const empty = click("btn-playbooks");
  pending.shift()({ items: [], teamIds: ["t001"] });
  await empty;
  assert.match(el("playbooks-body").innerHTML, /暂无作战书/);
  // 会话失效（401 unauthorized）应直接跳回登录页，不再停留在管理台
  const expired = click("btn-playbooks");
  const beforeRedirect = redirects.length;
  pending.shift()({ error: "unauthorized", hint: "需要 X-Admin-Token" }, 401);
  await expired.catch(() => {});
  assert.equal(redirects.length, beforeRedirect + 1);
  assert.equal(redirects.at(-1), "admin.html");
  console.log("管理员审核页交互测试通过");
})().catch((error) => { console.error(error); process.exitCode = 1; });
