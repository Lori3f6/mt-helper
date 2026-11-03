import { requestJson } from "./api.js";
import { brushSites, ensureBrushTaskSite, renderBrushSiteMetrics } from "./brush-sites.js";
import { nextServiceToggleAction, renderServiceToggle } from "./controls.js";
import { renderCandidateJudgment, renderCycleReport } from "./cycle-report.js";
import { cooldownRemaining, cooldownText, renderCooldownBanner } from "./cooldown.js";
import { closeDialog, openDialog } from "./dialogs.js";
import { $, setTestResult, showToast } from "./dom.js";
import { escapeHtml, formatDuration } from "./format.js";
import { errorText, notifyErrorToast } from "./messages.js";
import { state } from "./state.js";
import { loadTasks, refreshTaskGroup, renderBrushSiteTabs } from "./tasks.js";

let statusSequence = 0;
let statusPromise = null;

export function loadBrushStatus({ force = false } = {}) {
  if (state.brushStatusLoading && !force) return statusPromise || Promise.resolve();
  const sequence = ++statusSequence;
  const controlVersion = state.brushControlVersion;
  state.brushStatusLoading = true;
  statusPromise = (async () => {
    try {
      const data = await requestJson("/api/brush/status");
      if (sequence === statusSequence && controlVersion === state.brushControlVersion) {
        renderBrushStatus(data, { afterControl: force });
      }
    } catch (_error) {
      if (sequence === statusSequence) $("#brush-status-text").textContent = "状态读取失败，请查看通知中心。";
    } finally {
      if (sequence === statusSequence) state.brushStatusLoading = false;
    }
  })();
  return statusPromise;
}

export function brushStatusText(site) {
  if (site.enabled === undefined) return "正在读取状态…";
  if (cooldownRemaining(site) > 0) return cooldownText(site);
  if (site.running) return !site.enabled ? "正在停止"
    : site.progress_activity === "retention" ? "正在保种检查" : "正在刷流";
  if (site.last_error) return "上轮刷流失败，详情请查看通知中心";
  if (!site.enabled) return "已停用";
  return site.scheduler_ready ? "已启用，等待下一轮" : "已启用，等待配置";
}

function siteCard(site) {
  const id = escapeHtml(site.site_id);
  const name = escapeHtml(site.site_name);
  return `<details class="brush-site-card" data-brush-site-card="${id}" aria-label="${name} 刷流服务"${state.brushSiteExpanded.get(site.site_id) ? " open" : ""}>
    <summary class="brush-site-summary" data-brush-site-summary="${id}">
      <strong class="brush-site-name">${name}</strong>
      <span class="brush-site-status" data-site-status></span>
      <span class="brush-site-last-run" data-site-last-run>尚未刷流</span>
      <span class="brush-site-disk" title="估算已下载大小 / 任务完整大小。已下载大小按大小 × 进度计算，不代表真实物理占用。"><span>磁盘（估算已下载 / 完整）</span><strong data-site-disk>—</strong></span>
    </summary>
    <div class="brush-site-details">
    <div class="brush-site-heading">
      <p class="task-meta" data-site-detail-status></p>
      <div class="actions">
        <button class="button small service-toggle" type="button" data-brush-site-toggle="${id}">开始刷流</button>
        <button class="button danger small" type="button" data-brush-site-delete="${id}" aria-haspopup="dialog">删除全部</button>
      </div>
    </div>
    <button class="brush-cycle-progress brush-candidate-trigger" type="button" data-brush-candidate-site="${id}" aria-label="查看 ${name} 本轮 RSS 候选" aria-haspopup="dialog" aria-controls="brush-candidate-dialog">
      <span class="brush-cycle-progress-header"><span data-site-progress-label>等待读取进度…</span><span data-site-progress-percent>0%</span></span>
      <span class="brush-progress-track" data-site-progress-track role="progressbar" aria-label="${name} 刷流进度" aria-valuemin="0" aria-valuemax="100" aria-valuenow="0"><span data-site-progress-bar></span></span>
      <span class="brush-cycle-next"><span>本次刷流预计剩余</span><strong data-site-cycle-eta>—</strong></span>
      <span class="brush-cycle-next"><span>距离下次刷流</span><strong data-site-next-run>—</strong></span>
    </button>
    <p class="task-meta" data-site-task-count>已追踪 0 个任务</p>

    </div>
  </details>`;
}

export function renderBrushStatus(data, { afterControl = false } = {}) {
  if (state.brushGlobalTogglePending && !afterControl) return;
  state.brushSites = Array.isArray(data.sites) ? data.sites : [{
    ...data, site_id: data.site_id || "mteam-default", site_name: data.site_name || "M-Team",
  }];
  state.brushSitesReceivedAt = Date.now();
  state.brushGlobalEnabled = typeof data.global_enabled === "boolean"
    ? data.global_enabled : state.brushSites.some((site) => site.enabled);
  ensureBrushTaskSite();
  const sites = brushSites().filter((site) => !site.deleted);
  const running = sites.filter((site) => site.running).length;
  const enabled = sites.filter((site) => site.enabled).length;
  $("#brush-status-text").textContent = `${sites.length} 个站点 · ${running} 个运行中 · ${enabled} 个已启用`;
  const count = sites.reduce((total, site) => total + (Number(site.tracked_count) || 0), 0);
  $("#brush-count").textContent = `已追踪 ${count} 个任务`;
  $("#brush-count-val").textContent = `${count} 个`;
  const qbitBanner = $("#qbit-connection-banner");
  if (qbitBanner) {
    const hasError = sites.some((site) => String(site.qbit_connection_error || "").trim());
    qbitBanner.textContent = hasError ? "qBittorrent 连接失败，详情请查看通知中心。" : "";
    qbitBanner.hidden = !hasError;
  }
  const configBanner = $("#brush-config-banner");
  if (configBanner) {
    const missing = sites.filter((site) => site.enabled && site.missing_required_configuration?.length)
      .map((site) => `${site.site_name}：${site.missing_required_configuration.join("、")}`);
    configBanner.textContent = missing.length ? `刷流尚未就绪，请先配置：${missing.join("；")}` : "";
    configBanner.hidden = !missing.length;
  }
  const list = $("#brush-site-list");
  if (list) {
    const signature = JSON.stringify(sites.map((site) => [site.site_id, site.site_name]));
    if (list.dataset.signature !== signature) {
      const focused = list.contains(document.activeElement) ? document.activeElement : null;
      const toggleId = focused?.dataset.brushSiteToggle;
      const candidateId = focused?.dataset.brushCandidateSite;
      const summaryId = focused?.dataset.brushSiteSummary;
      for (const card of list.querySelectorAll("[data-brush-site-card]")) {
        state.brushSiteExpanded.set(card.dataset.brushSiteCard, card.open);
      }
      list.innerHTML = sites.map(siteCard).join("");
      list.dataset.signature = signature;
      if (toggleId || candidateId || summaryId) [...list.querySelectorAll("button, summary")]
        .find((button) => toggleId ? button.dataset.brushSiteToggle === toggleId
          : candidateId ? button.dataset.brushCandidateSite === candidateId
            : button.dataset.brushSiteSummary === summaryId)?.focus();
    }
    for (const card of list.querySelectorAll("[data-brush-site-card]")) {
      const site = sites.find((item) => item.site_id === card.dataset.brushSiteCard);
      const progress = Math.max(0, Math.min(100, Number(site.progress_percent) || 0));
      const detail = !site.running && site.last_message ? `；${site.last_message}` : "";
      card.querySelector("[data-site-detail-status]").textContent = `${brushStatusText(site)}${detail}`;
      card.querySelector("[data-site-task-count]").textContent = `已追踪 ${Number(site.tracked_count) || 0} 个任务`;
      const label = card.querySelector("[data-site-progress-label]");
      const current = site.current_candidate;
      const candidate = current?.result === "checking" && site.previous_candidate ? site.previous_candidate : current;
      if (site.running && site.progress_activity === "cycle" && candidate && progress < 99) {
        const retry = Number(current?.retry_count) > 0
          ? ` · 重试 ${Number(current.retry_count)}/${Number(current.retry_total) || 3}` : "";
        const display = candidate.result === "failed"
          ? { ...candidate, reason: "处理失败，详情请查看通知中心或候选列表" } : candidate;
        label.innerHTML = `<span class="brush-candidate-name">RSS 候选 ${Number(current.position)}/${Number(current.total)}${escapeHtml(retry)} · ${candidate !== current ? "上一项：" : ""}${escapeHtml(candidate.name)}</span>${renderCandidateJudgment(display, { includeStatus: true })}`;
      } else label.textContent = site.progress_label || "等待刷流";
      card.querySelector("[data-site-progress-percent]").textContent = `${Math.round(progress)}%`;
      card.querySelector("[data-site-progress-bar]").style.width = `${progress}%`;
      card.querySelector("[data-site-progress-track]").setAttribute("aria-valuenow", String(Math.round(progress)));
      const pending = state.brushSiteTogglePending.get(site.site_id);
      if ((pending === "start" && site.enabled) || (pending === "stop" && !site.enabled)) {
        state.brushSiteTogglePending.delete(site.site_id);
      }
    }
  }
  renderBrushSiteTabs();
  refreshTaskGroup("brush");
  renderBrushSiteMetrics();
  renderBrushCountdown();
  renderBrushDetailsToggle();
  renderBrushToggles();
  renderBrushCandidateDialog();
}

export function renderBrushToggles() {
  const sites = brushSites();
  const top = $("#toggle-brush");
  if (top) {
    renderServiceToggle(top, "刷流", Boolean(state.brushGlobalEnabled), false, state.brushGlobalTogglePending);
    top.disabled ||= state.brushGlobalEnabled === undefined || state.brushSiteTogglePending.size > 0;
    top.setAttribute("aria-label", `${top.textContent}（所有站点）`);
  }
  for (const button of document.querySelectorAll("#brush-site-list [data-brush-site-toggle]")) {
    const site = sites.find((item) => item.site_id === button.dataset.brushSiteToggle);
    if (!site) continue;
    renderServiceToggle(button, "刷流", Boolean(site.enabled), Boolean(site.running), state.brushSiteTogglePending.get(site.site_id));
    button.disabled ||= site.enabled === undefined || Boolean(state.brushGlobalTogglePending);
    button.setAttribute("aria-label", `${site.site_name}：${button.textContent}`);
  }
}

export function brushNextRunText(site, elapsed) {
  if (site.enabled === undefined) return "—";
  if (cooldownRemaining(site, elapsed) > 0) return cooldownText(site, elapsed);
  if (!site.enabled) return "已停止";
  if (site.next_run_in_seconds === null || site.next_run_in_seconds === undefined
      || !Number.isFinite(Number(site.next_run_in_seconds))) {
    if (site.running && site.progress_activity === "cycle") return "本轮完成后开始计时";
    return site.scheduler_ready ? "即将开始" : "等待配置";
  }
  const remaining = Math.max(0, Math.ceil(Number(site.next_run_in_seconds) - elapsed));
  if (!remaining) return "即将开始";
  const hours = Math.floor(remaining / 3600);
  const minutes = Math.floor((remaining % 3600) / 60);
  const seconds = remaining % 60;
  return hours > 0 ? `${hours}小时${minutes}分${seconds}秒`
    : minutes > 0 ? `${minutes}分${seconds}秒` : `${seconds}秒`;
}

export function renderBrushCountdown() {
  renderBrushEta();
  const elapsed = Math.floor((Date.now() - state.brushSitesReceivedAt) / 1000);
  renderCooldownBanner(elapsed);
  for (const card of document.querySelectorAll("[data-brush-site-card]")) {
    const site = brushSites().find((item) => item.site_id === card.dataset.brushSiteCard);
    if (!site) continue;
    card.querySelector("[data-site-next-run]").textContent = brushNextRunText(site, elapsed);
    card.querySelector("[data-site-status]").textContent = brushSummaryStatus(site, elapsed);
    card.querySelector("[data-site-last-run]").textContent = brushLastRunText(site);
    card.dataset.activity = cooldownRemaining(site, elapsed) > 0 ? "cooldown" : site.running ? "running" : !site.enabled ? "stopped" : "waiting";
  }
}

function brushRunningProgress(site, elapsed) {
  const progress = Math.round(Math.max(0, Math.min(100, Number(site.progress_percent) || 0)));
  const seconds = site.cycle_eta_seconds == null ? NaN : Number(site.cycle_eta_seconds);
  const remaining = Math.max(0, seconds - elapsed);
  const estimate = !Number.isFinite(seconds) ? "预计时间待估算"
    : remaining < 60 ? "预计不足1分钟" : `预计${Math.ceil(remaining / 60)}分钟`;
  return `正在刷流（${progress}% / ${estimate}）`;
}

export function brushSummaryStatus(site, elapsed = 0) {
  if (site.enabled === undefined) return "正在读取状态…";
  if (cooldownRemaining(site, elapsed) > 0) return cooldownText(site, elapsed);
  if (site.running) return !site.enabled ? "正在停止刷流"
    : site.progress_activity === "retention" ? "正在保种检查" : brushRunningProgress(site, elapsed);
  if (!site.enabled) return site.deleted ? "已删除 · 已停用" : "已停用";
  if (!site.scheduler_ready) return "等待配置";
  if (site.next_run_in_seconds == null || !Number.isFinite(Number(site.next_run_in_seconds))) return "等待刷流（即将开始）";
  const seconds = Math.max(0, Math.ceil(Number(site.next_run_in_seconds) - elapsed));
  return seconds ? `等待刷流（${seconds}秒后）` : "等待刷流（即将开始）";
}

export function brushLastRunText(site, now = Date.now()) {
  const timestamp = site.last_cycle_finished || site.last_cycle_started;
  if (!timestamp) return "尚未刷流";
  const date = new Date(timestamp).getTime();
  if (!Number.isFinite(date)) return "尚未刷流";
  const seconds = Math.max(0, Math.floor((now - date) / 1000));
  const age = seconds < 60 ? `${seconds}秒` : seconds < 3600 ? `${Math.floor(seconds / 60)}分钟`
    : seconds < 86400 ? `${Math.floor(seconds / 3600)}小时` : `${Math.floor(seconds / 86400)}天`;
  const firstCycleRunning = !site.last_cycle_finished && (site.cycle_running ?? (site.running && site.progress_activity === "cycle"));
  return `${firstCycleRunning ? "本轮开始" : "上次刷流"}：${age}前`;
}

function saveBrushExpansion() {
  try { window.localStorage.setItem("brush-site-expanded", JSON.stringify([...state.brushSiteExpanded])); }
  catch (_error) { /* Expanding a site remains usable without browser storage. */ }
}

export function renderBrushDetailsToggle() {
  const expanded = [...document.querySelectorAll("[data-brush-site-card]")].some((card) => card.open);
  const button = $("#brush-details-toggle");
  button?.setAttribute("aria-expanded", String(expanded));
  button?.setAttribute("aria-label", `刷流服务：${expanded ? "收起" : "展开"}所有站点详情`);
  const metrics = $("#brush-total-metrics");
  if (metrics) metrics.hidden = false;
}

export function toggleBrushDetails() {
  const cards = [...document.querySelectorAll("[data-brush-site-card]")];
  const expand = !cards.some((card) => card.open);
  for (const card of cards) {
    card.open = expand;
    state.brushSiteExpanded.set(card.dataset.brushSiteCard, expand);
  }
  saveBrushExpansion();
  renderBrushDetailsToggle();
}

export function bindBrushDashboard() {
  try {
    const saved = JSON.parse(window.localStorage.getItem("brush-site-expanded") || "[]");
    if (Array.isArray(saved)) state.brushSiteExpanded = new Map(saved.filter((entry) => (
      Array.isArray(entry) && typeof entry[0] === "string" && typeof entry[1] === "boolean"
    )));
  } catch (_error) { /* Start with compact site rows when storage is unavailable. */ }
  $("#brush-details-toggle").addEventListener("click", toggleBrushDetails);
  $("#brush-site-list").addEventListener("toggle", (event) => {
    const card = event.target;
    if (!card.matches("[data-brush-site-card]")) return;
    state.brushSiteExpanded.set(card.dataset.brushSiteCard, card.open);
    saveBrushExpansion();
    renderBrushDetailsToggle();
  }, true);
}

export function renderBrushEta() {
  const elapsed = Math.floor((Date.now() - state.brushSitesReceivedAt) / 1000);
  for (const card of document.querySelectorAll("[data-brush-site-card]")) {
    const site = brushSites().find((item) => item.site_id === card.dataset.brushSiteCard);
    if (!site) continue;
    const eta = Number(site.cycle_eta_seconds);
    card.querySelector("[data-site-cycle-eta]").textContent = site.running && site.progress_activity === "cycle"
      && site.cycle_eta_seconds !== null && site.cycle_eta_seconds !== undefined && Number.isFinite(eta)
      ? formatDuration(Math.max(0, eta - elapsed)) : "—";
  }
}

export function renderBrushCandidateDialog() {
  const site = brushSites().find((item) => item.site_id === state.brushCandidateSiteId);
  state.brushCycleReport = site?.cycle_report ? { ...site.cycle_report, site_id: site.site_id } : null;
  const report = state.brushCycleReport;
  const position = $("#brush-candidate-position");
  if (position) position.textContent = `${site?.site_name || "站点"} · ${report?.run_id ? `刷流周期 #${report.run_id}` : "RSS 候选筛选"}`;
  const dialog = $("#brush-candidate-dialog");
  if (dialog && (dialog.open || dialog.hasAttribute("open"))) renderCycleReport($("#brush-cycle-report"), report, {
    liveTasks: Object.values(state.taskItems).flat(), liveTasksAt: state.tasksReadAt,
  });
}

export function openBrushCandidateDialog(siteId = state.brushTaskSiteId) {
  state.brushCandidateSiteId = siteId;
  openDialog($("#brush-candidate-dialog"));
  renderBrushCandidateDialog();
  loadTasks();
}

export function closeBrushCandidateDialog() {
  closeDialog($("#brush-candidate-dialog"));
}

export async function toggleAllBrush() {
  if (state.brushGlobalEnabled === undefined || state.brushGlobalTogglePending || state.brushSiteTogglePending.size) return;
  const action = state.brushGlobalEnabled ? "stop" : "start";
  state.brushGlobalTogglePending = action;
  state.brushControlVersion += 1;
  renderBrushToggles();
  try {
    const data = await requestJson(`/api/brush/${action}`, { method: "POST", body: "{}" });
    if (typeof data.enabled === "boolean") state.brushGlobalEnabled = data.enabled;
    showToast(data.message || (action === "start" ? "已开始所有站点刷流" : "已停止所有站点刷流"));
  } catch (error) {
    notifyErrorToast(error);
  } finally {
    await loadBrushStatus({ force: true });
    state.brushGlobalTogglePending = "";
    renderBrushToggles();
  }
}

export async function toggleBrush(siteId) {
  if (state.brushGlobalTogglePending) return;
  const site = brushSites().find((item) => item.site_id === siteId);
  if (!site || site.enabled === undefined) return;
  const action = nextServiceToggleAction(site.enabled, site.running, state.brushSiteTogglePending.get(siteId));
  if (!action) return;
  state.brushSiteTogglePending.set(siteId, action);
  state.brushControlVersion += 1;
  renderBrushToggles();
  try {
    const data = await requestJson(`/api/brush/${action}`, {
      method: "POST", body: JSON.stringify({ site_id: siteId }),
    });
    if (typeof data.enabled === "boolean") site.enabled = data.enabled;
    if (typeof data.running === "boolean") site.running = data.running;
    showToast(`${site.site_name}：${data.message || (action === "start" ? "刷流已开始" : "刷流已停止")}`);
  } catch (error) {
    notifyErrorToast(error);
  } finally {
    await loadBrushStatus({ force: true });
    state.brushSiteTogglePending.delete(siteId);
    renderBrushToggles();
  }
}

export async function migrateBrushCategory() {
  const category = $("#brush-settings-form").elements.namedItem("brush_category").value.trim();
  if (!category) {
    setTestResult("brush-settings-status", "请先填写刷流分类", false);
    return;
  }
  setTestResult("brush-settings-status", "正在迁移…");
  try {
    const data = await requestJson("/api/brush/migrate-category", {
      method: "POST",
      body: JSON.stringify({ category }),
    });
    setTestResult("brush-settings-status", data.message, true);
    await loadTasks();
  } catch (error) {
    setTestResult("brush-settings-status", errorText(error), false);
  }
}
