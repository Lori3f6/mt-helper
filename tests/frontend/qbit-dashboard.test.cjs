const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const MODULE_ROOT = path.join(__dirname, "..", "..", "webapp", "static", "modules");
const METRICS = [
  "upload-speed", "download-speed", "uploaded", "downloaded", "seeds", "peers",
  "task-count", "downloading-count", "seeding-count", "paused-count", "free-space",
];

async function dashboard() {
  const elements = new Map(["status-text", "summary-line", ...METRICS].map((name) => [
    `#qbit-${name}`, { textContent: "", classList: { remove() {}, add() {} } },
  ]));
  const context = vm.createContext({ document: { querySelector: (selector) => elements.get(selector) } });
  const modules = new Map();
  function load(filename) {
    if (!modules.has(filename)) modules.set(filename, new vm.SourceTextModule(fs.readFileSync(filename, "utf8"), {
      context, identifier: filename,
    }));
    return modules.get(filename);
  }
  const entry = load(path.join(MODULE_ROOT, "qbit-dashboard.js"));
  await entry.link((specifier, parent) => load(path.resolve(path.dirname(parent.identifier), specifier)));
  await entry.evaluate();
  return { elements, render: entry.namespace.renderQbitStatus, value: (name) => elements.get(`#qbit-${name}`).textContent };
}

test("dashboard renders transfer totals, peers, task states and real disk space", async () => {
  const { render, value } = await dashboard();
  render({
    configured: true, connected: true, version: "5.2", connection_status: "connected",
    stats_available: true, task_counts_available: true, free_space_available: true,
    upload_speed: 1024, download_speed: 2048, uploaded: 3 * 1024 ** 3, downloaded: 4 * 1024 ** 3,
    peers: 12, seeds: 34, task_count: 20, downloading_count: 3, seeding_count: 10, paused_count: 7,
    free_space_bytes: 50 * 1024 ** 3,
  });
  assert.equal(value("upload-speed"), "1.00 KB/s");
  assert.equal(value("download-speed"), "2.00 KB/s");
  assert.equal(value("uploaded"), "3.00 GB");
  assert.equal(value("downloaded"), "4.00 GB");
  assert.equal(value("task-count"), "20");
  assert.equal(value("downloading-count"), "3");
  assert.equal(value("seeding-count"), "10");
  assert.equal(value("paused-count"), "7");
  assert.equal(value("free-space"), "50.00 GB");
  assert.match(value("summary-line"), /3.00 GB（12 Peers）/);
  assert.match(value("summary-line"), /4.00 GB（34 Seeds）/);
});

test("unavailable metrics stay unknown while available counts and zero disk space remain visible", async () => {
  const { render, value } = await dashboard();
  render({
    configured: true, connected: true, stats_available: false, task_counts_available: true,
    task_count: 0, downloading_count: 0, seeding_count: 0, paused_count: 0,
    free_space_available: true, free_space_bytes: 0,
  });
  assert.equal(value("uploaded"), "—");
  assert.equal(value("peers"), "—");
  assert.equal(value("task-count"), "0");
  assert.equal(value("downloading-count"), "0");
  assert.equal(value("free-space"), "0 B");
  render({ configured: true, connected: true, task_counts_available: true, task_count: 7 });
  assert.equal(value("task-count"), "7");
  assert.equal(value("downloading-count"), "—");
  assert.equal(value("free-space"), "—");
});

test("connection failure clears previously displayed statistics", async () => {
  const { render, value } = await dashboard();
  const previous = {
    configured: true, connected: true, stats_available: true, task_counts_available: true,
    upload_speed: 1024, task_count: 10, free_space_available: true, free_space_bytes: 1024,
  };
  render(previous);
  render({ ...previous, connected: false });
  assert.equal(value("status-text"), "连接失败");
  for (const metric of METRICS) assert.equal(value(metric), "—", metric);
});

test("连接恢复清除 qBittorrent banner，失败状态保留错误提示", async () => {
  const { render, elements } = await dashboard();
  const banner = { hidden: false, textContent: "qBittorrent 连接失败" };
  elements.set("#qbit-connection-banner", banner);
  render({ configured: true, connected: false });
  assert.equal(banner.hidden, false);
  render({ configured: true, connected: true });
  assert.equal(banner.hidden, true);
  assert.equal(banner.textContent, "");
});
