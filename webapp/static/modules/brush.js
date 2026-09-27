import { requestJson } from "./api.js";
import { nextServiceToggleAction, renderServiceToggle } from "./controls.js";
import { $, setTestResult, showToast } from "./dom.js";
import { formatDuration } from "./format.js";
import { errorText, notifyErrorToast } from "./messages.js";
import { state } from "./state.js";
import { loadTasks } from "./tasks.js";

export async function loadBrushStatus() {
  if (state.brushStatusLoading) return;
  state.brushStatusLoading = true;
  try {
    const data = await requestJson("/api/brush/status");
    renderBrushStatus(data);
  } catch (error) {
    $("#brush-status-text").textContent = "状态读取失败，请查看通知中心。";
  } finally {
    state.brushStatusLoading = false;
  }
}

export function renderBrushStatus(data) {
  const qbitError = String(data.qbit_connection_error || "").trim();
  const qbitBanner = $("#qbit-connection-banner");
  if (qbitBanner) {
    qbitBanner.textContent = qbitError ? "qBittorrent 连接失败，详情请查看通知中心。" : "";
    qbitBanner.hidden = !qbitError;
  }
  const missingConfiguration = Array.isArray(data.missing_required_configuration)
    ? data.missing_required_configuration
    : [];
  const configBanner = $("#brush-config-banner");
  if (configBanner) {
    configBanner.textContent = missingConfiguration.length
      ? `刷流尚未就绪，请先配置：${missingConfiguration.join("、")}`
      : "";
    configBanner.hidden = !missingConfiguration.length;
  }
  let status;
  if (data.running) {
    status = !data.enabled ? "正在停止" : data.progress_activity === "retention" ? "正在保种检查" : "正在刷流";
  } else if (data.last_error) {
    status = "上轮刷流失败，详情请查看通知中心";
  } else if (!data.enabled) {
    status = "已关闭";
  } else {
    status = data.scheduler_ready ? "已启用，等待下一轮" : "已启用，等待配置";
  }
  let detail = !data.running && data.last_message ? `；${data.last_message}` : "";
  $("#brush-status-text").textContent = `${status}${detail}`;
  $("#brush-count").textContent = `已追踪 ${data.tracked_count || 0} 个任务`;
  if ($("#brush-count-val")) $("#brush-count-val").textContent = `${data.tracked_count || 0} 个`;
  const progress = Math.max(0, Math.min(100, Number(data.progress_percent) || 0));
  const progressTrack = $("#brush-progress-track");
  const progressBar = $("#brush-progress-bar");
  $("#brush-progress-label").textContent = data.progress_label || "等待刷流";
  $("#brush-progress-percent").textContent = `${Math.round(progress)}%`;
  progressBar.style.width = `${progress}%`;
  progressTrack.setAttribute("aria-valuenow", String(Math.round(progress)));

  const cycleEta = Number(data.cycle_eta_seconds);
  state.brushCycleEtaSeconds = data.running
    && data.progress_activity === "cycle"
    && data.cycle_eta_seconds !== null
    && data.cycle_eta_seconds !== undefined
    && Number.isFinite(cycleEta)
    ? Math.max(0, cycleEta)
    : null;
  state.brushCycleEtaReceivedAt = Date.now();
  const currentCandidate = data.current_candidate && typeof data.current_candidate === "object"
    ? data.current_candidate
    : null;
  const previousCandidate = data.previous_candidate && typeof data.previous_candidate === "object"
    ? data.previous_candidate
    : null;
  state.currentBrushCandidate = currentCandidate?.result === "checking"
    ? previousCandidate || currentCandidate
    : currentCandidate || previousCandidate;
  renderBrushCandidateDialog();

  state.brushNextRunSeconds = data.next_run_in_seconds !== null
    && data.next_run_in_seconds !== undefined
    && Number.isFinite(Number(data.next_run_in_seconds))
    ? Math.max(0, Number(data.next_run_in_seconds))
    : null;
  state.brushNextRunReceivedAt = Date.now();
  state.brushStatusEnabled = Boolean(data.enabled);
  state.brushStatusRunning = Boolean(data.running);
  if ((state.brushTogglePending === "start" && state.brushStatusEnabled)
    || (state.brushTogglePending === "stop" && !state.brushStatusEnabled)) {
    state.brushTogglePending = "";
  }
  state.brushSchedulerReady = Boolean(data.scheduler_ready);
  state.brushProgressActivity = data.progress_activity || "idle";
  renderBrushCountdown();
  renderServiceToggle(
    $("#toggle-brush"),
    "刷流",
    state.brushStatusEnabled,
    state.brushStatusRunning,
    state.brushTogglePending,
  );
}

export function renderBrushCountdown() {
  renderBrushEta();
  const output = $("#brush-next-run");
  if (!output) return;
  if (state.brushNextRunSeconds === null) {
    if (!state.brushStatusEnabled) {
      output.textContent = "已停止";
    } else if (state.brushStatusRunning && state.brushProgressActivity === "cycle") {
      output.textContent = "本轮完成后开始计时";
    } else if (state.brushSchedulerReady) {
      output.textContent = "即将开始";
    } else {
      output.textContent = "等待配置";
    }
    return;
  }

  const elapsed = Math.floor((Date.now() - state.brushNextRunReceivedAt) / 1000);
  const remaining = Math.max(0, Math.ceil(state.brushNextRunSeconds - elapsed));
  if (remaining <= 0) {
    output.textContent = "即将开始";
    return;
  }
  const hours = Math.floor(remaining / 3600);
  const minutes = Math.floor((remaining % 3600) / 60);
  const seconds = remaining % 60;
  output.textContent = hours > 0
    ? `${hours}小时${minutes}分${seconds}秒`
    : minutes > 0 ? `${minutes}分${seconds}秒` : `${seconds}秒`;
}

export function renderBrushEta() {
  const output = $("#brush-cycle-eta");
  if (!output) return;
  if (state.brushCycleEtaSeconds === null) {
    output.textContent = "—";
    return;
  }
  const elapsed = Math.floor((Date.now() - state.brushCycleEtaReceivedAt) / 1000);
  output.textContent = formatDuration(state.brushCycleEtaSeconds - elapsed);
}

export function renderBrushCandidateDialog() {
  const candidate = state.currentBrushCandidate;
  if (!candidate) {
    $("#brush-candidate-position").textContent = "候选筛选";
    $("#brush-candidate-name").textContent = "尚未开始候选筛选";
    $("#brush-candidate-result").textContent = "等待筛选";
    $("#brush-candidate-reason").textContent = "刷流运行后，这里会显示当前或最近一个候选的判定原因。";
    $("#brush-candidate-retry-row").hidden = true;
    return;
  }
  const position = Number(candidate.position);
  const total = Number(candidate.total);
  $("#brush-candidate-position").textContent = Number.isFinite(position) && Number.isFinite(total)
    ? `候选筛选 ${position}/${total}`
    : "候选筛选";
  const torrentId = String(candidate.torrent_id || "").trim();
  $("#brush-candidate-name").textContent = torrentId
    ? `${candidate.name || "未知名称"}（ID ${torrentId}）`
    : candidate.name || "未知名称";
  const resultLabels = {
    checking: "正在检查",
    qualified: "符合条件",
    not_qualified: "不符合条件",
    failed: "获取失败，已跳过",
  };
  const result = String(candidate.result || "checking");
  $("#brush-candidate-result").textContent = resultLabels[result] || "正在检查";
  $("#brush-candidate-result").className = `candidate-result ${result}`;
  $("#brush-candidate-reason").textContent = candidate.reason || "正在判定候选条件。";
  const retryCount = Math.max(0, Number(candidate.retry_count) || 0);
  const retryTotal = Math.max(0, Number(candidate.retry_total) || 0);
  $("#brush-candidate-retry-row").hidden = retryCount <= 0;
  $("#brush-candidate-retry").textContent = retryCount > 0 ? `${retryCount}/${retryTotal}` : "—";
}

export function openBrushCandidateDialog() {
  renderBrushCandidateDialog();
  const dialog = $("#brush-candidate-dialog");
  if (typeof dialog.showModal === "function") dialog.showModal();
  else dialog.setAttribute("open", "");
}

export function closeBrushCandidateDialog() {
  const dialog = $("#brush-candidate-dialog");
  if (typeof dialog.close === "function") dialog.close();
  else dialog.removeAttribute("open");
}

export async function toggleBrush() {
  const action = nextServiceToggleAction(
    state.brushStatusEnabled,
    state.brushStatusRunning,
    state.brushTogglePending,
  );
  if (!action) return;
  const shouldEnable = action === "start";
  state.brushTogglePending = action;
  renderServiceToggle(
    $("#toggle-brush"),
    "刷流",
    state.brushStatusEnabled,
    state.brushStatusRunning,
    state.brushTogglePending,
  );
  try {
    const endpoint = shouldEnable ? "/api/brush/start" : "/api/brush/stop";
    const data = await requestJson(endpoint, { method: "POST", body: "{}" });
    if (typeof data.enabled === "boolean") state.brushStatusEnabled = data.enabled;
    if (typeof data.running === "boolean") state.brushStatusRunning = data.running;
    showToast(data.message || (shouldEnable ? "刷流已开始" : "刷流已停止"));
  } catch (error) {
    notifyErrorToast(error);
  } finally {
    state.brushTogglePending = "";
    renderServiceToggle(
      $("#toggle-brush"),
      "刷流",
      state.brushStatusEnabled,
      state.brushStatusRunning,
      state.brushTogglePending,
    );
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
