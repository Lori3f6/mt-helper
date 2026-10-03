const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

function deferred() {
  let resolve;
  let reject;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}

async function createAccountApp() {
  const registry = new Map();
  for (const id of [
    "account-info", "account-info-notice", "account-info-values", "account-profile-details",
    "account-client-list", "account-client-items", "account-client-count", "seedbox-banner",
    "refresh-account-info", "examinations-panel", "examinations-notice", "examinations-list",
  ]) {
    const classes = new Set();
    registry.set(`#${id}`, {
      hidden: true, disabled: false, open: false, dataset: {}, innerHTML: "", textContent: "",
      classList: {
        add: (value) => classes.add(value), remove: (value) => classes.delete(value),
        toggle: (value, enabled) => enabled ? classes.add(value) : classes.delete(value),
      },
    });
  }
  const state = {
    brushTaskSiteId: "mteam-default",
    brushSites: [
      { site_id: "mteam-default", adapter_type: "mteams", site_name: "M-Team" },
      { site_id: "second", adapter_type: "mteams", site_name: "第二站" },
      { site_id: "rss", adapter_type: "generic", site_name: "RSS" },
    ],
    accountUid: "", examinationUid: "", completedExaminationUids: new Set(),
  };
  const requests = [];
  const storage = new Map();
  let now = 1_000_000;
  const requestJson = (url) => {
    const pending = deferred();
    requests.push({ url, ...pending });
    return pending.promise;
  };
  const context = vm.createContext({
    console, Date: { now: () => now },
    localStorage: {
      getItem: (key) => storage.get(key), setItem: (key, value) => storage.set(key, value),
      removeItem: (key) => storage.delete(key),
    },
  });
  const modules = {
    "./api.js": { requestJson },
    "./dom.js": { $: (selector) => registry.get(selector) || null },
    "./format.js": {
      escapeHtml: (value) => String(value).replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll('"', "&quot;"),
      magicNumber: (value) => String(value),
    },
    "./messages.js": { errorText: (error) => error.message },
    "./state.js": { state },
  };
  const source = fs.readFileSync(path.join(__dirname, "../../webapp/static/modules/account.js"), "utf8");
  const entry = new vm.SourceTextModule(source, { context });
  await entry.link((specifier) => {
    const exports = modules[specifier];
    return new vm.SyntheticModule(Object.keys(exports), function () {
      for (const [name, value] of Object.entries(exports)) this.setExport(name, value);
    }, { context });
  });
  await entry.evaluate();
  return {
    app: entry.namespace, state, requests, storage, registry,
    element: (id) => registry.get(`#${id}`), advance: (milliseconds) => { now += milliseconds; },
    select(siteId) { state.brushTaskSiteId = siteId; return entry.namespace.selectAccountSite(siteId); },
  };
}

const account = (username, extra = {}) => ({ uid: "100", username, uploaded: 1024, ...extra });
const exam = (title) => ({ items: [{ title, status: "ONGOING", upload_target: 100, uploaded: 20 }] });
const flush = async () => { for (let index = 0; index < 8; index += 1) await Promise.resolve(); };

test("unsupported and unknown sites keep complete placeholders without fetching the default account", async () => {
  const env = await createAccountApp();
  await env.select("rss");
  const html = env.element("account-info-values").innerHTML;
  for (const label of ["用户名", "UID", "魔力值", "时魔", "分享率", "当前活动"]) assert.ok(html.includes(label), label);
  assert.ok((html.match(/—/g) || []).length >= 9);
  assert.equal(env.element("account-profile-details").innerHTML, "");
  assert.equal(env.element("account-profile-details").hidden, true);
  assert.match(env.element("account-client-items").innerHTML, /IPv4.*—/);
  assert.equal(env.element("account-info").hidden, false);
  assert.equal(env.element("refresh-account-info").disabled, true);
  assert.equal(env.element("seedbox-banner").hidden, true);
  await env.select("missing-site");
  assert.equal(env.requests.length, 0);
  env.state.brushSites.push({ site_id: "missing-site", adapter_type: "mteams" });
  const pending = env.app.selectAccountSite("missing-site");
  assert.equal(env.requests[0].url, "/api/sites/missing-site/account");
  env.requests[0].resolve(account("new site"));
  await pending;
});

test("late account responses stay in their site's cache and never overwrite a different tab", async () => {
  const env = await createAccountApp();
  const first = env.select("mteam-default");
  const second = env.select("second");
  env.requests[1].resolve(account("second account"));
  await second;
  env.requests[2].resolve(exam("second exam"));
  await flush();
  env.requests[0].resolve(account("first account", { active_clients: [{ ip: "10.1.2.3", ip_seedbox: true }] }));
  await first;
  assert.match(env.element("account-info-values").innerHTML, /second account/);
  assert.match(env.element("examinations-list").innerHTML, /second exam/);
  assert.equal(env.element("seedbox-banner").hidden, true);
  const before = env.requests.length;
  await env.select("mteam-default");
  assert.match(env.element("account-info-values").innerHTML, /first account/);
  assert.equal(env.element("seedbox-banner").hidden, false);
  assert.equal(env.requests.length, before + 1); // Only the newly selected site's exams.
  assert.equal(env.requests.at(-1).url, "/api/sites/mteam-default/examinations");
  env.requests.at(-1).resolve(exam("first exam"));
  await flush();
  await env.select("second");
  assert.match(env.element("account-info-values").innerHTML, /second account/);
  assert.equal(env.element("seedbox-banner").hidden, true);
  assert.match(env.element("examinations-list").innerHTML, /second exam/);
  assert.equal(env.requests.length, before + 1);
});

test("same-site requests deduplicate and explicit refresh uses the current site's account and exam routes", async () => {
  const env = await createAccountApp();
  const first = env.select("second");
  assert.equal(env.app.loadAccountInfo(), first);
  assert.equal(env.app.selectAccountSite("second"), first);
  assert.equal(env.requests.length, 1);
  env.requests[0].resolve(account("old"));
  await first;
  env.requests[1].resolve(exam("old exam"));
  await flush();
  for (let index = 0; index < 5; index += 1) await env.app.selectAccountSite("second");
  assert.equal(env.requests.length, 2);
  const refresh = env.app.loadAccountInfo({ forceRefresh: true });
  assert.equal(env.requests[2].url, "/api/sites/second/account?refresh=1");
  assert.equal(env.element("refresh-account-info").disabled, true);
  env.requests[2].resolve(account("fresh"));
  await refresh;
  assert.equal(env.requests[3].url, "/api/sites/second/examinations");
  assert.match(env.element("account-info-values").innerHTML, /fresh/);
  assert.equal(env.element("refresh-account-info").disabled, false);
});

test("same UID on different sites has independent exam completion and late exam responses", async () => {
  const env = await createAccountApp();
  const first = env.select("mteam-default");
  env.requests[0].resolve(account("first"));
  await first;
  const firstExam = env.requests[1];
  const second = env.select("second");
  env.requests[2].resolve(account("second"));
  await second;
  env.requests[3].resolve(exam("second running exam"));
  await flush();
  firstExam.resolve({ items: [] });
  await flush();
  assert.match(env.element("examinations-list").innerHTML, /second running exam/);
  assert.equal(env.app.examinationWasCompleted("100", "mteam-default"), true);
  assert.equal(env.app.examinationWasCompleted("100", "second"), false);
  await env.select("mteam-default");
  assert.equal(env.element("examinations-panel").hidden, true);
  await env.select("second");
  assert.equal(env.element("examinations-panel").hidden, false);
  assert.equal(env.requests.length, 4);
});

test("late account or examination errors cannot display under an unsupported tab", async () => {
  const env = await createAccountApp();
  const first = env.select("mteam-default");
  env.requests[0].resolve(account("first", { active_clients: [{ ip_seedbox: true }] }));
  await first;
  const refresh = env.app.loadAccountInfo({ forceRefresh: true });
  await env.select("rss");
  env.requests[1].reject(new Error("old examination error"));
  env.requests[2].reject(new Error("old account error"));
  await refresh;
  await flush();
  assert.equal(env.element("seedbox-banner").hidden, true);
  assert.equal(env.element("examinations-panel").hidden, true);
  assert.match(env.element("account-info-notice").textContent, /暂不支持/);
  assert.doesNotMatch(env.element("account-info-values").innerHTML, /first/);
});

test("automatic status renders back off after errors while manual refresh retries immediately", async () => {
  const env = await createAccountApp();
  const first = env.select("second");
  env.requests[0].reject(new Error("temporarily unavailable"));
  await first;
  for (let index = 0; index < 5; index += 1) await env.app.selectAccountSite("second");
  assert.equal(env.requests.length, 1);
  assert.equal(env.element("account-info").hidden, false);
  const retry = env.app.loadAccountInfo({ forceRefresh: true });
  assert.equal(env.requests[1].url, "/api/sites/second/account?refresh=1");
  env.requests[1].resolve(account("recovered"));
  await retry;
  env.requests[2].resolve({ items: [] });
  await flush();
  env.advance(180_001);
  const periodic = env.app.loadMTeamInfo();
  assert.equal(env.requests[3].url, "/api/sites/second/account");
  env.requests[3].resolve(account("periodic"));
  await periodic;
});

test("cached status updates preserve revealed account DOM and back off after exam failures", async () => {
  const env = await createAccountApp();
  const first = env.select("second");
  env.requests[0].resolve(account("second"));
  await first;
  env.requests[1].reject(new Error("exam unavailable"));
  await flush();
  env.element("account-info-values").innerHTML = "UID revealed by the user";
  for (let index = 0; index < 5; index += 1) await env.app.selectAccountSite("second");
  assert.equal(env.requests.length, 2);
  assert.equal(env.element("account-info-values").innerHTML, "UID revealed by the user");
  assert.match(env.element("examinations-notice").textContent, /exam unavailable/);
  env.advance(30_001);
  await env.app.selectAccountSite("second");
  assert.equal(env.requests[2].url, "/api/sites/second/examinations");
  env.requests[2].resolve(exam("exam recovered"));
  await flush();
  assert.match(env.element("examinations-list").innerHTML, /exam recovered/);
});

test("pages without the account panel do not issue account requests", async () => {
  const env = await createAccountApp();
  env.registry.delete("#account-info");
  await env.app.selectAccountSite("mteam-default");
  assert.equal(env.requests.length, 0);
});

test("KamePT profile fields belong to its adapter block and disappear on other tabs", async () => {
  const env = await createAccountApp();
  env.state.brushSites.push({ site_id: "kame", adapter_type: "kamept", capabilities: { account: true, active_clients: true, examinations: false } });
  const pending = env.select("kame");
  env.requests[0].resolve(account("Kame account", {
    site_details: { kamept: { member_title: "Power User", last_login: "2026-10-02", join_time: "2025-01-01", seeding_points: 678 } },
    active_clients: [{ agent: "qBittorrent 5", ip: "192.0.2.10", ipv6: "2001:db8::10", port: 51413 }],
  }));
  await pending;
  const profile = env.element("account-profile-details");
  assert.equal(profile.hidden, false);
  for (const label of ["用户等级", "最近登录", "加入日期", "做种积分"]) assert.ok(profile.innerHTML.includes(label));
  assert.match(profile.innerHTML, /678/);
  assert.match(env.element("account-client-items").innerHTML, /端口.*51413/);
  assert.match(env.element("account-client-items").innerHTML, /Seedbox 标识.*—/);
  await env.select("rss");
  assert.equal(profile.hidden, true);
  assert.equal(profile.innerHTML, "");
  for (const label of ["用户等级", "最近登录", "加入日期", "做种积分"]) {
    assert.ok(!env.element("account-info-values").innerHTML.includes(label));
  }
});

test("KamePT examination goals use site metrics and explicit passed results stay visible", async () => {
  const env = await createAccountApp();
  env.state.brushSites.push({ site_id: "kame", adapter_type: "kamept", capabilities: { account: true, examinations: true } });
  const pending = env.select("kame");
  env.requests[0].resolve(account("Kame"));
  await pending;
  await flush();
  env.requests[1].resolve({ items: [{ title: "新手考核", status: "PASSED", start_at: "2026-10-01", end_at: "2026-10-31",
    goals: [{ label: "做种积分增量", current: 3001, target: 3000, current_text: "3,001", target_text: "3,000", passed: true }] }] });
  await flush();
  const html = env.element("examinations-list").innerHTML;
  assert.match(html, /做种积分增量/);
  assert.match(html, /3,001 \/ 3,000/);
  assert.match(html, /100.0%/);
  assert.match(html, /已通过/);
  assert.doesNotMatch(html, /魔力值|下载量|上传量/);
  assert.equal(env.element("examinations-panel").hidden, false);
  assert.equal(env.app.examinationWasCompleted("100", "kame"), false);
});

test("missing KamePT examination does not permanently suppress subsequent reads", async () => {
  const env = await createAccountApp();
  env.state.brushSites.push({ site_id: "kame", adapter_type: "kamept", capabilities: { account: true, examinations: true } });
  const pending = env.select("kame");
  env.requests[0].resolve(account("Kame"));
  await pending;
  await flush();
  env.requests[1].resolve({ items: [] });
  await flush();
  assert.equal(env.app.examinationWasCompleted("100", "kame"), false);
  env.advance(181_000);
  const exams = env.app.loadExaminations("100", { siteId: "kame" });
  assert.equal(env.requests[2].url, "/api/sites/kame/examinations");
  env.requests[2].resolve({ items: [{ title: "新手考核", status: "ONGOING", goals: [{ label: "积分", current: null, target: 100, current_text: "未知", target_text: "100" }] }] });
  await exams;
  assert.match(env.element("examinations-list").innerHTML, /未知 \/ 100/);
  assert.doesNotMatch(env.element("examinations-list").innerHTML, /0.0%/);
});
