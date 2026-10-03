const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

class Element {
  constructor(properties = {}) {
    Object.assign(this, {
      dataset: {}, listeners: {}, hidden: false, disabled: false, readOnly: false,
      tagName: "INPUT", type: "text", value: "", validity: { valid: true },
    }, properties);
  }
  addEventListener(type, listener) { (this.listeners[type] ||= []).push(listener); }
  dispatch(type, target = this) {
    for (const listener of this.listeners[type] || []) listener({ target, preventDefault() {} });
  }
  setAttribute() {}
  removeAttribute() {}
}

async function harness() {
  const document = new Element({ activeElement: null });
  const timers = new Map();
  let nextTimer = 0;
  let now = 0;
  const window = new Element({
    setTimeout(callback, delay) { timers.set(++nextTimer, { callback, due: now + delay }); return nextTimer; },
    clearTimeout(id) { timers.delete(id); },
  });
  const context = vm.createContext({ document, window, Date: { now: () => now } });
  const module = new vm.SourceTextModule(fs.readFileSync(path.join(__dirname, "../../webapp/static/modules/autosave.js"), "utf8"), { context });
  await module.link(() => {});
  await module.evaluate();
  const flush = () => new Promise((resolve) => setImmediate(resolve));
  function form(specifications, save = async () => ({})) {
    const fields = specifications.map((spec) => new Element(spec));
    const feedback = new Element();
    const status = new Element({ closest: () => feedback });
    const saveButton = new Element({ tagName: "BUTTON", type: "submit" });
    const retry = new Element({ tagName: "BUTTON", type: "button" });
    const elements = fields;
    const form = new Element({
      elements, checkValidity: () => fields.every((field) => field.disabled || field.validity.valid),
      querySelector: (selector) => ({
        "[data-autosave-status]": status, "[data-autosave-retry]": retry,
        "[data-settings-save]": saveButton, ".settings-autosave-banner": new Element(),
      })[selector],
    });
    fields.forEach((field) => { field.form = form; });
    saveButton.form = form;
    const calls = [];
    const controller = module.namespace.bindAutoSave(form, {
      read: () => Object.fromEntries(fields.filter((field) => !field.disabled).map((field) => [field.name, field.type === "checkbox" ? field.checked : field.value])),
      save: async (patch) => { calls.push(JSON.parse(JSON.stringify(patch))); return save(patch); },
    });
    controller.initialize();
    return { form, fields, status, feedback, saveButton, retry, calls, controller };
  }
  function edit(field, value, event = "input") {
    document.activeElement = field;
    field.value = value;
    document.dispatch(event, field);
  }
  function blur(field) { document.activeElement = null; document.dispatch("focusout", field); }
  function confirm(item) { document.activeElement = item.saveButton; item.form.dispatch("submit"); }
  async function runTimers() {
    const pending = [...timers.values()];
    timers.clear();
    for (const timer of pending) { now = Math.max(now, timer.due); timer.callback(); }
    await flush();
  }
  return { document, window, form, edit, blur, confirm, runTimers, flush, timers };
}

test("纯参数输入和 change 均不保存，失焦后才保存", async () => {
  const h = await harness();
  const item = h.form([{ name: "interval_seconds", type: "number", value: "20" }]);
  h.edit(item.fields[0], "30");
  h.edit(item.fields[0], "31", "change");
  await h.runTimers();
  assert.equal(item.calls.length, 0);
  assert.equal(item.form.dataset.saveMode, "auto");
  h.blur(item.fields[0]);
  await h.runTimers();
  assert.deepEqual(item.calls, [{ interval_seconds: "31" }]);
});

test("已失焦的参数不能带上仍在编辑的另一项", async () => {
  const h = await harness();
  const item = h.form([{ name: "minimum", type: "number", value: "1" }, { name: "maximum", type: "number", value: "2" }]);
  h.edit(item.fields[0], "3"); h.blur(item.fields[0]);
  await h.runTimers();
  h.edit(item.fields[1], "8");
  await h.runTimers();
  assert.deepEqual(item.calls, [{ minimum: "3" }]);
  h.blur(item.fields[1]); await h.runTimers();
  assert.deepEqual(item.calls[1], { maximum: "8" });
});

test("请求期间的新修改保留，重新失焦后才提交", async () => {
  const h = await harness();
  let finish;
  const item = h.form([{ name: "limit", type: "number", value: "1" }], () => new Promise((resolve) => { finish = resolve; }));
  h.edit(item.fields[0], "2"); h.blur(item.fields[0]); await h.runTimers();
  h.edit(item.fields[0], "3");
  finish({}); await h.flush(); await h.runTimers();
  assert.equal(item.calls.length, 1);
  assert.equal(item.controller.hasChanges(), true);
  h.blur(item.fields[0]); await h.runTimers();
  assert.deepEqual(item.calls[1], { limit: "3" });
  finish({}); await h.flush();
});

test("参数保存排队期间，其他仍在编辑的设置不会被一起提交", async () => {
  const h = await harness();
  let finish;
  const blocking = h.form([{ name: "limit", type: "number" }], () => new Promise((resolve) => { finish = resolve; }));
  h.edit(blocking.fields[0], "1"); h.blur(blocking.fields[0]); await h.runTimers();
  const item = h.form([{ name: "minimum", type: "number", value: "1" }, { name: "maximum", type: "number", value: "2" }]);
  h.edit(item.fields[0], "3"); h.blur(item.fields[0]); await h.runTimers();
  h.edit(item.fields[1], "8");
  finish({}); await h.flush(); await h.runTimers();
  assert.deepEqual(item.calls, [{ minimum: "3" }]);
  assert.equal(item.controller.isDirty("maximum"), true);
  h.blur(item.fields[1]); await h.runTimers();
  assert.deepEqual(item.calls[1], { maximum: "8" });
});

test("IP、端口、域名、路径、账号和标签让整张表单采用确认保存", async () => {
  for (const spec of [
    { name: "web_host", type: "text" }, { name: "serverPort", type: "number" },
    { name: "domain", type: "text" }, { name: "cache_dir", type: "text" },
    { name: "username", type: "password" }, { name: "tags", type: "text" },
  ]) {
    const h = await harness();
    const item = h.form([spec, { name: "limit", type: "number", value: "1" }]);
    h.edit(item.fields[1], "5"); h.blur(item.fields[1]);
    h.window.dispatch("online"); await h.runTimers();
    assert.equal(item.calls.length, 0, spec.name);
    assert.equal(item.form.dataset.saveMode, "manual");
    assert.equal(item.saveButton.hidden, false);
    h.confirm(item); await h.flush();
    assert.deepEqual(item.calls, [{ limit: "5" }]);
  }
});

test("文本选择项只有显式声明为参数时才允许自动保存", async () => {
  const h = await harness();
  const parameter = h.form([{ name: "mode", type: "select-one", dataset: { parameter: "true" } }]);
  const address = h.form([{ name: "server_ip", type: "number", dataset: { parameter: "true" } }]);
  assert.equal(parameter.form.dataset.saveMode, "auto");
  assert.equal(address.form.dataset.saveMode, "manual");
});

test("在设置项内按 Enter 不提交尚未失焦的表单", async () => {
  const h = await harness();
  const item = h.form([{ name: "url", value: "https://old.test" }]);
  h.edit(item.fields[0], "https://new.test");
  item.form.dispatch("submit"); await h.flush();
  assert.equal(item.calls.length, 0);
  h.blur(item.fields[0]); h.confirm(item); await h.flush();
  assert.deepEqual(item.calls, [{ url: "https://new.test" }]);
});

test("队列仅保存确认时的值，排队后继续编辑必须再次确认", async () => {
  const h = await harness();
  let finish;
  const first = h.form([{ name: "limit", type: "number" }], () => new Promise((resolve) => { finish = resolve; }));
  h.edit(first.fields[0], "2"); h.blur(first.fields[0]); await h.runTimers();
  const item = h.form([{ name: "url" }]);
  h.edit(item.fields[0], "https://confirmed.test"); h.blur(item.fields[0]); h.confirm(item);
  h.edit(item.fields[0], "https://draft.test");
  finish({}); await h.flush(); await h.runTimers();
  assert.deepEqual(item.calls, [{ url: "https://confirmed.test" }]);
  assert.equal(item.controller.hasChanges(), true);
  h.blur(item.fields[0]); await h.runTimers();
  assert.equal(item.calls.length, 1);
  h.confirm(item); await h.flush();
  assert.deepEqual(item.calls[1], { url: "https://draft.test" });
});

test("输入法组合期间禁止保存，组合结束且失焦后才能保存参数", async () => {
  const h = await harness();
  const item = h.form([{ name: "limit", type: "number" }]);
  h.document.dispatch("compositionstart", item.fields[0]);
  h.edit(item.fields[0], "12"); h.blur(item.fields[0]); await h.runTimers();
  assert.equal(item.calls.length, 0);
  h.document.dispatch("compositionend", item.fields[0]); await h.runTimers();
  assert.deepEqual(item.calls, [{ limit: "12" }]);
});

test("手动保存失败保留草稿，不会自动重试或联网后写入", async () => {
  const h = await harness();
  const item = h.form([{ name: "url" }], async () => { throw new Error("offline"); });
  h.edit(item.fields[0], "https://draft.test"); h.blur(item.fields[0]); h.confirm(item); await h.flush();
  h.window.dispatch("online"); await h.runTimers();
  assert.equal(item.calls.length, 1);
  assert.equal(item.controller.hasChanges(), true);
  assert.match(item.status.textContent, /未保存/);
  h.document.activeElement = item.retry;
  item.retry.dispatch("click"); await h.flush();
  assert.equal(item.calls.length, 2);
});

test("无效设置不写入，修正并确认后才写入", async () => {
  const h = await harness();
  const item = h.form([{ name: "url", validity: { valid: false } }]);
  h.edit(item.fields[0], "invalid"); h.blur(item.fields[0]); h.confirm(item); await h.flush();
  assert.equal(item.calls.length, 0);
  item.fields[0].validity.valid = true;
  h.edit(item.fields[0], "https://valid.test"); h.blur(item.fields[0]); h.confirm(item); await h.flush();
  assert.deepEqual(item.calls, [{ url: "https://valid.test" }]);
});
