import { loadMTeamInfo } from "./account.js";
import { requestJson } from "./api.js";
import { brushSites, brushTasksForSite, ensureBrushTaskSite, renderBrushSiteMetrics, taskSiteId } from "./brush-sites.js";
import { renderCycleReport } from "./cycle-report.js";
import { openDialog } from "./dialogs.js";
import { $, showNotice, showToast } from "./dom.js";
import { discountBadge, escapeHtml, formatBytes, formatMagicCount, formatSpeed, scoreText } from "./format.js";
import { errorText, notifyErrorToast } from "./messages.js";
import { updatePagination } from "./pagination.js";
import { TASK_GROUPS, state } from "./state.js";
import { updateSortIndicators } from "./sorting.js";

export function renderBrushSiteTabs() {
  ensureBrushTaskSite();
  const sites = brushSites();
  const tabs = $("#brush-task-site-tabs");
  if (!tabs) return;
  const signature = JSON.stringify(sites.map((site) => [
    site.site_id, site.site_name, brushTasksForSite(site.site_id).length,
  ]));
  if (tabs.dataset.signature !== signature) {
    const focused = tabs.contains(document.activeElement) ? document.activeElement?.dataset.brushTaskSite : null;
    tabs.innerHTML = sites.map((site) => `<button id="brush-task-site-${escapeHtml(encodeURIComponent(site.site_id))}" class="task-tab brush-site-tab" type="button" role="tab" aria-controls="brush-site-task-panel" data-brush-task-site="${escapeHtml(site.site_id)}">${escapeHtml(site.site_name)}<span class="brush-site-tab-count">${brushTasksForSite(site.site_id).length}</span></button>`).join("");
    tabs.dataset.signature = signature;
    if (focused) [...tabs.querySelectorAll("[data-brush-task-site]")]
      .find((tab) => tab.dataset.brushTaskSite === focused)?.focus();
  }
  for (const tab of tabs.querySelectorAll("[data-brush-task-site]")) {
    const selected = tab.dataset.brushTaskSite === state.brushTaskSiteId;
    tab.setAttribute("aria-selected", String(selected));
    tab.tabIndex = selected ? 0 : -1;
    if (selected) $("#brush-site-task-panel")?.setAttribute("aria-labelledby", tab.id);
  }
  const name = $("#brush-task-site-name");
  if (name) name.textContent = sites.find((site) => site.site_id === state.brushTaskSiteId)?.site_name || "站点";
}

export function selectBrushTaskSite(siteId, { focus = false } = {}) {
  if (!brushSites().some((site) => site.site_id === siteId)) return;
  if (siteId !== state.brushTaskSiteId) {
    state.brushTaskViews.set(state.brushTaskSiteId, {
      page: state.brushTaskPage, sort: { ...state.taskSort.brush },
    });
    state.brushTaskSiteId = siteId;
    const view = state.brushTaskViews.get(siteId);
    state.brushTaskPage = view?.page || 1;
    state.taskSort.brush = view?.sort || { key: null, order: null };
    state.selectedBrushHashes.clear();
    try { window.localStorage.setItem("brush-task-site", siteId); } catch (_error) { /* Optional preference. */ }
  }
  renderBrushSiteTabs();
  updateSortIndicators("brush");
  refreshTaskGroup("brush", { forcePeerStats: true });
  if (focus) [...document.querySelectorAll("[data-brush-task-site]")]
    .find((tab) => tab.dataset.brushTaskSite === siteId)?.focus();
}

const REANNOUNCE_COOLDOWN_MS = 30_000;
const REANNOUNCE_INFO_REFRESH_MS = 15_000;
const REANNOUNCE_COOLDOWN_WARNING = "高频率 reannounce 可能导致账号被限制，请等待冷却结束。";

function reannounceTimer(hash) {
  const key = String(hash || "").toLowerCase();
  if (!state.reannounceTimers.has(key)) {
    state.reannounceTimers.set(key, {
      suggestedSeconds: null,
      trackerDueAt: 0,
      trackerDurationSeconds: 0,
      lastFetchedAt: 0,
      stale: true,
      loading: false,
      pending: false,
      cooldownUntil: 0,
      cooldownStartedAt: 0,
    });
  }
  return state.reannounceTimers.get(key);
}

function reannounceProgress(timer, now = Date.now()) {
  if (timer.stale && timer.cooldownUntil > now) {
    return Math.max(0, Math.min(100, ((now - timer.cooldownStartedAt) / REANNOUNCE_COOLDOWN_MS) * 100));
  }
  if (!timer.trackerDurationSeconds) return timer.trackerDueAt && now >= timer.trackerDueAt ? 100 : 0;
  const remaining = Math.max(0, (timer.trackerDueAt - now) / 1000);
  return Math.max(0, Math.min(100, (1 - remaining / timer.trackerDurationSeconds) * 100));
}

function formatReannounceCountdown(seconds) {
  if (!Number.isFinite(seconds)) return "—";
  const remaining = Math.max(0, seconds);
  return remaining < 60 ? `${Math.ceil(remaining)}秒` : `${Math.ceil(remaining / 60)}分`;
}

function reannounceButtonMarkup(task) {
  const hash = String(task.hash || "").toLowerCase();
  const timer = reannounceTimer(hash);
  const cooling = timer.pending || timer.cooldownUntil > Date.now();
  const countdown = timer.suggestedSeconds === null || timer.stale
    ? "—"
    : formatReannounceCountdown(Math.max(0, (timer.trackerDueAt - Date.now()) / 1000));
  const progress = reannounceProgress(timer);
  const tooltip = cooling ? ` title="${REANNOUNCE_COOLDOWN_WARNING}"` : "";
  return `<span class="reannounce-control"${tooltip}><button class="button secondary small reannounce-task${cooling ? " cooling" : ""}" data-hash="${escapeHtml(task.hash)}" style="--reannounce-progress:${progress}%" ${cooling ? "disabled" : ""}><span class="reannounce-task-progress" aria-hidden="true"></span><span class="reannounce-task-label">Reannounce (${countdown})</span></button></span>`;
}

async function refreshReannounceSuggestions(tasks) {
  const now = Date.now();
  const hashes = [...new Set(tasks.map(task => String(task.hash || "").toLowerCase()).filter(Boolean))];
  const requested = hashes.filter(hash => {
    const timer = reannounceTimer(hash);
    return !timer.loading && (timer.stale || now - timer.lastFetchedAt >= REANNOUNCE_INFO_REFRESH_MS);
  });
  if (!requested.length) return;
  requested.forEach(hash => { reannounceTimer(hash).loading = true; });
  updateReannounceButtons();
  try {
    const data = await requestJson("/api/tasks/reannounce-info", {
      method: "POST",
      body: JSON.stringify({ hashes: requested }),
      notifyErrors: false,
    });
    const refreshedAt = Date.now();
    for (const hash of requested) {
      const timer = reannounceTimer(hash);
      const raw = data.reannounce_seconds?.[hash];
      const seconds = raw === null || raw === undefined ? null : Number(raw);
      const valid = Number.isFinite(seconds) && seconds >= 0;
      const previousRemaining = timer.trackerDueAt
        ? Math.max(0, (timer.trackerDueAt - refreshedAt) / 1000)
        : null;
      if (valid) {
        const trackerAnnounced = timer.lastFetchedAt > 0
          && timer.suggestedSeconds !== null
          && previousRemaining !== null
          && seconds > previousRemaining + 3;
        if (trackerAnnounced) {
          timer.cooldownStartedAt = refreshedAt;
          timer.cooldownUntil = Math.max(timer.cooldownUntil, refreshedAt + REANNOUNCE_COOLDOWN_MS);
        }
        if (timer.stale || previousRemaining === null || trackerAnnounced) {
          timer.trackerDurationSeconds = seconds;
        }
        timer.suggestedSeconds = seconds;
        timer.trackerDueAt = refreshedAt + seconds * 1000;
      } else {
        timer.suggestedSeconds = null;
        timer.trackerDueAt = 0;
        timer.trackerDurationSeconds = 0;
      }
      timer.lastFetchedAt = refreshedAt;
      timer.stale = false;
      timer.loading = false;
    }
  } catch (_error) {
    const failedAt = Date.now();
    for (const hash of requested) {
      const timer = reannounceTimer(hash);
      timer.suggestedSeconds = null;
      timer.trackerDueAt = 0;
      timer.trackerDurationSeconds = 0;
      timer.lastFetchedAt = failedAt;
      timer.stale = false;
      timer.loading = false;
    }
  }
  updateReannounceButtons();
}

export function updateReannounceButtons() {
  const now = Date.now();
  document.querySelectorAll(".reannounce-task").forEach(button => {
    const timer = reannounceTimer(button.dataset.hash);
    const cooling = timer.pending || timer.cooldownUntil > now;
    button.disabled = cooling;
    button.classList.toggle("cooling", cooling);
    const wrapper = button.closest(".reannounce-control");
    if (wrapper) wrapper.title = cooling ? REANNOUNCE_COOLDOWN_WARNING : "";
    const label = button.querySelector(".reannounce-task-label");
    if (label) {
      const countdown = timer.suggestedSeconds === null || timer.stale
        ? "—"
        : formatReannounceCountdown((timer.trackerDueAt - now) / 1000);
      label.textContent = `Reannounce (${countdown})`;
    }
    button.style.setProperty("--reannounce-progress", `${reannounceProgress(timer, now)}%`);
  });
}

export function replacementMeta(task) {
  if (!task.replacement_status) return "";
  const statuses = {
    pending_validation: "等待验证",
    completed: "已完成",
    validation_failed: "验证失败",
    old_task_missing: "旧任务已删除",
    new_task_missing: "新任务已删除",
    old_task_changed: "旧任务状态已改变",
  };
  const role = task.replacement_role === "old" ? "旧任务" : "新任务";
  const status = statuses[task.replacement_status] || task.replacement_status;
  const peer = task.replacement_peer_mteam_id
    ? `，关联 ID：${escapeHtml(task.replacement_peer_mteam_id)}`
    : "";
  const reason = task.replacement_failure_reason
    ? `：${escapeHtml(task.replacement_failure_reason)}`
    : "";
  const facts = [];
  const oldA = Number(task.replacement_verified_old_local_a ?? task.replacement_old_local_a);
  const newA = Number(task.replacement_verified_new_local_a ?? task.replacement_new_local_a);
  if (Number.isFinite(oldA) && Number.isFinite(newA)) {
    facts.push(`旧 A ${scoreText(oldA)}，新 A ${scoreText(newA)}`);
  }
  const deltaB = Number(task.replacement_delta_b_formula);
  if (Number.isFinite(deltaB)) facts.push(`公式收益增加 ${scoreText(deltaB)}`);
  const densityGain = Number(task.replacement_density_gain_ratio);
  if (Number.isFinite(densityGain)) facts.push(`空间效率提升 ${(densityGain * 100).toFixed(1)}%`);
  const sizeDelta = Number(task.replacement_size_delta_bytes);
  if (Number.isFinite(sizeDelta)) {
    const sizeText = sizeDelta >= 0 ? `增加 ${formatBytes(sizeDelta)}` : `减少 ${formatBytes(-sizeDelta)}`;
    facts.push(`占用${sizeText}`);
  }
  const validationCount = Number(task.replacement_validation_success_count);
  if (Number.isFinite(validationCount) && validationCount > 0) facts.push(`成功验证 ${validationCount} 次`);
  const details = facts.length
    ? `<div class="task-meta replacement-meta">${facts.map(escapeHtml).join("；")}</div>`
    : "";
  return `<div class="task-meta replacement-meta">替换${role}，${escapeHtml(status)}${peer}${reason}</div>${details}`;
}

export function taskRow(task, table = "brush") {
    const hash = escapeHtml(task.hash);
    const progress = Math.max(0, Math.min(100, Number(task.progress || 0)));
    const isMagic = table === "magic" || task.is_magic === true;
    const stateEmojis = {
      error: "❌", missingFiles: "📂", uploading: "📤", pausedUP: "⏸️", queuedUP: "⏳",
      stalledUP: "🌱", checkingUP: "🔍", forcedUP: "⚡", allocating: "💽", downloading: "⬇️",
      metaDL: "ℹ️", pausedDL: "⏸️", queuedDL: "⏳", stalledDL: "🐢", checkingDL: "🔍",
      forcedDL: "⚡", checkingResumeData: "🔍", moving: "📦", unknown: "❔",
    };
    const plainStateLabel = TaskSort.stateLabel(task.state);
    const stateLabel = table === "brush"
      ? `${stateEmojis[task.state] || "🔹"} ${plainStateLabel}`
      : plainStateLabel;
    const peerStats = state.taskPeerStats.get(String(task.hash || "").toLowerCase());
    const peerCounts = peerStats
      ? `${Math.max(0, Number(peerStats.seeders) || 0)}/${Math.max(0, Number(peerStats.peers) || 0)}`
      : "—/—";
    const peerMeta = `<span class="task-peer-count" title="做种人数 / 下载人数"> (${peerCounts})</span>`;
    const score = isMagic ? task.local_a ?? task.magic_a_estimate : task.score;
    const scoreTitle = isMagic ? "按本地公式估算的单任务 A 贡献" : "与保种清理判定同一套算法，可据此设置最低收益分";
    const trafficCells = table === "brush"
      ? `<td class="task-traffic"><strong><span class="speed-arrow up" aria-hidden="true">↑</span>${escapeHtml(formatSpeed(task.upspeed))}</strong><small>${escapeHtml(formatBytes(task.uploaded))}</small></td>
      <td class="task-traffic"><strong><span class="speed-arrow down" aria-hidden="true">↓</span>${escapeHtml(formatSpeed(task.dlspeed))}</strong><small>${escapeHtml(formatBytes(task.downloaded))}</small></td>`
      : `<td><span class="speed-arrow up" aria-hidden="true">↑</span>${escapeHtml(formatSpeed(task.upspeed))}</td>
      <td><span class="speed-arrow down" aria-hidden="true">↓</span>${escapeHtml(formatSpeed(task.dlspeed))}</td>
      <td>${escapeHtml(formatBytes(task.uploaded))}</td>
      <td>${escapeHtml(formatBytes(task.downloaded))}</td>`;
    const selectionCell = table === "brush"
      ? `<td><input class="table-checkbox brush-task-select" type="checkbox" data-hash="${hash}" aria-label="选择任务 ${escapeHtml(task.name)}" ${state.selectedBrushHashes.has(String(task.hash).toLowerCase()) ? "checked" : ""}></td>`
      : "";
    const reannounceButton = table === "brush"
      ? reannounceButtonMarkup(task)
      : "";
    const progressCells = table === "brush"
      ? `<td class="task-progress"><span class="task-progress-label">${progress.toFixed(1)}% <span class="task-progress-state">(${escapeHtml(stateLabel)})</span>${peerMeta}</span><div class="progress" role="progressbar" aria-label="任务进度" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${progress}" aria-valuetext="${progress.toFixed(1)}%，${escapeHtml(plainStateLabel)}，做种/下载 ${escapeHtml(peerCounts)}"><span style="width:${progress}%"></span></div></td>`
      : `<td>${escapeHtml(stateLabel)}${peerMeta}</td><td>${progress.toFixed(1)}%<div class="progress"><span style="width:${progress}%"></span></div></td>`;
    return `<tr>
      ${selectionCell}
      <td><div class="task-name">${escapeHtml(task.name)}${discountBadge(task)}</div><div class="task-meta">${hash}</div>${replacementMeta(task)}</td>
      <td class="task-score" title="${escapeHtml(scoreTitle)}">${escapeHtml(scoreText(score))}</td>
      ${progressCells}
      <td>${escapeHtml(task.size_display)}</td>
      ${trafficCells}
      <td><div class="actions">
        ${reannounceButton}
        <button class="button danger small delete-task" data-hash="${hash}">删除</button>
      </div></td>
    </tr>`;
}

export function renderTaskGroup(bodySelector, items, sortState, table = "brush") {
  const body = $(bodySelector);
  if (!body) return;
  const scopedItems = table === "brush"
    ? (items || []).filter((task) => taskSiteId(task) === state.brushTaskSiteId) : items || [];
  const ordered = TaskSort.sortTasks(scopedItems, sortState);
  let visible = ordered;
  if (table === "brush") {
    $("#brush-task-count").textContent = `共 ${ordered.length} 个`;
    const pageSize = state.brushTaskPageSize;
    const pages = Math.max(1, Math.ceil(ordered.length / pageSize));
    state.brushTaskPage = Math.min(Math.max(1, state.brushTaskPage), pages);
    visible = ordered.slice((state.brushTaskPage - 1) * pageSize, state.brushTaskPage * pageSize);
    const pager = $("#brush-task-pager");
    if (pager) {
      pager.hidden = ordered.length === 0;
      $("#brush-task-page-info").textContent = ordered.length
        ? `共 ${ordered.length} 个任务`
        : "暂无任务";
      updatePagination("brush-task", state.brushTaskPage, ordered.length ? pages : 0);
      $("#brush-task-page-size").value = String(pageSize);
    }
  }
  if (!ordered.length) {
    body.innerHTML = `<tr><td colspan="${table === "brush" ? 8 : 10}" class="empty">暂无任务。</td></tr>`;
    if (table === "brush") updateBrushTaskSelectionUi([]);
    return;
  }
  body.innerHTML = visible.map((task) => taskRow(task, table)).join("");
  if (table === "brush") {
    updateBrushTaskSelectionUi(visible);
    refreshReannounceSuggestions(visible);
  }
}

export function updateBrushTaskSelectionUi(visible = null) {
  const count = $("#brush-task-selection-count");
  const action = $("#brush-reannounce-selected");
  if (count) count.textContent = `已选 ${state.selectedBrushHashes.size} 项`;
  if (action) action.disabled = state.selectedBrushHashes.size === 0;
  const selectPage = $("#brush-select-page");
  if (!selectPage) return;
  const ordered = TaskSort.sortTasks(brushTasksForSite(), state.taskSort.brush);
  const start = (state.brushTaskPage - 1) * state.brushTaskPageSize;
  const pageTasks = visible ?? ordered.slice(start, start + state.brushTaskPageSize);
  const selectedOnPage = pageTasks.filter((task) => state.selectedBrushHashes.has(String(task.hash).toLowerCase())).length;
  selectPage.checked = pageTasks.length > 0 && selectedOnPage === pageTasks.length;
  selectPage.indeterminate = selectedOnPage > 0 && selectedOnPage < pageTasks.length;
  selectPage.disabled = pageTasks.length === 0;
}

export function renderTasks(data) {
  state.tasksReadAt = Date.now();
  state.taskItems.brush = data.brush_items || [];
  state.taskItems.magic = data.magic_items || [];
  state.taskItems.other = data.other_items || [];
  const currentHashes = new Set(
    Object.values(state.taskItems).flat().map((task) => String(task.hash || "").toLowerCase()),
  );
  for (const hash of state.taskPeerStats.keys()) {
    if (!currentHashes.has(hash)) state.taskPeerStats.delete(hash);
  }
  renderBrushSiteTabs();
  const activeBrushHashes = new Set(brushTasksForSite().map((task) => String(task.hash || "").toLowerCase()));
  state.selectedBrushHashes = new Set([...state.selectedBrushHashes].filter((hash) => activeBrushHashes.has(hash)));
  const magicCount = $("#magic-task-count-table");
  if (magicCount) magicCount.textContent = `共 ${data.magic_total ?? state.taskItems.magic.length} 个`;
  $("#other-task-count").textContent = `（${data.other_total ?? state.taskItems.other.length} 个）`;

  renderBrushSiteMetrics();

  renderTaskGroup("#brush-tasks-body", state.taskItems.brush, state.taskSort.brush, "brush");
  renderTaskGroup("#magic-tasks-body", state.taskItems.magic, state.taskSort.magic, "magic");
  renderTaskGroup("#other-tasks-body", state.taskItems.other, state.taskSort.other, "other");
  renderQbitStatus(data.qbit_status);
  const activeTable = document.querySelector("[data-task-tab][aria-selected=\"true\"]")?.dataset.taskTab || "brush";
  void refreshTaskPeerStats(activeTable, { force: true });
  if ($("#brush-candidate-dialog").open || $("#brush-candidate-dialog").hasAttribute("open")) {
    renderCycleReport($("#brush-cycle-report"), state.brushCycleReport, {
      liveTasks: Object.values(state.taskItems).flat(), liveTasksAt: state.tasksReadAt,
    });
  }
}

export function renderQbitStatus(data) {
  const status = data || {};
  const label = $("#qbit-status-text");
  if (!label) return;
  label.classList.remove("connected", "disconnected");
  let compactConnection = "未配置";
  if (!status.configured) {
    label.textContent = "未配置";
    label.classList.add("disconnected");
  } else if (!status.connected) {
    label.textContent = "连接失败";
    label.classList.add("disconnected");
    compactConnection = "连接失败";
  } else {
    const peerState = {
      connected: "P2P 已连接",
      firewalled: "P2P 受限",
      disconnected: "P2P 未连接",
    }[status.connection_status] || "P2P 状态未知";
    compactConnection = `WebUI 已连接 · ${peerState}`;
    label.textContent = `${compactConnection}${status.version ? ` · ${status.version}` : ""}`;
    label.classList.add("connected");
  }
  const values = {
    "#qbit-upload-speed": status.stats_available ? formatSpeed(status.upload_speed) : "—",
    "#qbit-download-speed": status.stats_available ? formatSpeed(status.download_speed) : "—",
    "#qbit-uploaded": status.stats_available ? formatBytes(status.uploaded) : "—",
    "#qbit-downloaded": status.stats_available ? formatBytes(status.downloaded) : "—",
    "#qbit-seeds": status.connected && status.task_counts_available ? formatMagicCount(status.seeds) : "—",
    "#qbit-peers": status.connected && status.task_counts_available ? formatMagicCount(status.peers) : "—",
  };
  for (const [selector, value] of Object.entries(values)) {
    const element = $(selector);
    if (element) element.textContent = value;
  }
  const summary = $("#qbit-summary-line");
  if (summary) {
    const uploadSpeed = values["#qbit-upload-speed"];
    const downloadSpeed = values["#qbit-download-speed"];
    const uploaded = values["#qbit-uploaded"];
    const downloaded = values["#qbit-downloaded"];
    const seeds = values["#qbit-seeds"];
    const peers = values["#qbit-peers"];
    summary.textContent = `${compactConnection} · ↑ ${uploadSpeed} (${uploaded}) · ↓ ${downloadSpeed} (${downloaded}) · Seeds ${seeds} / Peers ${peers}`;
  }
}

export async function loadQbitFreeSpace() {
  const display = $("#qbit-free-space-display");
  const value = $("#qbit-free-space-value");
  if (!display || !value) return;
  display.hidden = true;
  try {
    const status = await requestJson("/api/qbit/free-space");
    if (!status.available) return;
    value.textContent = formatBytes(status.free_space_bytes);
    display.hidden = false;
  } catch (_error) {
    display.hidden = true;
  }
}

function getVisibleTasks(table) {
  const items = table === "brush" ? brushTasksForSite() : state.taskItems[table] || [];
  const ordered = TaskSort.sortTasks(items, state.taskSort[table]);
  if (table !== "brush") return ordered;
  const start = (state.brushTaskPage - 1) * state.brushTaskPageSize;
  return ordered.slice(start, start + state.brushTaskPageSize);
}

async function refreshTaskPeerStats(table, { force = false } = {}) {
  const activeTable = document.querySelector("[data-task-tab][aria-selected=\"true\"]")?.dataset.taskTab || "brush";
  if (table !== activeTable) return;
  const hashes = [...new Set(getVisibleTasks(table)
    .map((task) => String(task.hash || "").toLowerCase())
    .filter(Boolean))];
  const requested = hashes.filter((hash) => (
    !state.taskPeerStatsLoading.has(hash)
    && (force || !state.taskPeerStats.has(hash))
  ));
  if (!requested.length) return;
  requested.forEach((hash) => state.taskPeerStatsLoading.add(hash));
  for (let offset = 0; offset < requested.length; offset += 100) {
    const batch = requested.slice(offset, offset + 100);
    try {
      const data = await requestJson("/api/tasks/peer-stats", {
        method: "POST",
        body: JSON.stringify({ hashes: batch }),
        notifyErrors: false,
      });
      const updatedAt = Date.now();
      for (const [hash, stats] of Object.entries(data.peer_stats || {})) {
        state.taskPeerStats.set(String(hash).toLowerCase(), {
          seeders: stats.seeders,
          peers: stats.peers,
          updatedAt,
        });
      }
    } catch (_error) {
      // Counts stay as the last known values; revisit or refresh the page to retry.
    } finally {
      batch.forEach((hash) => state.taskPeerStatsLoading.delete(hash));
    }
  }
  const stillActiveTable = document.querySelector("[data-task-tab][aria-selected=\"true\"]")?.dataset.taskTab || "brush";
  if (table === stillActiveTable) {
    const group = TASK_GROUPS.find((item) => item.table === table);
    if (group) renderTaskGroup(group.bodySelector, state.taskItems[table], state.taskSort[table], table);
  }
}

export function refreshTaskGroup(table, { forcePeerStats = false } = {}) {
  const group = TASK_GROUPS.find((item) => item.table === table);
  if (!group) return;
  renderTaskGroup(group.bodySelector, state.taskItems[table], state.taskSort[table], table);
  const activeTable = document.querySelector("[data-task-tab][aria-selected=\"true\"]")?.dataset.taskTab || "brush";
  if (table === activeTable) void refreshTaskPeerStats(table, { force: forcePeerStats });
}

export async function loadTasks({ refreshMTeam = false } = {}) {
  if (state.tasksLoading) return;
  state.tasksLoading = true;
  if (!state.tasksLoaded) showNotice("tasks-notice", "正在加载任务…");
  const mteamLoad = refreshMTeam ? loadMTeamInfo() : Promise.resolve();
  try {
    const data = await requestJson("/api/tasks?page=1&page_size=100");
    renderTasks(data);
    state.tasksLoaded = true;
    showNotice("tasks-notice", "");
  } catch (error) {
    showNotice("tasks-notice", errorText(error), true);
    renderQbitStatus({
      configured: Boolean(String(state.settings?.qbit_url || "").trim()),
      connected: false,
      stats_available: false,
    });
    $("#brush-tasks-body").innerHTML = '<tr><td colspan="9" class="empty">无法加载任务，请检查设置和 qBittorrent 状态。</td></tr>';
    $("#magic-tasks-body").innerHTML = '<tr><td colspan="11" class="empty">无法加载刷魔任务。</td></tr>';
    $("#other-tasks-body").innerHTML = '<tr><td colspan="11" class="empty">无法加载任务，请检查设置和 qBittorrent 状态。</td></tr>';
  } finally {
    state.tasksLoading = false;
  }
  await mteamLoad;
}

export async function reannounceTasks(hashes, button = null) {
  if (!hashes.length) return;
  const selectedHashes = [...new Set(hashes.map(hash => String(hash || "").toLowerCase()).filter(Boolean))];
  if (!selectedHashes.length) return;
  const now = Date.now();
  const stillCooling = selectedHashes.some(hash => {
    const timer = reannounceTimer(hash);
    return timer.pending || timer.cooldownUntil > now;
  });
  if (stillCooling) {
    showToast("所选任务的 reannounce 仍在冷却中，请等待至少 30 秒。");
    return;
  }
  const originalText = button?.id === "brush-reannounce-selected" ? button.textContent : "";
  selectedHashes.forEach(hash => {
    const timer = reannounceTimer(hash);
    timer.pending = true;
    timer.cooldownStartedAt = now;
    timer.cooldownUntil = now + REANNOUNCE_COOLDOWN_MS;
    timer.stale = true;
    timer.loading = false;
  });
  updateReannounceButtons();
  if (button?.id === "brush-reannounce-selected") {
    button.disabled = true;
    button.textContent = "请求中…";
  }
  try {
    const result = await requestJson("/api/tasks/reannounce", {
      method: "POST",
      body: JSON.stringify({ hashes: selectedHashes }),
    });
    state.selectedBrushHashes.clear();
    showToast(result.message || "已发送 reannounce 请求");
    await loadTasks();
  } catch (error) {
    notifyErrorToast(error);
  } finally {
    selectedHashes.forEach(hash => {
      reannounceTimer(hash).pending = false;
    });
    updateReannounceButtons();
    if (button?.id === "brush-reannounce-selected") {
      button.textContent = originalText || "重新汇报 tracker";
      button.disabled = state.selectedBrushHashes.size === 0;
    }
  }
}

export async function deleteTask(button) {
  const hash = button.dataset.hash;
  const dialog = $("#delete-task-dialog");
  if (dialog.open || dialog.hasAttribute("open")) return;
  const task = Object.values(state.taskItems).flat().find(item => item.hash === hash);
  $("#delete-task-name").textContent = task?.name || hash;
  const choice = new Promise(resolve => dialog.addEventListener("close", () => resolve(dialog.returnValue), { once: true }));
  openDialog(dialog);
  const action = await choice;
  if (!["task", "files"].includes(action)) return;
  const deleteFiles = action === "files";
  button.disabled = true;
  try {
    await requestJson(`/api/tasks/${encodeURIComponent(hash)}`, {
      method: "DELETE",
      body: JSON.stringify({ delete_files: deleteFiles }),
    });
    showToast(deleteFiles ? "任务和文件删除请求已发送" : "任务删除请求已发送");
    await loadTasks();
  } catch (error) {
    notifyErrorToast(error);
  } finally {
    button.disabled = false;
  }
}
