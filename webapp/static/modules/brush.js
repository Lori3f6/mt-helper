import { requestJson } from "./api.js";
import { brushSites, ensureBrushTaskSite, renderBrushSiteMetrics } from "./brush-sites.js";
import { nextServiceToggleAction, renderServiceToggle } from "./controls.js";
import { renderCandidateJudgment, renderCycleReport } from "./cycle-report.js";
import { closeDialog, openDialog } from "./dialogs.js";
import { $, setTestResult, showToast } from "./dom.js";
import { escapeHtml, formatDuration } from "./format.js";
import { errorText, notifyErrorToast } from "./messages.js";
import { state } from "./state.js";
import { loadTasks, refreshTaskGroup, renderBrushSiteTabs } from "./tasks.js";

export async function loadBrushStatus() {
  if (state.brushStatusLoading) return;
  state.brushStatusLoading = true;
  try {
    renderBrushStatus(await requestJson("/api/brush/status"));
  } catch (_error) {
    $("#brush-status-text").textContent = "状态读取失败，请查看通知中心。";
  } finally {
    state.brushStatusLoading = false;
  }
}

export function brushStatusText(site) {
  if (site.enabled === undefined) return "正在读取状态…";
  if (site.running) return !site.enabled ? "正在停止"
    : site.progress_activity === "retention" ? "正在保种检查" : "正在刷流";
  if (site.last_error) return "上轮刷流失败，详情请查看通知中心";
  if (!site.enabled) return "已关闭";
  return site.scheduler_ready ? "已启用，等待下一轮" : "已启用，等待配置";
}

function siteCard(site) {
  const id = escapeHtml(site.site_id);
  const name = escapeHtml(site.site_name);
  return `<section class="brush-site-card" data-brush-site-card="${id}" aria-label="${name} 刷流服务">
    <div class="brush-site-heading">
      <div><strong class="brush-site-name">${name}</strong><span class="task-meta" data-site-status></span></div>
      <button class="button small service-toggle" type="button" data-brush-site-toggle="${id}">开始刷流</button>
    </div>
    <button class="brush-cycle-progress brush-candidate-trigger" type="button" data-brush-candidate-site="${id}" aria-label="查看 ${name} 本轮 RSS 候选" aria-haspopup="dialog" aria-controls="brush-candidate-dialog">
      <span class="brush-cycle-progress-header"><span data-site-progress-label>等待读取进度…</span><span data-site-progress-percent>0%</span></span>
      <span class="brush-progress-track" data-site-progress-track role="progressbar" aria-label="${name} 刷流进度" aria-valuemin="0" aria-valuemax="100" aria-valuenow="0"><span data-site-progress-bar></span></span>
      <span class="brush-cycle-next"><span>本次刷流预计剩余</span><strong data-site-cycle-eta>—</strong></span>
      <span class="brush-cycle-next"><span>距离下次刷流</span><strong data-site-next-run>—</strong></span>
    </button>
    <p class="task-meta" data-site-task-count>已追踪 0 个任务</p>
    <div class="status-metrics-grid">
      <div><span>磁盘占用</span><strong data-site-disk>—</strong></div>
      <div><span>实时带宽</span><strong data-site-speed>—</strong></div>
    </div>
  </section>`;
}

export function renderBrushStatus(data) {
  state.brushSites = Array.isArray(data.sites) ? data.sites : [{
    ...data, site_id: data.site_id || "mteam-default", site_name: data.site_name || "M-Team",
  }];
  state.brushSitesReceivedAt = Date.now();
  state.brushGlobalEnabled = typeof data.global_enabled === "boolean"
    ? data.global_enabled : state.brushSites.some((site) => site.enabled);
  ensureBrushTaskSite();
  const sites = brushSites();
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
    const missing = sites.filter((site) => site.missing_required_configuration?.length)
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
      list.innerHTML = sites.map(siteCard).join("");
      list.dataset.signature = signature;
      if (toggleId || candidateId) [...list.querySelectorAll("button")]
        .find((button) => toggleId ? button.dataset.brushSiteToggle === toggleId
          : button.dataset.brushCandidateSite === candidateId)?.focus();
    }
    for (const card of list.querySelectorAll("[data-brush-site-card]")) {
      const site = sites.find((item) => item.site_id === card.dataset.brushSiteCard);
      const progress = Math.max(0, Math.min(100, Number(site.progress_percent) || 0));
      const detail = !site.running && site.last_message ? `；${site.last_message}` : "";
      card.querySelector("[data-site-status]").textContent = `${brushStatusText(site)}${detail}`;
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
  renderBrushToggles();
  renderBrushCandidateDialog();
}

export function renderBrushToggles() {
  const sites = brushSites();
  const top = $("#toggle-brush");
  if (top) {
    renderServiceToggle(top, "刷流", Boolean(state.brushGlobalEnabled), false, state.brushGlobalTogglePending);
    top.disabled ||= state.brushGlobalEnabled === undefined;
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
  for (const card of document.querySelectorAll("[data-brush-site-card]")) {
    const site = brushSites().find((item) => item.site_id === card.dataset.brushSiteCard);
    if (site) card.querySelector("[data-site-next-run]").textContent = brushNextRunText(site, elapsed);
  }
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
  if (state.brushGlobalEnabled === undefined || state.brushGlobalTogglePending) return;
  const action = state.brushGlobalEnabled ? "stop" : "start";
  state.brushGlobalTogglePending = action;
  renderBrushToggles();
  try {
    const data = await requestJson(`/api/brush/${action}`, { method: "POST", body: "{}" });
    if (typeof data.enabled === "boolean") state.brushGlobalEnabled = data.enabled;
    showToast(data.message || (action === "start" ? "已开始所有站点刷流" : "已停止所有站点刷流"));
  } catch (error) {
    notifyErrorToast(error);
  } finally {
    state.brushGlobalTogglePending = "";
    await loadBrushStatus();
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
    state.brushSiteTogglePending.delete(siteId);
    renderBrushToggles();
    await loadBrushStatus();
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
