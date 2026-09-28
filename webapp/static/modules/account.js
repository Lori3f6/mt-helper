import { requestJson } from "./api.js";
import { $ } from "./dom.js";
import { escapeHtml, magicNumber } from "./format.js";
import { errorText } from "./messages.js";
import { state } from "./state.js";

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

export function examinationGoal(label, current, target, formatter) {
  const currentNumber = Number(current);
  const targetNumber = Number(target);
  const percent = Number.isFinite(currentNumber) && Number.isFinite(targetNumber) && targetNumber > 0
    ? Math.max(0, Math.min(100, currentNumber / targetNumber * 100))
    : 0;
  return `<span class="examination-goal-item">
    <span class="examination-goal-label">${escapeHtml(label)}：</span>
    <span class="examination-goal-value">${escapeHtml(formatter(current))} / ${escapeHtml(formatter(target))}</span>
    <span class="examination-goal-percent">（${percent.toFixed(1)}%）</span>
  </span>`;
}

export function examinationWasCompleted(uid) {
  if (!uid) return state.examinationUid === "completed-without-uid";
  if (state.completedExaminationUids.has(uid)) return true;
  try {
    return localStorage.getItem(`mt-helper:examination-completed:${uid}`) === "1";
  } catch {
    return false;
  }
}

export function rememberCompletedExamination(uid) {
  state.examinationUid = uid || "completed-without-uid";
  if (!uid) return;
  state.completedExaminationUids.add(uid);
  try {
    localStorage.setItem(`mt-helper:examination-completed:${uid}`, "1");
  } catch {
    // Keep the completed state for this page session if storage is unavailable.
  }
}

export function hideExaminations() {
  $("#examinations-panel").hidden = true;
  $("#examinations-notice").hidden = true;
  $("#examinations-list").innerHTML = "";
}

export function examinationIsCompleted(item) {
  const status = String(item?.status || "").trim().toUpperCase();
  return ["COMPLETED", "COMPLETE", "PASSED", "PASS"].includes(status) || status.includes("已通过");
}

export function renderExaminations(data) {
  const panel = $("#examinations-panel");
  const notice = $("#examinations-notice");
  const list = $("#examinations-list");
  const items = data.items || [];
  if (!items.length) {
    panel.hidden = true;
    list.innerHTML = "";
    return;
  }
  panel.hidden = false;
  notice.hidden = true;
  list.innerHTML = items.map((item) => {
    const status = { ONGOING: "进行中", COMPLETED: "已完成", EXPIRED: "已结束" }[item.status] || item.status || "进行中";
    return `<article class="examination-card">
      <div class="examination-heading"><h3>${escapeHtml(item.title)}</h3><span class="examination-status">${escapeHtml(status)}</span></div>
      <div class="examination-meta">
        <span>开始：${escapeHtml(item.start_at || "—")}</span>
        <span>截止：${escapeHtml(item.end_at || "—")}</span>
      </div>
      ${item.description ? `<p class="examination-description">${escapeHtml(item.description)}</p>` : ""}
      <div class="examination-goals">
        ${examinationGoal("上传量", item.uploaded, item.upload_target, formatExaminationBytes)}
        ${examinationGoal("下载量", item.downloaded, item.download_target, formatExaminationBytes)}
        ${examinationGoal("魔力值", item.bonuses, item.bonus_target, formatExaminationNumber)}
      </div>
    </article>`;
  }).join("");
}

export async function loadExaminations(uid = state.accountUid) {
  const accountUid = String(uid || "").trim();
  if (examinationWasCompleted(accountUid)) {
    hideExaminations();
    return;
  }
  if (state.examinationsLoading) return;
  state.examinationsLoading = true;
  const panel = $("#examinations-panel");
  const notice = $("#examinations-notice");
  try {
    const data = await requestJson("/api/examinations");
    const items = Array.isArray(data.items) ? data.items : [];
    if (!items.length || items.some(examinationIsCompleted)) {
      // The endpoint lists active exams; an empty successful result means there is no exam to track.
      rememberCompletedExamination(accountUid);
      hideExaminations();
      return;
    }
    renderExaminations(data);
  } catch (error) {
    panel.hidden = false;
    notice.hidden = false;
    notice.textContent = errorText(error);
    notice.classList.add("error");
    $("#examinations-list").innerHTML = "";
  } finally {
    state.examinationsLoading = false;
  }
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
  return `<button class="masked-address" type="button" data-family="${family}" aria-expanded="false" aria-label="显示完整 ${family} 地址" title="点击显示完整地址"><span>${formatted}</span></button>`;
}

export function renderAccountInfo(data) {
  const panel = $("#account-info");
  const notice = $("#account-info-notice");
  const values = $("#account-info-values");
  const profileDetails = $("#account-profile-details");
  const clientsPanel = $("#account-client-list");
  const clientsOutput = $("#account-client-items");
  const seedboxBanner = $("#seedbox-banner");
  state.accountUid = String(data.uid ?? "").trim();
  panel.hidden = false;
  notice.hidden = true;
  notice.classList.remove("error");
  const shareRate = data.share_rate === null || data.share_rate === undefined || data.share_rate === ""
    ? "—"
    : String(data.share_rate);
  const hourlyBonus = data.hourly_bonus !== null && data.hourly_bonus !== undefined
    ? `<span>时魔：<strong class="account-value">${escapeHtml(magicNumber(data.hourly_bonus))}/h</strong></span>`
    : "";
  const uid = String(data.uid ?? "").trim();
  values.innerHTML = [
    `<span>用户名：<strong class="account-value">${escapeHtml(data.username || "—")}</strong></span>`,
    `<span>UID：${uid ? `<button class="privacy-reveal" type="button" aria-expanded="false" aria-label="显示 UID" title="点击显示 UID"><span class="privacy-hidden-value">${escapeHtml(uid)}</span></button>` : `<strong class="account-value">—</strong>`}</span>`,
    `<span>魔力值：<strong class="account-value">${escapeHtml(formatAccountNumber(data.bonus))}</strong></span>`,
    hourlyBonus,
    `<span>分享率 / 上传 / 下载：<strong class="account-value">${escapeHtml(shareRate)} / <span class="account-transfer"><span class="speed-arrow up" role="img" aria-label="上传">↑</span>${escapeHtml(formatAccountBytes(data.uploaded))}</span> / <span class="account-transfer"><span class="speed-arrow down" role="img" aria-label="下载">↓</span>${escapeHtml(formatAccountBytes(data.downloaded))}</span></strong></span>`,
    `<span>当前活动：<strong class="account-value"><span class="account-transfer"><span class="speed-arrow up" role="img" aria-label="上传">↑</span>${escapeHtml(formatAccountNumber(data.uploading))}</span> / <span class="account-transfer"><span class="speed-arrow down" role="img" aria-label="下载">↓</span>${escapeHtml(formatAccountNumber(data.downloading))}</span></strong></span>`,
  ].filter(Boolean).join("");

  const profileLabels = {
    member_title: "用户等级",
    last_login: "最近登录",
  };
  const details = data.profile_details && typeof data.profile_details === "object"
    ? Object.entries(profileLabels)
      .filter(([key]) => data.profile_details[key] !== undefined && data.profile_details[key] !== null && String(data.profile_details[key]).trim())
      .map(([key, label]) => `<span>${label}：<strong class="account-value">${escapeHtml(data.profile_details[key])}</strong></span>`)
    : [];
  profileDetails.innerHTML = details.join("");
  profileDetails.hidden = details.length === 0;

  const activeClients = Array.isArray(data.active_clients) ? data.active_clients : [];
  const seedboxDetected = activeClients.some((client) =>
    Boolean(client?.ip_seedbox || client?.ipv6_seedbox));
  const clients = activeClients
    .map((client, index) => {
      const ipv4 = String(client?.ip || "").trim();
      const ipv6 = String(client?.ipv6 || "").trim();
      const seedbox = Boolean(client?.ip_seedbox || client?.ipv6_seedbox);
      if (!ipv4 && !ipv6 && !seedbox) return "";
      const agent = String(client?.agent || `客户端 ${index + 1}`).trim();
      const addresses = [
        ipv4 ? `<span>IPv4：<strong class="account-value">${maskedAddressMarkup(ipv4, "IPv4")}</strong></span>` : "",
        ipv6 ? `<span>IPv6：<strong class="account-value">${maskedAddressMarkup(ipv6, "IPv6")}</strong></span>` : "",
      ].filter(Boolean).join("");
      return `<div class="account-client-item">
        <span>客户端：<strong class="account-value">${escapeHtml(agent)}</strong></span>
        ${addresses}
        <span>Seedbox 标识：<strong class="account-value">${seedbox ? "有" : "无"}</strong></span>
      </div>`;
    })
    .filter(Boolean);
  clientsOutput.innerHTML = clients.join("");
  clientsPanel.hidden = clients.length === 0;
  $("#account-client-count").textContent = clients.length ? `（${clients.length}）` : "";

  if (Array.isArray(data.active_clients)) {
    const previouslyDetected = clientsPanel.dataset.seedboxDetected === "true";
    if (seedboxDetected && !previouslyDetected) clientsPanel.open = true;
    else if (!seedboxDetected && previouslyDetected) clientsPanel.open = false;
    clientsPanel.dataset.seedboxDetected = String(seedboxDetected);
    seedboxBanner.hidden = !seedboxDetected;
    seedboxBanner.textContent = seedboxDetected
      ? "⚠️ 检测到活动客户端存在 Seedbox 标识。下载流量可能被错误统计，请检查客户端；可在通用设置中启用自动暂停。"
      : "";
  }
}

export function loadAccountInfo({ forceRefresh = false } = {}) {
  if (state.accountLoading) return state.accountLoadPromise || Promise.resolve(null);
  state.accountLoading = true;
  const refreshButton = $("#refresh-account-info");
  if (refreshButton) {
    refreshButton.disabled = true;
    refreshButton.classList.add("is-refreshing");
  }
  const panel = $("#account-info");
  const notice = $("#account-info-notice");
  state.accountLoadPromise = (async () => {
    try {
      const data = await requestJson(`/api/account${forceRefresh ? "?refresh=1" : ""}`);
      renderAccountInfo(data);
      return data;
    } catch (error) {
      state.accountUid = "";
      panel.hidden = true;
      notice.hidden = false;
      notice.textContent = errorText(error);
      notice.classList.add("error");
      $("#account-info-values").innerHTML = "";
      $("#account-profile-details").innerHTML = "";
      $("#account-profile-details").hidden = true;
      $("#account-client-items").innerHTML = "";
      $("#account-client-list").hidden = true;
      return null;
    } finally {
      state.accountLoading = false;
      state.accountLoadPromise = null;
      if (refreshButton) {
        refreshButton.disabled = false;
        refreshButton.classList.remove("is-refreshing");
      }
    }
  })();
  return state.accountLoadPromise;
}

export function loadMTeamInfo() {
  return loadAccountInfo().then((data) => loadExaminations(data?.uid || state.accountUid));
}
