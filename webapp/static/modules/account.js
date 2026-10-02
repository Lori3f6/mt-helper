import { requestJson } from "./api.js";
import { $ } from "./dom.js";
import { escapeHtml, magicNumber } from "./format.js";
import { errorText } from "./messages.js";
import { state } from "./state.js";

const DEFAULT_SITE_ID = "mteam-default";
const CACHE_MILLISECONDS = 180_000;
const siteAccounts = new Map();
const completedExaminations = new Set();
let displayedSiteId = "";
let displayedAccountData = null;

function currentSiteId() {
  return String(state.brushTaskSiteId || DEFAULT_SITE_ID);
}

function accountEntry(siteId) {
  if (!siteAccounts.has(siteId)) siteAccounts.set(siteId, {
    data: null, receivedAt: 0, promise: null, error: null, failedAt: 0,
    examinations: null, examinationUid: "", examinationsAt: 0, examinationPromise: null,
    examinationError: null, examinationErrorUid: "", examinationsFailedAt: 0,
  });
  return siteAccounts.get(siteId);
}

function siteSupports(siteId, capability) {
  const site = state.brushSites.find((item) => item.site_id === siteId);
  if (typeof site?.capabilities?.[capability] === "boolean") return site.capabilities[capability];
  if (site) return site.adapter_type === "mteams";
  // The default selection is available before the first site status arrives.
  return siteId === DEFAULT_SITE_ID && state.brushSites.length === 0;
}

function isCurrentSite(siteId) {
  return siteId === currentSiteId() && siteId === displayedSiteId;
}

function syncLoading(siteId) {
  if (!isCurrentSite(siteId)) return;
  const entry = accountEntry(siteId);
  state.accountLoading = Boolean(entry.promise);
  state.accountLoadPromise = entry.promise;
  state.examinationsLoading = Boolean(entry.examinationPromise);
  const button = $("#refresh-account-info");
  if (button) {
    button.disabled = state.accountLoading || !siteSupports(siteId, "account");
    button.classList.toggle("is-refreshing", state.accountLoading);
  }
}

function examinationKey(uid, siteId) {
  return `${siteId}:${String(uid || "").trim() || "without-uid"}`;
}

export function formatExaminationBytes(value) {
  if (value === null || value === undefined || value === "") return "—";
  const amount = Number(value);
  if (!Number.isFinite(amount)) return "—";
  if (amount === 0) return "0 B";
  const units = ["B", "KiB", "MiB", "GiB", "TiB"];
  let index = 0;
  let current = amount;
  while (Math.abs(current) >= 1024 && index < units.length - 1) {
    current /= 1024;
    index += 1;
  }
  return `${current.toFixed(index === 0 ? 0 : 2)} ${units[index]}`;
}

export function formatExaminationNumber(value) {
  if (value === null || value === undefined || value === "") return "—";
  const amount = Number(value);
  if (!Number.isFinite(amount)) return "—";
  return Number.isInteger(amount) ? String(amount) : amount.toFixed(1);
}

export function examinationGoal(label, current, target, formatter, display = {}) {
  const currentNumber = Number(current);
  const targetNumber = Number(target);
  const known = current !== null && current !== undefined && target !== null && target !== undefined
    && Number.isFinite(currentNumber) && Number.isFinite(targetNumber) && targetNumber > 0;
  const percent = known
    ? Math.max(0, Math.min(100, currentNumber / targetNumber * 100))
    : 0;
  return `<span class="examination-goal-item">
    <span class="examination-goal-label">${escapeHtml(label)}：</span>
    <span class="examination-goal-value">${escapeHtml(display.current_text ?? formatter(current))} / ${escapeHtml(display.target_text ?? formatter(target))}</span>
    <span class="examination-goal-percent">（${known ? `${percent.toFixed(1)}%` : "—"}）${display.passed === true ? " 已通过" : display.passed === false ? " 未通过" : ""}</span>
  </span>`;
}

export function examinationWasCompleted(uid, siteId = currentSiteId()) {
  const key = examinationKey(uid, siteId);
  if (completedExaminations.has(key)) return true;
  if (!uid) return false;
  try {
    return localStorage.getItem(`mt-helper:examination-completed:${key}`) === "1";
  } catch {
    return false;
  }
}

export function rememberCompletedExamination(uid, siteId = currentSiteId()) {
  const key = examinationKey(uid, siteId);
  completedExaminations.add(key);
  if (isCurrentSite(siteId)) state.examinationUid = uid || "completed-without-uid";
  if (!uid) return;
  try {
    localStorage.setItem(`mt-helper:examination-completed:${key}`, "1");
  } catch {
    // Keep the completed state for this page session if storage is unavailable.
  }
}

export function hideExaminations() {
  if ($("#examinations-panel")) $("#examinations-panel").hidden = true;
  if ($("#examinations-notice")) $("#examinations-notice").hidden = true;
  if ($("#examinations-list")) $("#examinations-list").innerHTML = "";
}

export function examinationIsCompleted(item) {
  const status = String(item?.status || "").trim().toUpperCase();
  return ["COMPLETED", "COMPLETE", "PASSED", "PASS"].includes(status) || status.includes("已通过");
}

export function renderExaminations(data) {
  const panel = $("#examinations-panel");
  const notice = $("#examinations-notice");
  const list = $("#examinations-list");
  if (!panel || !notice || !list) return;
  const items = data.items || [];
  notice.hidden = true;
  notice.classList.remove("error");
  if (!items.length) {
    panel.hidden = true;
    list.innerHTML = "";
    return;
  }
  panel.hidden = false;
  notice.hidden = true;
  list.innerHTML = items.map((item) => {
    const status = { ONGOING: "进行中", COMPLETED: "已完成", PASSED: "已通过", EXPIRED: "已结束" }[item.status] || item.status || "进行中";
    return `<article class="examination-card">
      <div class="examination-heading"><h3>${escapeHtml(item.title)}</h3><span class="examination-status">${escapeHtml(status)}</span></div>
      <div class="examination-meta">
        <span>开始：${escapeHtml(item.start_at || "—")}</span>
        <span>截止：${escapeHtml(item.end_at || "—")}</span>
      </div>
      ${item.description ? `<p class="examination-description">${escapeHtml(item.description)}</p>` : ""}
      <div class="examination-goals">
        ${Array.isArray(item.goals) ? item.goals.map(goal => examinationGoal(goal.label, goal.current, goal.target, formatExaminationNumber, goal)).join("") : `
        ${examinationGoal("上传量", item.uploaded, item.upload_target, formatExaminationBytes)}
        ${examinationGoal("下载量", item.downloaded, item.download_target, formatExaminationBytes)}
        ${examinationGoal("魔力值", item.bonuses, item.bonus_target, formatExaminationNumber)}`}
      </div>
    </article>`;
  }).join("");
}

function showExaminationError(error) {
  const panel = $("#examinations-panel");
  const notice = $("#examinations-notice");
  if (panel && notice) {
    panel.hidden = false;
    notice.hidden = false;
    notice.textContent = errorText(error);
    notice.classList.add("error");
    $("#examinations-list").innerHTML = "";
  }
}

export function loadExaminations(uid = state.accountUid, { siteId = currentSiteId(), forceRefresh = false } = {}) {
  const accountUid = String(uid || "").trim();
  const kamept = state.brushSites.find(site => site.site_id === siteId)?.adapter_type === "kamept";
  if (!siteSupports(siteId, "examinations")) {
    if (isCurrentSite(siteId)) hideExaminations();
    return Promise.resolve(null);
  }
  const entry = accountEntry(siteId);
  if (entry.examinationPromise) return entry.examinationPromise;
  if (!forceRefresh && entry.examinationError && entry.examinationErrorUid === accountUid
      && Date.now() - entry.examinationsFailedAt < 30_000) {
    if (isCurrentSite(siteId)) showExaminationError(entry.examinationError);
    return Promise.resolve(null);
  }
  if (!kamept && !forceRefresh && examinationWasCompleted(accountUid, siteId)) {
    if (isCurrentSite(siteId)) hideExaminations();
    return Promise.resolve(null);
  }
  if (!forceRefresh && entry.examinations && entry.examinationUid === accountUid
      && Date.now() - entry.examinationsAt < CACHE_MILLISECONDS) {
    if (isCurrentSite(siteId)) renderExaminations(entry.examinations);
    return Promise.resolve(entry.examinations);
  }
  entry.examinationPromise = (async () => {
    try {
      const data = await requestJson(`/api/sites/${encodeURIComponent(siteId)}/examinations`, { notifyErrors: false });
      entry.examinations = data;
      entry.examinationUid = accountUid;
      entry.examinationsAt = Date.now();
      entry.examinationError = null;
      const items = Array.isArray(data.items) ? data.items : [];
      if (!kamept && (!items.length || items.some(examinationIsCompleted))) {
        rememberCompletedExamination(accountUid, siteId);
        if (isCurrentSite(siteId) && state.accountUid === accountUid) hideExaminations();
      } else {
        completedExaminations.delete(examinationKey(accountUid, siteId));
        try { localStorage.removeItem(`mt-helper:examination-completed:${examinationKey(accountUid, siteId)}`); } catch { /* Storage is optional. */ }
        if (isCurrentSite(siteId) && state.accountUid === accountUid) renderExaminations(data);
      }
      return data;
    } catch (error) {
      entry.examinationError = error;
      entry.examinationErrorUid = accountUid;
      entry.examinationsFailedAt = Date.now();
      entry.examinations = null;
      if (isCurrentSite(siteId) && state.accountUid === accountUid) {
        showExaminationError(error);
      }
      return null;
    } finally {
      entry.examinationPromise = null;
      syncLoading(siteId);
      if (isCurrentSite(siteId) && entry.data && String(entry.data.uid || "").trim() !== accountUid) {
        void loadExaminations(entry.data.uid, { siteId });
      }
    }
  })();
  syncLoading(siteId);
  return entry.examinationPromise;
}

export function formatAccountBytes(value) {
  if (value === null || value === undefined || value === "") return "—";
  const amount = Number(value);
  if (!Number.isFinite(amount)) return "—";
  if (amount === 0) return "0 B";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let index = 0;
  let current = amount;
  while (Math.abs(current) >= 1024 && index < units.length - 1) {
    current /= 1024;
    index += 1;
  }
  return `${current.toFixed(index === 0 ? 0 : 2)} ${units[index]}`;
}

export function formatAccountNumber(value) {
  if (value === null || value === undefined || value === "") return "—";
  const amount = Number(value);
  if (!Number.isFinite(amount)) return "—";
  return Number.isInteger(amount) ? String(amount) : amount.toFixed(1);
}

export function maskedAddressMarkup(address, family) {
  const value = String(address);
  const parts = value.split(/([.:])/);
  const segments = parts.flatMap((part, index) => index % 2 === 0 && part ? [index] : []);
  const first = segments[0];
  const last = segments.at(-1);
  const maskStart = first + 2;
  const maskEnd = last - 1;
  const formatted = maskStart < maskEnd
    ? `${parts.slice(0, maskStart).map(escapeHtml).join("")}<span class="masked-address-segment">${parts.slice(maskStart, maskEnd).map(escapeHtml).join("")}</span>${parts.slice(maskEnd).map(escapeHtml).join("")}`
    : escapeHtml(value);
  return `<button class="masked-address" type="button" data-family="${family}" aria-label="悬浮或键盘聚焦显示完整 ${family} 地址" title="鼠标悬浮显示完整地址，移开后恢复模糊"><span>${formatted}</span></button>`;
}

export function renderAccountInfo(data) {
  const panel = $("#account-info");
  const notice = $("#account-info-notice");
  const values = $("#account-info-values");
  const profileDetails = $("#account-profile-details");
  const clientsPanel = $("#account-client-list");
  const clientsOutput = $("#account-client-items");
  const seedboxBanner = $("#seedbox-banner");
  if (!panel || !notice || !values || !profileDetails || !clientsPanel || !clientsOutput) return;
  displayedAccountData = data;
  if (state.accountUid !== String(data.uid ?? "").trim()) {
    state.examinationUid = "";
    hideExaminations();
  }
  state.accountUid = String(data.uid ?? "").trim();
  panel.hidden = false;
  notice.hidden = true;
  notice.classList.remove("error");
  const shareRate = data.share_rate === null || data.share_rate === undefined || data.share_rate === ""
    ? "—"
    : String(data.share_rate);
  const hourlyBonus = `<span>时魔：<strong class="account-value">${data.hourly_bonus !== null && data.hourly_bonus !== undefined
    ? `${escapeHtml(magicNumber(data.hourly_bonus))}/h` : "—"}</strong></span>`;
  const uid = String(data.uid ?? "").trim();
  values.innerHTML = [
    `<span>用户名：<strong class="account-value">${escapeHtml(data.username || "—")}</strong></span>`,
    `<span>UID：${uid ? `<button class="privacy-reveal" type="button" aria-expanded="false" aria-label="显示 UID" title="点击显示 UID"><span class="privacy-hidden-value">${escapeHtml(uid)}</span></button>` : `<strong class="account-value">—</strong>`}</span>`,
    `<span>魔力值：<strong class="account-value">${escapeHtml(formatAccountNumber(data.bonus))}</strong></span>`,
    hourlyBonus,

    `<span>分享率 / 上传 / 下载：<strong class="account-value">${escapeHtml(shareRate)} / <span class="account-transfer"><span class="speed-arrow up" role="img" aria-label="上传">↑</span>${escapeHtml(formatAccountBytes(data.uploaded))}</span> / <span class="account-transfer"><span class="speed-arrow down" role="img" aria-label="下载">↓</span>${escapeHtml(formatAccountBytes(data.downloaded))}</span></strong></span>`,
    `<span>当前活动：<strong class="account-value"><span class="account-transfer"><span class="speed-arrow up" role="img" aria-label="上传">↑</span>${escapeHtml(formatAccountNumber(data.uploading))}</span> / <span class="account-transfer"><span class="speed-arrow down" role="img" aria-label="下载">↓</span>${escapeHtml(formatAccountNumber(data.downloading))}</span></strong></span>`,
  ].filter(Boolean).join("");

  const kameDetails = data.site_details?.kamept;
  const profileLabels = {
    member_title: "用户等级",
    last_login: "最近登录",
    join_time: "加入日期",
    seeding_points: "做种积分",
  };
  const details = kameDetails ? Object.entries(profileLabels).map(([key, label]) => {
    const value = key === "seeding_points" ? formatAccountNumber(kameDetails[key]) : kameDetails[key];
    return `<span>${label}：<strong class="account-value">${escapeHtml(value === undefined || value === null || !String(value).trim() ? "—" : value)}</strong></span>`;
  }) : [];
  profileDetails.innerHTML = details.join("");
  profileDetails.hidden = !kameDetails;

  const activeClients = Array.isArray(data.active_clients) ? data.active_clients : [];
  const seedboxDetected = activeClients.some((client) =>
    Boolean(client?.ip_seedbox || client?.ipv6_seedbox));
  const clients = activeClients
    .map((client, index) => {
      const ipv4 = String(client?.ip || "").trim();
      const ipv6 = String(client?.ipv6 || "").trim();
      const seedbox = Boolean(client?.ip_seedbox || client?.ipv6_seedbox);
      const seedboxKnown = typeof client?.ip_seedbox === "boolean" || typeof client?.ipv6_seedbox === "boolean";
      if (!ipv4 && !ipv6 && !seedbox) return "";
      const agent = String(client?.agent || `客户端 ${index + 1}`).trim();
      const addresses = [
        ipv4 ? `<span>IPv4：<strong class="account-value">${maskedAddressMarkup(ipv4, "IPv4")}</strong></span>` : "",
        ipv6 ? `<span>IPv6：<strong class="account-value">${maskedAddressMarkup(ipv6, "IPv6")}</strong></span>` : "",
      ].filter(Boolean).join("");
      return `<div class="account-client-item">
        <span>客户端：<strong class="account-value">${escapeHtml(agent)}</strong></span>
        ${addresses}
        ${client.port != null ? `<span>端口：<strong class="account-value">${escapeHtml(client.port)}</strong></span>` : ""}
        <span>Seedbox 标识：<strong class="account-value">${seedbox ? "有" : seedboxKnown ? "无" : "—"}</strong></span>
      </div>`;
    })
    .filter(Boolean);
  clientsOutput.innerHTML = clients.length ? clients.join("") : `<div class="account-client-item">
    <span>客户端：<strong class="account-value">—</strong></span>
    <span>IPv4：<strong class="account-value">—</strong></span>
    <span>IPv6：<strong class="account-value">—</strong></span>
    <span>Seedbox 标识：<strong class="account-value">—</strong></span>
  </div>`;
  clientsPanel.hidden = false;
  if ($("#account-client-count")) $("#account-client-count").textContent = Array.isArray(data.active_clients) ? `（${clients.length}）` : "（—）";

  const previouslyDetected = clientsPanel.dataset.seedboxDetected === "true";
  if (seedboxDetected && !previouslyDetected) clientsPanel.open = true;
  else if (!seedboxDetected && previouslyDetected) clientsPanel.open = false;
  clientsPanel.dataset.seedboxDetected = String(seedboxDetected);
  if (seedboxBanner) {
    seedboxBanner.hidden = !seedboxDetected;
    seedboxBanner.textContent = seedboxDetected
      ? "⚠️ 检测到活动客户端存在 Seedbox 标识。下载流量可能被错误统计，请检查客户端；可在通用设置中启用自动暂停。"
      : "";
  }
}

function showAccountNotice(message, error = false) {
  const notice = $("#account-info-notice");
  if (notice) {
    notice.hidden = !message;
    notice.textContent = message;
    notice.classList.toggle("error", error);
  }
}

function displaySite(siteId) {
  if (displayedSiteId !== siteId) {
    displayedSiteId = siteId;
    state.accountUid = "";
    state.examinationUid = "";
    renderAccountInfo({});
    hideExaminations();
    const clients = $("#account-client-list");
    if (clients) clients.open = false;
  }
  const site = state.brushSites.find((item) => item.site_id === siteId);
  const button = $("#refresh-account-info");
  if (button) button.title = `立即刷新 ${site?.site_name || site?.name || "当前站点"} 账号信息`;
  syncLoading(siteId);
}

export function loadAccountInfo({ forceRefresh = false, siteId = currentSiteId() } = {}) {
  if (!$("#account-info")) return Promise.resolve(null);
  if (siteId === currentSiteId()) displaySite(siteId);
  if (!siteSupports(siteId, "account")) {
    if (isCurrentSite(siteId)) {
      renderAccountInfo({});
      hideExaminations();
      showAccountNotice("此站点暂不支持账号信息，未提供的数据以 — 显示。");
      syncLoading(siteId);
    }
    return Promise.resolve(null);
  }
  const entry = accountEntry(siteId);
  if (entry.data && isCurrentSite(siteId) && displayedAccountData !== entry.data) renderAccountInfo(entry.data);
  if (entry.promise) {
    syncLoading(siteId);
    return entry.promise;
  }
  if (!forceRefresh && entry.data && Date.now() - entry.receivedAt < CACHE_MILLISECONDS) {
    if (isCurrentSite(siteId)) void loadExaminations(entry.data.uid, { siteId });
    return Promise.resolve(entry.data);
  }
  if (!forceRefresh && entry.error && Date.now() - entry.failedAt < 30_000) {
    if (isCurrentSite(siteId)) showAccountNotice(errorText(entry.error), true);
    return Promise.resolve(null);
  }
  if (isCurrentSite(siteId) && !entry.data) showAccountNotice("正在读取当前站点的账号信息…");
  entry.promise = (async () => {
    try {
      const data = await requestJson(`/api/sites/${encodeURIComponent(siteId)}/account${forceRefresh ? "?refresh=1" : ""}`, { notifyErrors: false });
      entry.data = data;
      entry.receivedAt = Date.now();
      entry.error = null;
      if (isCurrentSite(siteId)) {
        renderAccountInfo(data);
        void loadExaminations(data.uid, { siteId, forceRefresh });
      }
      return data;
    } catch (error) {
      entry.data = null;
      entry.receivedAt = 0;
      entry.error = error;
      entry.failedAt = Date.now();
      if (isCurrentSite(siteId)) {
        renderAccountInfo({});
        hideExaminations();
        showAccountNotice(errorText(error), true);
      }
      return null;
    } finally {
      entry.promise = null;
      syncLoading(siteId);
    }
  })();
  syncLoading(siteId);
  return entry.promise;
}

export function selectAccountSite(siteId = currentSiteId()) {
  // The task tabs own the selection. Ignore stale callbacks from an old tab.
  if (siteId !== currentSiteId()) return Promise.resolve(null);
  return loadAccountInfo({ siteId });
}

export function loadMTeamInfo() {
  return loadAccountInfo();
}
