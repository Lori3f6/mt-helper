/**
 * 在最小 DOM 桩上执行真实的 webapp/static/app.js，验证任务表格的排序接线。
 * 只注册排序相关代码路径用到的选择器，不模拟完整浏览器。
 */
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const STATIC_ROOT = path.join(__dirname, "..", "..", "webapp", "static");
const SORT_KEYS = ["name", "score", "state", "progress", "size", "upspeed", "dlspeed", "uploaded", "downloaded", "category"];
const CANDIDATE_SORT_KEYS = ["name", "age_weeks", "seeders", "leechers", "candidate_a_estimate", "density", "size_bytes", "discount_end_at", "status"];

class FakeElement {
  constructor(tagName, dataset = {}) {
    this.tagName = tagName.toUpperCase();
    this.dataset = dataset;
    this.attributes = {};
    this.listeners = {};
    this.innerHTML = "";
    this.textContent = "";
    this.hidden = false;
    this.disabled = false;
    this.classList = { toggle() {}, add() {}, remove() {} };
  }

  setAttribute(name, value) {
    this.attributes[name] = String(value);
  }

  removeAttribute(name) {
    delete this.attributes[name];
  }

  hasAttribute(name) {
    return Object.hasOwn(this.attributes, name);
  }

  addEventListener(type, handler) {
    (this.listeners[type] = this.listeners[type] || []).push(handler);
  }

  dispatch(type, event) {
    for (const handler of this.listeners[type] || []) handler(event);
  }

  closest(selector) {
    if (selector === "th[data-sort-key]" && this.tagName === "TH" && this.dataset.sortKey !== undefined) return this;
    return null;
  }
}

function makeTable(table, keys = SORT_KEYS) {
  const thead = new FakeElement("thead", { sortTable: table });
  const headers = keys.map((key) => new FakeElement("th", { sortKey: key }));
  const actions = new FakeElement("th");
  return { thead, headers, actions };
}

async function createApp(fetch = undefined) {
  const brush = makeTable("brush");
  const other = makeTable("other");
  const candidates = makeTable("magic-candidates", CANDIDATE_SORT_KEYS);
  const brushBody = new FakeElement("tbody");
  const magicCandidatesBody = new FakeElement("tbody");
  const otherBody = new FakeElement("tbody");
  const brushCount = new FakeElement("span");
  const otherCount = new FakeElement("span");
  const magicCandidateCount = new FakeElement("span");
  const magicCandidatePage = new FakeElement("span");
  const magicCandidatePages = new FakeElement("span");
  const magicCandidatePrev = new FakeElement("button");
  const magicCandidateNext = new FakeElement("button");
  const brushCandidateDialog = new FakeElement("dialog");

  const registry = new Map([
    ["thead[data-sort-table]", [brush.thead, other.thead, candidates.thead]],
    ['thead[data-sort-table="brush"] th[data-sort-key]', brush.headers],
    ['thead[data-sort-table="other"] th[data-sort-key]', other.headers],
    ['thead[data-sort-table="magic-candidates"] th[data-sort-key]', candidates.headers],
    ["#brush-tasks-body", brushBody],
    ["#magic-candidates-body", magicCandidatesBody],
    ["#magic-candidate-count", magicCandidateCount],
    ["#magic-candidate-page", magicCandidatePage],
    ["#magic-candidate-pages", magicCandidatePages],
    ["#magic-candidate-prev", magicCandidatePrev],
    ["#magic-candidate-next", magicCandidateNext],
    ["#brush-candidate-dialog", brushCandidateDialog],
    ["#other-tasks-body", otherBody],
    ["#brush-task-count", brushCount],
    ["#other-task-count", otherCount],
    ["#brush-status-text", new FakeElement("span")],
    ["#brush-count", new FakeElement("span")],
    ["#brush-count-val", new FakeElement("span")],
  ]);

  const document = {
    querySelector: (selector) => registry.get(selector) || null,
    querySelectorAll: (selector) => registry.get(selector) || [],
    addEventListener: () => {},
  };
  const window = { setTimeout: () => 0, clearTimeout: () => {}, setInterval: () => 0 };

  const context = vm.createContext({ document, window, console, fetch, TaskSort: undefined });
  vm.runInContext(fs.readFileSync(path.join(STATIC_ROOT, "task-sort.js"), "utf8"), context);
  const modules = new Map();
  function loadModule(filename) {
    if (!modules.has(filename)) {
      modules.set(filename, new vm.SourceTextModule(fs.readFileSync(filename, "utf8"), {
        context, identifier: filename,
      }));
    }
    return modules.get(filename);
  }
  const entry = loadModule(path.join(STATIC_ROOT, "app.js"));
  await entry.link((specifier, parent) => loadModule(path.resolve(path.dirname(parent.identifier), specifier)));
  await entry.evaluate();
  const namespace = (name) => modules.get(path.join(STATIC_ROOT, "modules", `${name}.js`)).namespace;
  const app = {
    state: namespace("state").state,
    renderTasks: namespace("tasks").renderTasks,
    selectBrushTaskSite: namespace("tasks").selectBrushTaskSite,
    updateBrushTaskSelectionUi: namespace("tasks").updateBrushTaskSelectionUi,
    brushTasksForSite: namespace("brush-sites").brushTasksForSite,
    brushSites: namespace("brush-sites").brushSites,
    brushNextRunText: namespace("brush").brushNextRunText,
    brushSummaryStatus: namespace("brush").brushSummaryStatus,
    brushLastRunText: namespace("brush").brushLastRunText,
    brushTaskMetrics: namespace("brush-sites").brushTaskMetrics,
    renderBrushStatus: namespace("brush").renderBrushStatus,
    loadBrushStatus: namespace("brush").loadBrushStatus,
    toggleBrushDetails: namespace("brush").toggleBrushDetails,
    renderBrushToggles: namespace("brush").renderBrushToggles,
    toggleAllBrush: namespace("brush").toggleAllBrush,
    registry,
    bindSortHandlers: namespace("events").bindSortHandlers,
    formatBytes: namespace("format").formatBytes,
    formatSpeed: namespace("format").formatSpeed,
    discountBadge: namespace("format").discountBadge,
    renderMagicCandidates: namespace("magic").renderMagicCandidates,
    formatSeedingWeeks: namespace("format").formatSeedingWeeks,
  };
  return {
    app,
    brush,
    other,
    candidates,
    brushBody,
    magicCandidatesBody,
    otherBody,
    magicCandidatePage,
    magicCandidatePages,
    magicCandidatePrev,
    magicCandidateNext,
  };
}

function task(overrides) {
  return Object.assign({
    hash: "h", name: "", score: 0, state: "downloading", progress: 0, size: 0,
    size_display: "0 B", upspeed: 0, dlspeed: 0, uploaded: 0, downloaded: 0, category: "",
  }, overrides);
}

function payload(brushItems, otherItems) {
  return {
    brush_items: brushItems,
    other_items: otherItems,
    brush_total: brushItems.length,
    other_total: otherItems.length,
  };
}

const BRUSH_ITEMS = [
  task({ hash: "b1", name: "乙", size: 300, progress: 3, dlspeed: 30, upspeed: 3, uploaded: 300, downloaded: 3000, state: "downloading" }),
  task({ hash: "b2", name: "甲", size: 100, progress: 1, dlspeed: 10, upspeed: 1, uploaded: 100, downloaded: 1000, state: "error" }),
  task({ hash: "b3", name: "丙", size: 200, progress: 2, dlspeed: 20, upspeed: 2, uploaded: 200, downloaded: 2000, state: "uploading" }),
];

test("顶部刷流按钮按全局开关显示，切换站点或当前周期不会改变它", async () => {
  const { app } = await createApp();
  const top = new FakeElement("button");
  app.registry.set("#toggle-brush", top);
  app.state.brushSites = [
    { site_id: "mteam-default", site_name: "M-Team", enabled: true, running: false },
    { site_id: "other", site_name: "Other PT", enabled: false, running: false },
  ];
  app.state.brushGlobalEnabled = true;
  app.state.brushTaskSiteId = "other";
  app.renderBrushToggles();
  assert.equal(top.textContent, "停止刷流");
  assert.equal(top.attributes["aria-label"], "停止刷流（所有站点）");
  app.state.brushTaskSiteId = "mteam-default";
  app.renderBrushToggles();
  assert.equal(top.textContent, "停止刷流");
  app.state.brushGlobalEnabled = false;
  app.state.brushSites[0].running = true;
  app.renderBrushToggles();
  assert.equal(top.textContent, "开始刷流");
  assert.equal(top.disabled, false);
});

test("顶部刷流请求控制所有站点且待处理时阻止重复提交", async () => {
  const calls = [];
  let finishRequest;
  const { app } = await createApp(async (url, options) => {
    calls.push({ url, options });
    if (url === "/api/brush/status") return {
      ok: true, json: async () => ({ global_enabled: false, sites: [
        { site_id: "mteam-default", enabled: false }, { site_id: "other", enabled: false },
      ] }),
    };
    await new Promise((resolve) => { finishRequest = resolve; });
    return { ok: true, json: async () => ({ enabled: false, message: "已停止所有站点" }) };
  });
  const top = new FakeElement("button");
  app.registry.set("#toggle-brush", top);
  app.registry.set("#toast", new FakeElement("div"));
  app.state.brushGlobalEnabled = true;
  app.state.brushTaskSiteId = "other";
  app.state.brushStatusLoading = true;
  const pending = app.toggleAllBrush();
  await app.toggleAllBrush();
  assert.equal(calls.length, 1);
  assert.equal(calls[0].url, "/api/brush/stop");
  assert.equal(calls[0].options.body, "{}");
  assert.equal(top.disabled, true);
  finishRequest();
  await pending;
  assert.equal(top.textContent, "开始刷流");
  assert.equal(top.disabled, false);
  assert.equal(calls[1].url, "/api/brush/status", "全局操作结束后必须重新读取全部站点，即使此前有状态请求在途");
  assert.ok(app.state.brushSites.every((site) => !site.enabled));
});

test("全局操作前发出的旧状态响应不能覆盖操作后的站点状态", async () => {
  let finishOld;
  let statusReads = 0;
  const snapshot = (enabled) => ({ global_enabled: enabled, sites: [
    { site_id: "mteam-default", enabled }, { site_id: "other", enabled },
  ] });
  const { app } = await createApp(async (url) => {
    if (url === "/api/brush/status" && ++statusReads === 1) {
      await new Promise((resolve) => { finishOld = resolve; });
      return { ok: true, json: async () => snapshot(true) };
    }
    return { ok: true, json: async () => url === "/api/brush/status" ? snapshot(false) : { enabled: false } };
  });
  app.registry.set("#toggle-brush", new FakeElement("button"));
  app.registry.set("#toast", new FakeElement("div"));
  app.state.brushGlobalEnabled = true;
  const oldRead = app.loadBrushStatus();
  await app.toggleAllBrush();
  assert.equal(app.state.brushGlobalEnabled, false);
  finishOld(); await oldRead;
  assert.equal(app.state.brushGlobalEnabled, false);
  assert.ok(app.state.brushSites.every((site) => !site.enabled));
});

test("全局操作期间忽略 SSE 的中间状态，单站请求未完成时不能发起全局操作", async () => {
  const { app } = await createApp(() => { throw new Error("unexpected request"); });
  const top = new FakeElement("button");
  app.registry.set("#toggle-brush", top);
  app.state.brushGlobalEnabled = false;
  app.state.brushGlobalTogglePending = "start";
  app.renderBrushStatus({ global_enabled: true, sites: [{ site_id: "other", enabled: true }] });
  assert.equal(app.state.brushGlobalEnabled, false);
  app.state.brushGlobalTogglePending = "";
  app.state.brushSiteTogglePending.set("other", "start");
  app.renderBrushToggles();
  assert.equal(top.disabled, true);
  await app.toggleAllBrush();
  assert.equal(app.state.brushGlobalTogglePending, "");
});

test("刷流菜单统一展开和收起全部站点，保留各站点行", async () => {
  const { app } = await createApp();
  const cards = [new FakeElement("details", { brushSiteCard: "mteam-default" }), new FakeElement("details", { brushSiteCard: "other" })];
  const toggle = new FakeElement("button");
  const totals = new FakeElement("div");
  app.registry.set("[data-brush-site-card]", cards);
  app.registry.set("#brush-details-toggle", toggle);
  app.registry.set("#brush-total-metrics", totals);
  app.toggleBrushDetails();
  assert.ok(cards.every((card) => card.open));
  assert.equal(toggle.attributes["aria-expanded"], "true");
  assert.equal(totals.hidden, false);
  app.toggleBrushDetails();
  assert.ok(cards.every((card) => !card.open && !card.hidden));
  assert.equal(toggle.attributes["aria-expanded"], "false");
  assert.equal(totals.hidden, false);
  assert.equal(app.state.brushSiteExpanded.get("other"), false);
});

test("折叠摘要分别显示等待倒计时、运行和停止状态，使用刷流专用时间", async () => {
  const { app } = await createApp();
  assert.equal(app.brushSummaryStatus({ enabled: true, scheduler_ready: true, next_run_in_seconds: 75 }, 5), "等待刷流（70秒后）");
  assert.equal(app.brushSummaryStatus({ enabled: true, running: true, progress_activity: "cycle" }), "正在刷流（0% / 预计时间待估算）");
  assert.equal(app.brushSummaryStatus({ enabled: true, running: true, progress_percent: 72.3, cycle_eta_seconds: 185 }, 10), "正在刷流（72% / 预计3分钟）");
  assert.equal(app.brushSummaryStatus({ enabled: true, running: true, progress_percent: 98, cycle_eta_seconds: 30 }, 10), "正在刷流（98% / 预计不足1分钟）");
  assert.equal(app.brushSummaryStatus({ enabled: false, running: false }), "已停用");
  assert.equal(app.brushSummaryStatus({ enabled: true, scheduler_ready: false }), "等待配置");
  const now = Date.parse("2026-10-02T12:00:00Z");
  assert.equal(app.brushLastRunText({ last_cycle_finished: "2026-10-02T11:55:00Z", last_finished: "2026-10-02T11:59:59Z" }, now), "上次刷流：5分钟前");
  assert.equal(app.brushLastRunText({ last_finished: "2026-10-02T11:59:59Z" }, now), "尚未刷流");
  assert.equal(app.brushLastRunText({ last_cycle_started: "2026-10-02T11:55:00Z", cycle_running: false }, now), "上次刷流：5分钟前");
});

test("磁盘数字统计估算已下载大小和完整大小，按站点隔离且不使用累计下载流量", async () => {
  const { app } = await createApp();
  app.state.taskItems.brush = [
    task({ site_id: "mteam-default", size: 100, progress: 25, downloaded: 900 }),
    task({ site_id: "other", size: 200, progress: 100, downloaded: 600 }),
  ];
  const site = app.brushTaskMetrics(app.brushTasksForSite("mteam-default"));
  const all = app.brushTaskMetrics(app.state.taskItems.brush);
  assert.equal(site.downloadedSize, 25);
  assert.equal(site.size, 100);
  assert.equal(all.downloadedSize, 225);
  assert.equal(all.size, 300);
});

test("刷流站点筛选隔离任务、分页与批量选择，刷新后保持所选站点", async () => {
  const { app, brushBody } = await createApp();
  const selectPage = new FakeElement("input");
  app.registry.set("#brush-select-page", selectPage);
  app.state.brushSites = [
    { site_id: "mteam-default", site_name: "M-Team" },
    { site_id: "other", site_name: "Other PT" },
    { site_id: "empty", site_name: "Empty PT" },
  ];
  const items = [
    task({ hash: "m", name: "M-Team 任务", site_id: "mteam-default" }),
    ...Array.from({ length: 12 }, (_, i) => task({ hash: `o${i}`, name: `其他任务${i}`, site_id: "other" })),
  ];
  app.renderTasks(payload(items, []));
  assert.deepEqual(rowNames(brushBody), ["M-Team 任务"]);
  app.state.selectedBrushHashes.add("m");
  app.selectBrushTaskSite("other");
  assert.equal(app.state.selectedBrushHashes.size, 0, "切换站点应清除隐藏任务的选择");
  assert.equal(app.brushTasksForSite().length, 12);
  assert.equal(rowNames(brushBody).length, 10);
  app.state.selectedBrushHashes.add("m");
  app.updateBrushTaskSelectionUi();
  assert.equal(selectPage.checked, false, "其他站点任务不能让本页全选");
  app.state.brushTaskPage = 2;
  app.renderTasks(payload(items, []));
  assert.deepEqual(rowNames(brushBody), ["其他任务10", "其他任务11"]);
  assert.equal(app.state.brushTaskSiteId, "other");
  assert.equal(app.state.selectedBrushHashes.size, 0);
  app.selectBrushTaskSite("mteam-default");
  app.selectBrushTaskSite("other");
  assert.equal(app.state.brushTaskPage, 2, "每个站点恢复自己的页码");
  app.selectBrushTaskSite("empty");
  assert.ok(brushBody.innerHTML.includes("暂无任务"));
  assert.equal(selectPage.disabled, true);
});

test("各站点倒计时使用自己的运行状态和等待时间", async () => {
  const { app } = await createApp();
  assert.equal(app.brushNextRunText({ enabled: true, next_run_in_seconds: 65 }, 5), "1分0秒");
  assert.equal(app.brushNextRunText({ enabled: true, next_run_in_seconds: 125 }, 5), "2分0秒");
  assert.equal(app.brushNextRunText({ enabled: false }, 5), "已停止");
  assert.equal(app.brushNextRunText({ enabled: true, running: true, progress_activity: "cycle" }, 5), "本轮完成后开始计时");
  assert.equal(app.brushNextRunText({ enabled: true, scheduler_ready: false }, 5), "等待配置");
});

function rowNames(body) {
  return [...body.innerHTML.matchAll(/<div class="task-name">(.*?)<\/div>/g)].map((match) => match[1]);
}

function clickHeader(table, key) {
  const header = table.headers.find((item) => item.dataset.sortKey === key);
  table.thead.dispatch("click", { target: header });
  return header;
}

test("点击表头三次依次为降序、升序、取消排序", async () => {
  const { app, brush, brushBody } = await createApp();
  app.bindSortHandlers();
  app.renderTasks(payload(BRUSH_ITEMS, []));

  // 第一次点击：最大值排在最上面
  clickHeader(brush, "size");
  assert.equal(brushBody.innerHTML.indexOf(">乙<") < brushBody.innerHTML.indexOf(">甲<"), true, "第一次点击应把 size 最大的排在前");

  // 第二次点击：最小值排在最上面
  clickHeader(brush, "size");
  assert.equal(brushBody.innerHTML.indexOf(">甲<") < brushBody.innerHTML.indexOf(">乙<"), true, "第二次点击应把 size 最小的排在前");

  clickHeader(brush, "size");
  assert.deepEqual(rowNames(brushBody), ["乙", "甲", "丙"], "取消排序后应回到后端原始顺序");
});

test("排序结果在重新渲染后保持", async () => {
  const { app, brush, brushBody } = await createApp();
  app.bindSortHandlers();
  app.renderTasks(payload(BRUSH_ITEMS, []));
  clickHeader(brush, "size");
  clickHeader(brush, "size");
  assert.deepEqual(rowNames(brushBody), ["甲", "丙", "乙"], "第二次点击后为升序");

  // 模拟 3 秒自动刷新：定时器会再次调用 renderTasks，不传任何排序参数。
  app.renderTasks(payload(BRUSH_ITEMS, []));
  assert.deepEqual(rowNames(brushBody), ["甲", "丙", "乙"], "自动刷新后升序必须保持");
});

test("两张任务表的排序互不影响", async () => {
  const { app, brush, other, brushBody, otherBody } = await createApp();
  app.bindSortHandlers();
  const otherItems = [
    task({ hash: "o1", name: "子", size: 10 }),
    task({ hash: "o2", name: "丑", size: 20 }),
  ];
  app.renderTasks(payload(BRUSH_ITEMS, otherItems));

  clickHeader(brush, "size");
  assert.deepEqual(rowNames(otherBody), ["子", "丑"], "刷流表排序不应改变其他表的顺序");

  clickHeader(other, "size");
  clickHeader(other, "size");
  assert.deepEqual(rowNames(otherBody), ["子", "丑"], "两次点击后按 size 升序");
  assert.deepEqual(rowNames(brushBody), ["乙", "丙", "甲"], "其他表排序不应影响已经降序的刷流表");
});

test("表头 aria-sort 反映当前排序方向", async () => {
  const { app, brush } = await createApp();
  app.bindSortHandlers();
  app.renderTasks(payload(BRUSH_ITEMS, []));
  const size = brush.headers.find((item) => item.dataset.sortKey === "size");

  assert.equal(size.attributes["aria-sort"], undefined);

  clickHeader(brush, "size");
  assert.equal(size.attributes["aria-sort"], "descending", "第一次点击是降序");

  clickHeader(brush, "size");
  assert.equal(size.attributes["aria-sort"], "ascending", "第二次点击是升序");

  clickHeader(brush, "size");
  assert.equal(size.attributes["aria-sort"], undefined);
});

test("切换到其他列时只保留一个 aria-sort", async () => {
  const { app, brush } = await createApp();
  app.bindSortHandlers();
  app.renderTasks(payload(BRUSH_ITEMS, []));
  const size = brush.headers.find((item) => item.dataset.sortKey === "size");
  const name = brush.headers.find((item) => item.dataset.sortKey === "name");

  clickHeader(brush, "size");
  clickHeader(brush, "name");
  assert.equal(size.attributes["aria-sort"], undefined);
  assert.equal(name.attributes["aria-sort"], "descending");
});

test("点击操作列表头不改变排序", async () => {
  const { app, brush, brushBody } = await createApp();
  app.bindSortHandlers();
  app.renderTasks(payload(BRUSH_ITEMS, []));
  clickHeader(brush, "size");

  brush.thead.dispatch("click", { target: brush.actions });
  assert.deepEqual(rowNames(brushBody), ["乙", "丙", "甲"]);
  assert.equal(brush.headers.find((item) => item.dataset.sortKey === "size").attributes["aria-sort"], "descending");
});

test("状态列渲染为中文", async () => {
  const { app, brushBody } = await createApp();
  app.renderTasks(payload(BRUSH_ITEMS, []));
  assert.ok(brushBody.innerHTML.includes("下载中"));
  assert.ok(brushBody.innerHTML.includes("错误"));
  assert.ok(brushBody.innerHTML.includes("上传中"));
  assert.ok(!brushBody.innerHTML.includes("downloading"));
});

test("速度与累积流量按后端同款单位标签渲染", async () => {
  const { app, brushBody } = await createApp();
  app.renderTasks(payload([task({ hash: "x", name: "甲", dlspeed: 1024 * 1024, upspeed: 0, downloaded: 1024 * 1024 * 1024, uploaded: 512 })], []));

  assert.ok(brushBody.innerHTML.includes("1.00 MB/s"), "下载速度应与后端 format_bytes 一致使用 MB");
  assert.ok(brushBody.innerHTML.includes("0 B/s"), "零速度显示 0 B/s");
  assert.ok(brushBody.innerHTML.includes("1.00 GB"), "累积流量应与后端同款单位标签");
  assert.ok(brushBody.innerHTML.includes("512.00 B"));
  assert.ok(!brushBody.innerHTML.includes("MiB") && !brushBody.innerHTML.includes("GiB"), "不应混用二进制单位标签");
});

test("优惠状态在任务名旁渲染为徽章", async () => {
  const { app, brushBody } = await createApp();
  app.renderTasks(payload([
    task({ hash: "a", name: "甲", discount_display: "免费", discount_expired: false }),
    task({ hash: "b", name: "乙", discount_display: "2X 免费", discount_expired: false }),
    task({ hash: "c", name: "丙", discount_display: "免费", discount_expired: true }),
    task({ hash: "d", name: "丁" }),
  ], []));

  const badge = (cls, label) =>
    `<span class="discount-badge ${cls}" title="M-Team 优惠状态">${label}</span>`;

  assert.ok(brushBody.innerHTML.includes(badge("discount-active", "免费")), "免费应显示为有效徽章");
  assert.ok(brushBody.innerHTML.includes(badge("discount-active", "2X 免费")), "2X 免费应显示为有效徽章");
  assert.ok(brushBody.innerHTML.includes(badge("discount-expired", "免费已结束")), "到期应显示为失效徽章");
  assert.ok(
    brushBody.innerHTML.includes('<div class="task-name">丁</div>'),
    "没有优惠数据的任务不应渲染徽章",
  );
});

test("已完成任务不显示已结束的免费标签", async () => {
  const { app } = await createApp();
  assert.equal(
    app.discountBadge({ discount_display: "免费", discount_expired: true, progress: 100 }),
    "",
  );
});

test("刷魔候选使用统一免费标签并显示基础信息", async () => {
  const { app, magicCandidatesBody } = await createApp();
  app.renderMagicCandidates([{
    name: "甲",
    mteam_id: "101",
    discount_display: "2X 免费",
    discount_expired: false,
    age_weeks: 49 / (7 * 24),
    created_at: "2026-01-01T00:00:00+00:00",
    seeders: 12,
    leechers: 8,
    candidate_a_estimate: 1.2,
    density: 2.3,
    size_bytes: 1024,
    discount_end_at: "2026-09-18 00:00:00",
  }]);
  assert.ok(magicCandidatesBody.innerHTML.includes("discount-active"));
  assert.ok(magicCandidatesBody.innerHTML.includes("2X 免费"));
  assert.ok(magicCandidatesBody.innerHTML.includes("0.29 周"));
  assert.ok(magicCandidatesBody.innerHTML.includes(">12<"));
  assert.ok(magicCandidatesBody.innerHTML.includes(">8<"));
  assert.ok(magicCandidatesBody.innerHTML.includes("已计算"));
});

test("刷魔候选在前端分页并保持排序状态", async () => {
  const { app, candidates, magicCandidatesBody, magicCandidatePage, magicCandidatePages, magicCandidateNext } = await createApp();
  app.bindSortHandlers();
  const items = Array.from({ length: 11 }, (_, index) => ({
    name: `任务${index}`,
    mteam_id: String(index),
    age_weeks: index,
    seeders: index,
    leechers: index,
    candidate_a_estimate: index,
    density: index,
    size_bytes: index + 1,
    discount_display: "免费",
    discount_expired: false,
    discount_end_at: "2026-09-18 00:00:00",
  }));
  app.renderMagicCandidates(items);
  assert.equal(magicCandidatePage.value, "1");
  assert.equal(magicCandidatePages.textContent, "3");
  assert.equal(magicCandidateNext.disabled, false);
  assert.equal((magicCandidatesBody.innerHTML.match(/任务/g) || []).length, 5);

  const sizeHeader = candidates.headers.find((item) => item.dataset.sortKey === "size_bytes");
  candidates.thead.dispatch("click", { target: sizeHeader });
  assert.ok(magicCandidatesBody.innerHTML.indexOf("任务10") < magicCandidatesBody.innerHTML.indexOf("任务9"));
});

test("收益分渲染在任务名右侧，缺失时显示占位符", async () => {
  const { app, brushBody } = await createApp();
  app.renderTasks(payload([
    task({ hash: "a", name: "甲", score: 708 }),
    task({ hash: "b", name: "乙", score: 10.5 }),
    task({ hash: "c", name: "丙", score: null }),
  ], []));

  const cells = [...brushBody.innerHTML.matchAll(/<td class="task-score"[^>]*>([^<]*)<\/td>/g)]
    .map((match) => match[1]);
  assert.deepEqual(cells, ["708", "10.5", "—"], "整数不带小数位，缺失分数显示破折号");
});

test("formatBytes 与后端 format_bytes 输出一致", async () => {
  const { app } = await createApp();
  assert.equal(app.formatBytes(0), "0 B");
  assert.equal(app.formatBytes(null), "—");
  assert.equal(app.formatBytes(undefined), "—");
  assert.equal(app.formatBytes("abc"), "—");
  assert.equal(app.formatBytes(1024 * 1024), "1.00 MB");
  assert.equal(app.formatBytes(1024 * 1024 * 1024), "1.00 GB");
  assert.equal(app.formatSpeed(1024 * 1024), "1.00 MB/s");
  assert.equal(app.formatSpeed(0), "0 B/s");
});

test("停用站点稳定排序到最后，状态变化后重新排序且不改变选中站点", async () => {
  const { app } = await createApp();
  app.state.brushSites = [
    { site_id: "off-a", enabled: false },
    { site_id: "on-a", enabled: true },
    { site_id: "off-b", enabled: false },
    { site_id: "on-b", enabled: true },
  ];
  app.state.brushTaskSiteId = "off-a";
  assert.deepEqual(Array.from(app.brushSites(), (site) => site.site_id), ["on-a", "on-b", "off-a", "off-b"]);
  app.state.brushSites[0].enabled = true;
  assert.deepEqual(Array.from(app.brushSites(), (site) => site.site_id), ["off-a", "on-a", "on-b", "off-b"]);
  assert.equal(app.state.brushTaskSiteId, "off-a");
});


test("保留任务显示状态及恢复操作，退出刷流空间统计", async () => {
  const { app, brushBody } = await createApp();
  const kept = task({ hash: "kept", name: "保留任务", size: 200, progress: 100, protected: true });
  const managed = task({ hash: "managed", name: "普通任务", size: 100, progress: 50 });
  app.renderTasks(payload([kept, managed], []));
  assert.ok(brushBody.innerHTML.includes("已保留"));
  assert.ok(brushBody.innerHTML.includes('data-protected="false">恢复刷流管理'));
  assert.ok(brushBody.innerHTML.includes('data-protected="true">保留'));
  const metrics = app.brushTaskMetrics([kept, managed]);
  assert.equal(metrics.size, 100);
  assert.equal(metrics.downloadedSize, 50);
});
