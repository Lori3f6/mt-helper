import { requestJson } from "./api.js";
import { nextServiceToggleAction, renderServiceToggle } from "./controls.js";
import { $, showToast } from "./dom.js";
import { discountTag, escapeHtml, formatBytes, formatMagicCount, formatSeedingWeeks, magicNumber } from "./format.js";
import { errorText, notifyErrorToast } from "./messages.js";
import { state } from "./state.js";

export function magicStateLabel(value) {
  return {
    FILLING: "补足中",
    HOLD: "已达到目标",
    WAIT_SITE: "等待网站更新",
    EXCESS_PENDING: "等待确认超量",
    OBSERVE: "仅观察",
  }[value] || value || "未知";
}

export function magicCandidateStatus(candidate) {
  if (candidate.failure_reason) return `失败：${candidate.failure_reason}`;
  if (candidate.cooldown_active) return `冷却至 ${candidate.cooldown_until || "—"}`;
  return "已计算";
}

export function renderMagicCandidates(candidates) {
  state.magicCandidateItems = Array.isArray(candidates) ? candidates.slice() : [];
  renderMagicCandidatePage();
}

export function renderMagicCandidatePage() {
  const body = $("#magic-candidates-body");
  const count = $("#magic-candidate-count");
  if (!body) return;
  const ordered = TaskSort.sortCandidates(
    state.magicCandidateItems,
    state.taskSort["magic-candidates"],
  );
  const pageSize = state.magicCandidatePageSize;
  state.magicCandidatePages = ordered.length ? Math.ceil(ordered.length / pageSize) : 0;
  state.magicCandidatePage = state.magicCandidatePages
    ? Math.min(Math.max(1, state.magicCandidatePage), state.magicCandidatePages)
    : 1;
  const start = (state.magicCandidatePage - 1) * pageSize;
  const items = ordered.slice(start, start + pageSize);
  if (count) count.textContent = `可用候选 ${ordered.length} 个`;
  const pageLabel = $("#magic-candidate-page");
  if (pageLabel) {
    pageLabel.textContent = `第 ${state.magicCandidatePages ? state.magicCandidatePage : 0} / ${state.magicCandidatePages} 页`;
  }
  const previous = $("#magic-candidate-prev");
  const next = $("#magic-candidate-next");
  if (previous) previous.disabled = state.magicCandidatePage <= 1;
  if (next) next.disabled = !state.magicCandidatePages || state.magicCandidatePage >= state.magicCandidatePages;
  if (!items.length) {
    body.innerHTML = '<tr><td colspan="9" class="empty">暂无候选。</td></tr>';
    return;
  }
  body.innerHTML = items.map((candidate) => `<tr>
    <td><div class="task-name">${escapeHtml(candidate.name || candidate.mteam_id)}${discountTag(candidate.discount_display || candidate.discount, Boolean(candidate.discount_expired))}</div><div class="task-meta">ID：${escapeHtml(candidate.mteam_id)}</div></td>
    <td class="magic-candidate-age">${escapeHtml(formatSeedingWeeks(candidate.age_weeks))}<div class="task-meta">发布：${escapeHtml(candidate.created_at || "—")}</div></td>
    <td class="magic-candidate-count">${escapeHtml(formatMagicCount(candidate.seeders))}</td>
    <td class="magic-candidate-count">${escapeHtml(formatMagicCount(candidate.leechers))}</td>
    <td>${escapeHtml(magicNumber(candidate.candidate_a_estimate))}</td>
    <td>${escapeHtml(magicNumber(candidate.density))}</td>
    <td>${escapeHtml(formatBytes(candidate.size_bytes))}</td>
    <td>${escapeHtml(candidate.discount_end_at || "—")}</td>
    <td>${escapeHtml(magicCandidateStatus(candidate))}</td>
  </tr>`).join("");
}

export async function loadMagicStatus() {
  if (state.magicStatusLoading) return;
  state.magicStatusLoading = true;
  try {
    const data = await requestJson("/api/magic/status");
    renderMagicStatus(data);
  } catch (error) {
    const notice = $("#magic-status-notice");
    if (notice) {
      notice.textContent = errorText(error);
      notice.hidden = false;
      notice.classList.add("error");
    }
  } finally {
    state.magicStatusLoading = false;
  }
}

export function renderMagicStatus(data) {
  const status = data.running ? "正在运行" : data.enabled ? "已启用" : "已关闭";
  const stateText = magicStateLabel(data.controller_state);
  const detail = data.last_message ? `；${data.last_message}` : "";
  $("#magic-status-text").textContent = `${status}，${stateText}${detail}`;
  const snapshot = data.snapshot || {};
  $("#magic-remote-final").textContent = magicNumber(snapshot.site_final_bs);
  $("#magic-local-final").textContent = magicNumber(snapshot.local_final_bs);
  $("#magic-final-delta").textContent = magicNumber(snapshot.final_delta);
  $("#magic-formula-b").textContent = magicNumber(snapshot.formula_b);
  $("#magic-count-b").textContent = magicNumber(snapshot.count_b);
  $("#magic-site-a").textContent = magicNumber(snapshot.site_a);
  $("#magic-local-a").textContent = magicNumber(snapshot.local_a);
  $("#magic-target-a").textContent = magicNumber(snapshot.target_a_estimate);
  $("#magic-a-gap").textContent = magicNumber(snapshot.a_gap_estimate);
  $("#magic-site-count").textContent = snapshot.site_count === null || snapshot.site_count === undefined ? "—" : String(snapshot.site_count);
  $("#magic-task-count").textContent = String(data.tracked_count || 0);
  $("#magic-snapshot-meta").textContent = snapshot.fetched_at
    ? `最近网站快照：${snapshot.fetched_at}；每 ${data.site_interval_seconds || 300} 秒读取一次；本地有效任务 ${snapshot.local_valid_count || 0} 个`
    : "尚未读取网站快照。";
  const replacement = data.replacement || {};
  const replacementSummary = $("#magic-replacement-summary");
  if (replacementSummary) replacementSummary.hidden = false;
  $("#magic-replacement-reserve").textContent = replacement.enabled
    ? (replacement.budget?.reserve_display || "—")
    : "未启用";
  $("#magic-replacement-capacity").textContent = replacement.enabled
    ? (replacement.budget?.replacement_capacity_display || "—")
    : "未启用";
  $("#magic-replacement-pending").textContent = String((replacement.pending || []).length);
  renderMagicCandidates(data.candidates);
  const notice = $("#magic-status-notice");
  if (data.last_error) {
    notice.textContent = errorText({
      message: data.last_error,
      errorAt: data.last_error_at,
      traceId: data.last_trace_id,
      errorType: data.last_error_type,
      traceback: data.last_traceback,
    });
    notice.hidden = false;
    notice.classList.add("error");
  } else {
    notice.textContent = "";
    notice.hidden = true;
    notice.classList.remove("error");
  }
  state.magicStatusEnabled = Boolean(data.enabled);
  state.magicStatusRunning = Boolean(data.running);
  if ((state.magicTogglePending === "start" && state.magicStatusEnabled)
    || (state.magicTogglePending === "stop" && !state.magicStatusEnabled)) {
    state.magicTogglePending = "";
  }
  renderServiceToggle(
    $("#toggle-magic"),
    "刷魔",
    state.magicStatusEnabled,
    state.magicStatusRunning,
    state.magicTogglePending,
  );
  const refreshButton = $("#refresh-magic");
  if (refreshButton) refreshButton.disabled = data.running;
}

export async function toggleMagic() {
  const action = nextServiceToggleAction(
    state.magicStatusEnabled,
    state.magicStatusRunning,
    state.magicTogglePending,
  );
  if (!action) return;
  const shouldEnable = action === "start";
  state.magicTogglePending = action;
  renderServiceToggle(
    $("#toggle-magic"),
    "刷魔",
    state.magicStatusEnabled,
    state.magicStatusRunning,
    state.magicTogglePending,
  );
  let actionAccepted = false;
  try {
    const endpoint = shouldEnable ? "/api/magic/start" : "/api/magic/stop";
    const data = await requestJson(endpoint, { method: "POST", body: "{}" });
    actionAccepted = typeof data.enabled === "boolean";
    if (typeof data.enabled === "boolean") state.magicStatusEnabled = data.enabled;
    if (typeof data.running === "boolean") state.magicStatusRunning = data.running;
    if (actionAccepted) renderMagicStatus(data);
    showToast(data.message || (shouldEnable ? "刷魔已开始" : "刷魔已停止"));
  } catch (error) {
    notifyErrorToast(error);
  } finally {
    state.magicTogglePending = "";
    renderServiceToggle(
      $("#toggle-magic"),
      "刷魔",
      state.magicStatusEnabled,
      state.magicStatusRunning,
      state.magicTogglePending,
    );
    if (!actionAccepted) await loadMagicStatus();
  }
}

export async function refreshMagic() {
  const button = $("#refresh-magic");
  if (button) button.disabled = true;
  try {
    const data = await requestJson("/api/magic/refresh", { method: "POST", body: "{}" });
    showToast(data.message || "刷魔数据已刷新");
    await loadMagicStatus();
  } catch (error) {
    notifyErrorToast(error);
  } finally {
    if (button) button.disabled = false;
  }
}
