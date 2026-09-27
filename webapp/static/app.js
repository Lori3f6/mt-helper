const state = {
  categories: [],
  accountLoading: false,
  messagePage: 1,
  messagePages: 0,
  messageLevel: "all",
  messagesLoading: false,
  messagesRefreshPending: false,
  messagePanelOpen: false,
  messagePanelTransitionTimer: 0,
  messageUnread: 0,
  seenErrorTraceIds: new Set(),
  currentView: "tasks",
  examinationsLoading: false,
  examinationUid: "",
  completedExaminationUids: new Set(),
  accountUid: "",
  accountLoadPromise: null,
  searchPage: 1,
  searchPages: 0,
  searchKeyword: "",
  settings: {},
  themeTransitionTimer: 0,
  tasksLoaded: false,
  tasksLoading: false,
  taskItems: { brush: [], magic: [], other: [] },
  selectedBrushHashes: new Set(),
  brushTaskPage: 1,
  brushTaskPageSize: 10,
  taskSort: {
    brush: { key: null, order: null },
    magic: { key: null, order: null },
    other: { key: null, order: null },
    "magic-candidates": { key: null, order: null },
  },
  magicCandidateItems: [],
  magicCandidatePage: 1,
  magicCandidatePages: 0,
  magicCandidatePageSize: 5,
  brushStatusLoading: false,
  eventsConnected: false,
  eventsSource: null,
  brushNextRunSeconds: null,
  brushNextRunReceivedAt: 0,
  brushCycleEtaSeconds: null,
  brushCycleEtaReceivedAt: 0,
  currentBrushCandidate: null,
  brushStatusEnabled: false,
  brushStatusRunning: false,
  brushSchedulerReady: false,
  brushProgressActivity: "idle",
  brushTogglePending: "",
  magicStatusLoading: false,
  magicStatusEnabled: false,
  magicStatusRunning: false,
  magicTogglePending: "",
  magicManualPreview: null,
  auth: {
    enabled: false,
    configured: false,
    authenticated: false,
    apiKey: "",
    csrfToken: "",
    booted: false,
    status: {},
  },
};

const TASK_GROUPS = [
  { table: "brush", bodySelector: "#brush-tasks-body" },
  { table: "magic", bodySelector: "#magic-tasks-body" },
  { table: "other", bodySelector: "#other-tasks-body" },
];

const $ = (selector) => document.querySelector(selector);

function escapeHtml(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#039;");
}

async function requestJson(url, options = {}) {
  const { allowNotFound = false, ...fetchOptions } = options;
  let response;
  const method = String(fetchOptions.method || "GET").toUpperCase();
  const headers = { "Content-Type": "application/json", ...(fetchOptions.headers || {}) };
  if (state.auth.apiKey) headers["X-API-Key"] = state.auth.apiKey;
  if (state.auth.csrfToken && !["GET", "HEAD", "OPTIONS"].includes(method)) {
    headers["X-CSRF-Token"] = state.auth.csrfToken;
  }
  try {
    response = await fetch(url, {
      ...fetchOptions,
      headers,
      credentials: "same-origin",
    });
  } catch (error) {
    notifyErrorToast(error);
    if (error instanceof Error) error.notificationShown = true;
    throw error;
  }
  const data = await response.json().catch(() => ({}));
  if (allowNotFound && response.status === 404) return null;
  if (!response.ok) {
    if (response.status === 401 && data.auth_required) {
      state.auth.authenticated = false;
      state.auth.apiKey = "";
      state.auth.csrfToken = "";
      disconnectStatusEvents();
      showAuthLogin("登录状态已过期，请重新登录。", true);
    }
    const error = new Error(data.error || `请求失败（HTTP ${response.status}）`);
    error.status = response.status;
    error.retryAfter = Number(response.headers.get("Retry-After") || data.retry_after || 0);
    error.errorAt = data.error_at || "";
    error.traceId = data.trace_id || "";
    error.errorType = data.error_type || "";
    error.traceback = data.traceback || "";
    error.messageId = data.message_id || null;
    showErrorToast({
      id: error.messageId,
      severity: "error",
      title: `请求失败（HTTP ${response.status}）`,
      message: error.message,
      trace_id: error.traceId,
      error_type: error.errorType,
    });
    error.notificationShown = true;
    throw error;
  }
  return data;
}

function errorText(error) {
  const lines = [error.message || String(error)];
  if (error.errorAt) lines.push(`错误触发时间：${error.errorAt}`);
  if (error.traceId) lines.push(`追踪编号：${error.traceId}`);
  if (error.errorType) lines.push(`错误类型：${error.errorType}`);
  if (error.traceback) lines.push(`\n错误追踪：\n${error.traceback}`);
  return lines.join("\n");
}

function showToast(message) {
  const toast = $("#toast");
  toast.textContent = message;
  toast.classList.add("show");
  window.clearTimeout(showToast.timer);
  showToast.timer = window.setTimeout(() => toast.classList.remove("show"), 2800);
}

function notifyErrorToast(error) {
  if (error?.notificationShown) return;
  showErrorToast({
    severity: "error",
    title: error?.errorType ? `${error.errorType} 错误` : "请求失败",
    message: errorText(error || new Error("未知错误")),
    trace_id: error?.traceId || "",
    error_type: error?.errorType || "",
    traceback: error?.traceback || "",
    id: error?.messageId || null,
  });
  if (error instanceof Error) error.notificationShown = true;
}

function showErrorToast(message) {
  if (message.severity && message.severity !== "error") return;
  const traceId = String(message.trace_id || "");
  if (traceId && state.seenErrorTraceIds.has(traceId)) return;
  if (traceId) state.seenErrorTraceIds.add(traceId);
  const container = $("#error-toasts");
  if (!container) return;
  const toast = document.createElement("article");
  toast.className = "error-toast";
  const header = document.createElement("div");
  header.className = "error-toast-header";
  const title = document.createElement("strong");
  title.textContent = message.title || "发生错误";
  const close = document.createElement("button");
  close.className = "error-toast-close";
  close.type = "button";
  close.setAttribute("aria-label", "关闭错误提示");
  close.textContent = "×";
  header.append(title, close);
  const text = document.createElement("p");
  text.textContent = message.message || "发生未说明的错误";
  const actions = document.createElement("div");
  actions.className = "error-toast-actions";
  const trace = document.createElement("span");
  trace.textContent = message.trace_id
    ? `追踪编号：${message.trace_id}`
    : message.id ? "已记录到消息中心" : "客户端请求错误";
  const detail = document.createElement("button");
  detail.className = "error-toast-detail";
  detail.type = "button";
  detail.textContent = "查看详情";
  detail.disabled = !message.id;
  if (message.id) detail.dataset.messageId = String(message.id);
  actions.append(trace, detail);
  toast.append(header, text, actions);
  container.append(toast);
  const dismiss = () => {
    window.clearTimeout(toast.dismissTimer);
    toast.remove();
  };
  toast.dismissTimer = window.setTimeout(dismiss, 15000);
  close.addEventListener("click", dismiss);
}

function showNotice(id, message, error = false) {
  const element = $(`#${id}`);
  element.textContent = message || "";
  element.hidden = !message;
  element.classList.toggle("error", error);
}

function setTestResult(id, message, success = false) {
  const element = $(`#${id}`);
  element.textContent = message;
  element.classList.toggle("success", success);
  element.classList.toggle("error", !success);
}

function switchView(viewName) {
  state.currentView = viewName;
  document.querySelectorAll(".nav-button").forEach((button) => {
    button.classList.toggle("active", button.dataset.view === viewName);
  });
  document.querySelectorAll(".view").forEach((section) => {
    const active = section.id === `view-${viewName}`;
    section.hidden = !active;
    section.classList.toggle("active", active);
  });
  if (viewName === "tasks") loadTasks({ refreshMTeam: true });
  if (viewName === "common-settings") loadQbitFreeSpace();
  if (viewName === "connection-settings") loadAuthSettings();
}

async function loadCategories() {
  const data = await requestJson("/api/categories");
  state.categories = data.items || [];
  const body = $("#categories-body");
  if (!body) return;
  if (!state.categories.length) {
    body.innerHTML = '<tr><td colspan="2" class="empty">暂无分类。</td></tr>';
    return;
  }
  body.innerHTML = state.categories.map((item) => `<tr>
    <td>${escapeHtml(item.name)}</td>
    <td>${escapeHtml(item.save_path || "")}</td>
  </tr>`).join("");
}

function categoryOptions(selected = "") {
  const options = [`<option value="">无分类</option>`];
  for (const item of state.categories) {
    const name = String(item.name || "");
    options.push(`<option value="${escapeHtml(name)}" ${name === selected ? "selected" : ""}>${escapeHtml(name)}</option>`);
  }
  return options.join("");
}

// 单位标签与后端 format_bytes 保持一致，避免同一行里「大小」列和速度列两种写法并存。
function formatBytes(value) {
  if (value === null || value === undefined || value === "") return "—";
  const amount = Number(value);
  if (!Number.isFinite(amount)) return "—";
  if (amount === 0) return "0 B";
  const units = ["B", "KB", "MB", "GB", "TB", "PB"];
  let index = 0;
  let current = Math.abs(amount);
  while (current >= 1024 && index < units.length - 1) {
    current /= 1024;
    index += 1;
  }
  return `${(amount < 0 ? -current : current).toFixed(2)} ${units[index]}`;
}

function formatSpeed(value) {
  const text = formatBytes(value);
  return text === "—" ? text : `${text}/s`;
}

function discountTag(discountDisplay, expired = false, completed = false) {
  if (!discountDisplay || (expired && completed)) return "";
  const label = expired ? `${discountDisplay}已结束` : discountDisplay;
  const className = expired ? "discount-expired" : "discount-active";
  return `<span class="discount-badge ${className}" title="M-Team 优惠状态">${escapeHtml(label)}</span>`;
}

function discountBadge(task) {
  const completed = Number(task.progress || 0) >= 100;
  return discountTag(task.discount_display, Boolean(task.discount_expired), completed);
}

function replacementMeta(task) {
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

function scoreText(value) {
  if (value === null || value === undefined || value === "") return "—";
  const amount = Number(value);
  if (!Number.isFinite(amount)) return "—";
  return Number.isInteger(amount) ? String(amount) : amount.toFixed(1);
}

function taskRow(task, table = "brush") {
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
    const score = isMagic ? task.local_a ?? task.magic_a_estimate : task.score;
    const scoreTitle = isMagic ? "按本地公式估算的单任务 A 贡献" : "与保种清理判定同一套算法，可据此设置最低收益分";
    const trafficCells = table === "brush"
      ? `<td class="task-traffic"><strong>${escapeHtml(formatSpeed(task.upspeed))}</strong><small>${escapeHtml(formatBytes(task.uploaded))}</small></td>
      <td class="task-traffic"><strong>${escapeHtml(formatSpeed(task.dlspeed))}</strong><small>${escapeHtml(formatBytes(task.downloaded))}</small></td>`
      : `<td>${escapeHtml(formatSpeed(task.upspeed))}</td>
      <td>${escapeHtml(formatSpeed(task.dlspeed))}</td>
      <td>${escapeHtml(formatBytes(task.uploaded))}</td>
      <td>${escapeHtml(formatBytes(task.downloaded))}</td>`;
    const selectionCell = table === "brush"
      ? `<td><input class="table-checkbox brush-task-select" type="checkbox" data-hash="${hash}" aria-label="选择任务 ${escapeHtml(task.name)}" ${state.selectedBrushHashes.has(String(task.hash).toLowerCase()) ? "checked" : ""}></td>`
      : "";
    const reannounceButton = table === "brush"
      ? `<button class="button secondary small reannounce-task" data-hash="${hash}">Reannounce</button>`
      : "";
    return `<tr>
      ${selectionCell}
      <td><div class="task-name">${escapeHtml(task.name)}${discountBadge(task)}</div><div class="task-meta">${hash}</div>${replacementMeta(task)}</td>
      <td class="task-score" title="${escapeHtml(scoreTitle)}">${escapeHtml(scoreText(score))}</td>
      <td>${escapeHtml(stateLabel)}</td>
      <td>${progress.toFixed(1)}%<div class="progress"><span style="width:${progress}%"></span></div></td>
      <td>${escapeHtml(task.size_display)}</td>
      ${trafficCells}
      <td><div class="actions">
        ${reannounceButton}
        <button class="button danger small delete-task" data-hash="${hash}">删除</button>
      </div></td>
    </tr>`;
}

function renderTaskGroup(bodySelector, items, sortState, table = "brush") {
  const body = $(bodySelector);
  if (!body) return;
  const ordered = TaskSort.sortTasks(items || [], sortState);
  let visible = ordered;
  if (table === "brush") {
    const pageSize = state.brushTaskPageSize;
    const pages = Math.max(1, Math.ceil(ordered.length / pageSize));
    state.brushTaskPage = Math.min(Math.max(1, state.brushTaskPage), pages);
    visible = ordered.slice((state.brushTaskPage - 1) * pageSize, state.brushTaskPage * pageSize);
    const pager = $("#brush-task-pager");
    if (pager) {
      pager.hidden = ordered.length === 0;
      $("#brush-task-page-info").textContent = ordered.length
        ? `${state.brushTaskPage}/${pages} · ${ordered.length} 个任务`
        : "暂无任务";
      $("#brush-task-prev").disabled = state.brushTaskPage <= 1;
      $("#brush-task-next").disabled = state.brushTaskPage >= pages;
      $("#brush-task-page-size").value = String(pageSize);
    }
  }
  if (!ordered.length) {
    body.innerHTML = `<tr><td colspan="${table === "brush" ? 9 : 10}" class="empty">暂无任务。</td></tr>`;
    if (table === "brush") updateBrushTaskSelectionUi([]);
    return;
  }
  body.innerHTML = visible.map((task) => taskRow(task, table)).join("");
  if (table === "brush") updateBrushTaskSelectionUi(visible);
}

function updateBrushTaskSelectionUi(visible = null) {
  const count = $("#brush-task-selection-count");
  const action = $("#brush-reannounce-selected");
  if (count) count.textContent = `已选 ${state.selectedBrushHashes.size} 项`;
  if (action) action.disabled = state.selectedBrushHashes.size === 0;
  const selectPage = $("#brush-select-page");
  if (!selectPage) return;
  const ordered = TaskSort.sortTasks(state.taskItems.brush || [], state.taskSort.brush);
  const start = (state.brushTaskPage - 1) * state.brushTaskPageSize;
  const pageTasks = visible ?? ordered.slice(start, start + state.brushTaskPageSize);
  const selectedOnPage = pageTasks.filter((task) => state.selectedBrushHashes.has(String(task.hash).toLowerCase())).length;
  selectPage.checked = pageTasks.length > 0 && selectedOnPage === pageTasks.length;
  selectPage.indeterminate = selectedOnPage > 0 && selectedOnPage < pageTasks.length;
  selectPage.disabled = pageTasks.length === 0;
}

function renderTasks(data) {
  state.taskItems.brush = data.brush_items || [];
  state.taskItems.magic = data.magic_items || [];
  state.taskItems.other = data.other_items || [];
  const activeBrushHashes = new Set(state.taskItems.brush.map((task) => String(task.hash || "").toLowerCase()));
  state.selectedBrushHashes = new Set([...state.selectedBrushHashes].filter((hash) => activeBrushHashes.has(hash)));
  $("#brush-task-count").textContent = `共 ${data.brush_total ?? state.taskItems.brush.length} 个`;
  const magicCount = $("#magic-task-count-table");
  if (magicCount) magicCount.textContent = `共 ${data.magic_total ?? state.taskItems.magic.length} 个`;
  $("#other-task-count").textContent = `（${data.other_total ?? state.taskItems.other.length} 个）`;

  let totalTheoretical = 0;
  let totalActual = 0;
  let totalUpSpeed = 0;
  let totalDlSpeed = 0;
  for (const task of state.taskItems.brush) {
    const size = Number(task.size ?? 0);
    const progress = Math.max(0, Math.min(1, Number(task.progress ?? 0) / 100));
    totalTheoretical += size;
    totalActual += size * progress;
    totalUpSpeed += Number(task.upspeed ?? 0);
    totalDlSpeed += Number(task.dlspeed ?? 0);
  }
  const diskEl = $("#brush-disk-stats");
  if (diskEl) diskEl.textContent = `${formatBytes(totalActual)} / ${formatBytes(totalTheoretical)}`;
  const speedEl = $("#brush-speed-stats");
  if (speedEl) speedEl.innerHTML = `<span class="speed-arrow up">↑</span>${formatSpeed(totalUpSpeed)} <span class="speed-arrow down">↓</span>${formatSpeed(totalDlSpeed)}`;

  renderTaskGroup("#brush-tasks-body", state.taskItems.brush, state.taskSort.brush, "brush");
  renderTaskGroup("#magic-tasks-body", state.taskItems.magic, state.taskSort.magic, "magic");
  renderTaskGroup("#other-tasks-body", state.taskItems.other, state.taskSort.other, "other");
  renderQbitStatus(data.qbit_status);
}

function renderQbitStatus(data) {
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

async function loadQbitFreeSpace() {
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

function refreshTaskGroup(table) {
  const group = TASK_GROUPS.find((item) => item.table === table);
  if (!group) return;
  renderTaskGroup(group.bodySelector, state.taskItems[table], state.taskSort[table], table);
}

function updateSortIndicators(table) {
  const sort = state.taskSort[table];
  document.querySelectorAll(`thead[data-sort-table="${table}"] th[data-sort-key]`).forEach((th) => {
    if (sort.key !== th.dataset.sortKey || !sort.order) {
      th.removeAttribute("aria-sort");
      return;
    }
    th.setAttribute("aria-sort", sort.order === "asc" ? "ascending" : "descending");
  });
}

function appAccessGranted() {
  return !state.auth.enabled || state.auth.authenticated;
}

function bindSortHandlers() {
  document.querySelectorAll("thead[data-sort-table]").forEach((thead) => {
    thead.addEventListener("click", (event) => {
      const th = event.target.closest("th[data-sort-key]");
      if (!th) return;
      const table = thead.dataset.sortTable;
      state.taskSort[table] = TaskSort.nextSortState(state.taskSort[table], th.dataset.sortKey);
      updateSortIndicators(table);
      if (table === "magic-candidates") renderMagicCandidatePage();
      else refreshTaskGroup(table);
    });
  });
}

function formatExaminationBytes(value) {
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

function formatExaminationNumber(value) {
  if (value === null || value === undefined || value === "") return "—";
  const amount = Number(value);
  if (!Number.isFinite(amount)) return "—";
  return Number.isInteger(amount) ? String(amount) : amount.toFixed(1);
}

function examinationGoal(label, current, target, formatter) {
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

function examinationWasCompleted(uid) {
  if (!uid) return state.examinationUid === "completed-without-uid";
  if (state.completedExaminationUids.has(uid)) return true;
  try {
    return localStorage.getItem(`mt-helper:examination-completed:${uid}`) === "1";
  } catch {
    return false;
  }
}

function rememberCompletedExamination(uid) {
  state.examinationUid = uid || "completed-without-uid";
  if (!uid) return;
  state.completedExaminationUids.add(uid);
  try {
    localStorage.setItem(`mt-helper:examination-completed:${uid}`, "1");
  } catch {
    // Keep the completed state for this page session if storage is unavailable.
  }
}

function hideExaminations() {
  $("#examinations-panel").hidden = true;
  $("#examinations-notice").hidden = true;
  $("#examinations-list").innerHTML = "";
}

function examinationIsCompleted(item) {
  const status = String(item?.status || "").trim().toUpperCase();
  return ["COMPLETED", "COMPLETE", "PASSED", "PASS"].includes(status) || status.includes("已通过");
}

function renderExaminations(data) {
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

async function loadExaminations(uid = state.accountUid) {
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

function formatAccountBytes(value) {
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

function formatAccountNumber(value) {
  if (value === null || value === undefined || value === "") return "—";
  const amount = Number(value);
  if (!Number.isFinite(amount)) return "—";
  return Number.isInteger(amount) ? String(amount) : amount.toFixed(1);
}

function maskedAddressMarkup(address, family) {
  const value = String(address);
  const firstSeparator = value.search(/[.:]/);
  const lastSeparator = Math.max(value.lastIndexOf("."), value.lastIndexOf(":"));
  let formatted = escapeHtml(value);
  if (firstSeparator >= 0 && lastSeparator > firstSeparator) {
    formatted = `${escapeHtml(value.slice(0, firstSeparator))}<span class="masked-address-segment">${escapeHtml(value.slice(firstSeparator, lastSeparator + 1))}</span>${escapeHtml(value.slice(lastSeparator + 1))}`;
  }
  return `<button class="masked-address" type="button" data-family="${family}" aria-expanded="false" aria-label="显示完整 ${family} 地址" title="点击显示完整地址"><span>${formatted}</span></button>`;
}

function renderAccountInfo(data) {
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
    `<span>分享率 / 上传 / 下载：<strong class="account-value">${escapeHtml(shareRate)} / ${escapeHtml(formatAccountBytes(data.uploaded))} / ${escapeHtml(formatAccountBytes(data.downloaded))}</strong></span>`,
    `<span>当前活动：<strong class="account-value">↑${escapeHtml(formatAccountNumber(data.uploading))} / ↓${escapeHtml(formatAccountNumber(data.downloading))}</strong></span>`,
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

function loadAccountInfo({ forceRefresh = false } = {}) {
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

function loadMTeamInfo() {
  return loadAccountInfo().then((data) => loadExaminations(data?.uid || state.accountUid));
}

async function loadBrushStatus() {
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

function renderBrushStatus(data) {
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

function renderServiceToggle(button, service, enabled, running, pendingAction) {
  if (!button) return;
  const stopping = !enabled && running;
  const starting = pendingAction === "start";
  const pending = Boolean(pendingAction);
  const active = enabled || running;
  const label = starting
    ? `正在启用${service}…`
    : pending || stopping
      ? `正在停止${service}…`
      : active
        ? `停止${service}`
        : `开始${service}`;
  const useStopStyle = pendingAction === "stop" || stopping || (!starting && active);
  button.textContent = label;
  button.disabled = pending || stopping;
  button.classList.toggle("start", !useStopStyle);
  button.classList.toggle("stop", useStopStyle);
  if (pending || stopping) button.setAttribute("aria-busy", "true");
  else button.removeAttribute("aria-busy");
}

function nextServiceToggleAction(enabled, running, pendingAction) {
  if (pendingAction || (!enabled && running)) return "";
  return enabled || running ? "stop" : "start";
}

function renderBrushCountdown() {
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

function formatDuration(seconds) {
  const remaining = Math.max(0, Math.ceil(Number(seconds) || 0));
  if (remaining >= 3600) {
    const hours = Math.floor(remaining / 3600);
    const minutes = Math.floor((remaining % 3600) / 60);
    return minutes ? `${hours}小时${minutes}分钟` : `${hours}小时`;
  }
  if (remaining >= 60) return `${Math.ceil(remaining / 60)}分钟`;
  return `${remaining}秒`;
}

function renderBrushEta() {
  const output = $("#brush-cycle-eta");
  if (!output) return;
  if (state.brushCycleEtaSeconds === null) {
    output.textContent = "—";
    return;
  }
  const elapsed = Math.floor((Date.now() - state.brushCycleEtaReceivedAt) / 1000);
  output.textContent = formatDuration(state.brushCycleEtaSeconds - elapsed);
}

function renderBrushCandidateDialog() {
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

function openBrushCandidateDialog() {
  renderBrushCandidateDialog();
  const dialog = $("#brush-candidate-dialog");
  if (typeof dialog.showModal === "function") dialog.showModal();
  else dialog.setAttribute("open", "");
}

function closeBrushCandidateDialog() {
  const dialog = $("#brush-candidate-dialog");
  if (typeof dialog.close === "function") dialog.close();
  else dialog.removeAttribute("open");
}

function magicNumber(value, digits = 3) {
  if (value === null || value === undefined || value === "") return "—";
  const amount = Number(value);
  if (!Number.isFinite(amount)) return "—";
  return amount.toFixed(digits);
}

function magicStateLabel(value) {
  return {
    FILLING: "补足中",
    HOLD: "已达到目标",
    WAIT_SITE: "等待网站更新",
    EXCESS_PENDING: "等待确认超量",
    OBSERVE: "仅观察",
  }[value] || value || "未知";
}

function magicCandidateStatus(candidate) {
  if (candidate.failure_reason) return `失败：${candidate.failure_reason}`;
  if (candidate.cooldown_active) return `冷却至 ${candidate.cooldown_until || "—"}`;
  return "已计算";
}

function formatMagicCount(value) {
  if (value === null || value === undefined || value === "") return "—";
  const amount = Number(value);
  if (!Number.isFinite(amount)) return "—";
  return String(Math.max(0, Math.trunc(amount)));
}

function formatSeedingWeeks(weeks) {
  const amount = Number(weeks);
  if (!Number.isFinite(amount) || amount < 0) return "—";
  return `${amount.toFixed(2)} 周`;
}

function renderMagicCandidates(candidates) {
  state.magicCandidateItems = Array.isArray(candidates) ? candidates.slice() : [];
  renderMagicCandidatePage();
}

function renderMagicCandidatePage() {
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

async function loadMagicStatus() {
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

function renderMagicStatus(data) {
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

async function loadTasks({ refreshMTeam = false } = {}) {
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

function connectStatusEvents() {
  if (!("EventSource" in window) || state.eventsSource) return;
  const events = new EventSource("/api/events");
  state.eventsSource = events;
  events.onopen = () => { state.eventsConnected = true; };
  events.onerror = () => { state.eventsConnected = false; };
  events.addEventListener("status", (event) => {
    try {
      const update = JSON.parse(event.data);
      if (update.brush) renderBrushStatus(update.brush);
      if (update.magic) renderMagicStatus(update.magic);
    } catch (_error) {
      // Ignore malformed events; EventSource will continue receiving updates.
    }
  });
  events.addEventListener("message", (event) => {
    try {
      receiveMessage(JSON.parse(event.data));
    } catch (_error) {
      // Ignore malformed messages; the server will keep the stream open.
    }
  });
}

function disconnectStatusEvents() {
  if (state.eventsSource) state.eventsSource.close();
  state.eventsSource = null;
  state.eventsConnected = false;
}

function formatMessageTime(value) {
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? String(value || "—") : date.toLocaleString("zh-CN", { hour12: false });
}

function formatRelativeMessageTime(value) {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return String(value || "—");
  const seconds = Math.max(0, Math.floor((Date.now() - date.getTime()) / 1000));
  if (seconds < 60) return `${seconds}秒前`;
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes}分钟前`;
  return `${Math.floor(minutes / 60)}小时前`;
}

function updateRelativeMessageTimes() {
  document.querySelectorAll("#message-list time[data-message-time]").forEach((element) => {
    element.textContent = formatRelativeMessageTime(Number(element.dataset.messageTime));
  });
}

function renderMessages(data) {
  state.messagePage = Number(data.page || 1);
  state.messagePages = Number(data.total_pages || 0);
  const total = Number(data.total || 0);
  $("#message-total").textContent = `${total} 条消息`;
  $("#message-page").textContent = `第 ${state.messagePages ? state.messagePage : 0} / ${state.messagePages} 页`;
  $("#message-prev").disabled = state.messagePage <= 1;
  $("#message-next").disabled = !state.messagePages || state.messagePage >= state.messagePages;
  const list = $("#message-list");
  if (!data.items?.length) {
    list.innerHTML = '<div class="empty">没有符合条件的消息。</div>';
    return;
  }
  list.innerHTML = data.items.map((item) => {
    const severity = ["error", "warning"].includes(item.severity) ? item.severity : "info";
    const severityLabel = severity === "error" ? "错误" : severity === "warning" ? "警告" : "通知";
    const date = new Date(item.occurred_at);
    const validDate = !Number.isNaN(date.getTime());
    const fullTime = formatMessageTime(item.occurred_at);
    const relativeTime = formatRelativeMessageTime(item.occurred_at);
    const timeAttributes = validDate
      ? `datetime="${escapeHtml(date.toISOString())}" data-message-time="${date.getTime()}"`
      : "";
    return `<button class="message-item ${severity}" type="button" data-message-id="${Number(item.id) || 0}">
      <div class="message-item-heading"><strong><span class="message-level ${severity}">${severityLabel}</span>${escapeHtml(item.title || "消息")}</strong><time ${timeAttributes} title="${escapeHtml(fullTime)}">${escapeHtml(relativeTime)}</time></div>
      <p>${escapeHtml(item.message || "")}</p>
      <div class="message-item-meta">${escapeHtml(item.source || "系统")}${item.error_type ? ` · ${escapeHtml(item.error_type)}` : ""}${item.trace_id ? ` · 追踪 ${escapeHtml(item.trace_id)}` : ""}</div>
    </button>`;
  }).join("");
}

async function loadMessages(page = state.messagePage) {
  if (state.messagesLoading) {
    state.messagesRefreshPending = true;
    return;
  }
  state.messagesLoading = true;
  const list = $("#message-list");
  list.setAttribute("aria-busy", "true");
  list.innerHTML = '<div class="empty">正在加载消息…</div>';
  try {
    const query = new URLSearchParams({
      page: String(Math.max(1, page)),
      page_size: "20",
      severity: state.messageLevel,
    });
    const data = await requestJson(`/api/messages?${query}`);
    if (!Array.isArray(data.items)) throw new Error("消息接口返回的数据格式无效");
    renderMessages(data);
  } catch (error) {
    list.innerHTML = `<div class="empty test-result error">${escapeHtml(error.message || "无法加载消息")}</div>
      <div class="pager"><button class="button secondary small message-load-retry" type="button">重新加载</button></div>`;
  } finally {
    list.removeAttribute("aria-busy");
    state.messagesLoading = false;
    if (state.messagesRefreshPending) {
      state.messagesRefreshPending = false;
      if (state.messagePanelOpen) loadMessages(1);
    }
  }
}

function updateMessageUnread() {
  const badge = $("#message-unread");
  badge.hidden = state.messageUnread <= 0;
  badge.textContent = state.messageUnread > 99 ? "99+" : String(state.messageUnread);
}

function setMessagePanelOpen(open) {
  state.messagePanelOpen = Boolean(open);
  const panel = $("#message-panel");
  window.clearTimeout(state.messagePanelTransitionTimer);
  const bell = $("#message-bell");
  bell.setAttribute("aria-expanded", String(state.messagePanelOpen));
  bell.setAttribute("aria-label", state.messagePanelOpen ? "关闭消息中心" : "打开消息中心");
  if (state.messagePanelOpen) {
    panel.hidden = false;
    panel.inert = false;
    panel.removeAttribute("aria-hidden");
    document.body.classList.add("message-center-open");
    window.requestAnimationFrame(() => {
      if (state.messagePanelOpen) panel.classList.add("is-open");
    });
    state.messageUnread = 0;
    updateMessageUnread();
    loadMessages(1);
  } else {
    panel.classList.remove("is-open");
    panel.inert = true;
    panel.setAttribute("aria-hidden", "true");
    document.body.classList.remove("message-center-open");
    state.messagePanelTransitionTimer = window.setTimeout(() => {
      if (!state.messagePanelOpen) panel.hidden = true;
    }, 240);
  }
}

function receiveMessage(message) {
  if (!message?.id) return;
  if (message.severity === "error") showErrorToast(message);
  if (state.messagePanelOpen) {
    if (state.messagePage === 1) loadMessages(1);
    else {
      state.messageUnread += 1;
      updateMessageUnread();
    }
  } else {
    state.messageUnread += 1;
    updateMessageUnread();
  }
}

async function openMessageDetail(messageId) {
  try {
    const message = await requestJson(`/api/messages/${encodeURIComponent(messageId)}`);
    $("#message-detail-meta").textContent = `${message.source || "系统"} · ${message.event_type || "消息"} · ${formatMessageTime(message.occurred_at)}${message.trace_id ? ` · 追踪编号 ${message.trace_id}` : ""}`;
    $("#message-detail-title").textContent = message.title || "消息详情";
    $("#message-detail-message").textContent = message.message || "";
    const payload = { ...(message.payload || {}) };
    delete payload.traceback;
    delete payload.trace_id;
    delete payload.error_type;
    const extra = message.details || (Object.keys(payload).length ? JSON.stringify(payload, null, 2) : "");
    const extraElement = $("#message-detail-extra");
    extraElement.textContent = extra;
    extraElement.hidden = !extra;
    const stack = String(message.traceback || "");
    $("#message-stack-heading").hidden = !stack;
    $("#message-detail-stack").textContent = stack;
    $("#message-detail-stack").hidden = !stack;
    $("#message-copy-stack").disabled = !stack;
    const dialog = $("#message-detail-dialog");
    if (typeof dialog.showModal === "function") dialog.showModal();
    else dialog.hidden = false;
  } catch (_error) {
    showToast("无法读取消息详情");
  }
}

function closeMessageDetail() {
  const dialog = $("#message-detail-dialog");
  if (dialog.open && typeof dialog.close === "function") dialog.close();
  else dialog.hidden = true;
}

async function copyMessageStack() {
  const stack = $("#message-detail-stack").textContent;
  if (!stack) return;
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(stack);
    } else {
      const temporary = document.createElement("textarea");
      temporary.value = stack;
      temporary.style.position = "fixed";
      temporary.style.opacity = "0";
      document.body.append(temporary);
      temporary.select();
      const copied = document.execCommand("copy");
      temporary.remove();
      if (!copied) throw new Error("复制失败");
    }
    showToast("错误堆栈已复制");
  } catch (_error) {
    showToast("复制失败，请手动选择堆栈文本");
  }
}

function renderSearch(data) {
  state.searchPage = Number(data.page || 1);
  state.searchPages = Number(data.total_pages || 0);
  $("#search-page").textContent = `第 ${state.searchPages ? state.searchPage : 0} / ${state.searchPages} 页（共 ${data.total || 0} 个）`;
  $("#search-prev").disabled = state.searchPage <= 1;
  $("#search-next").disabled = !state.searchPages || state.searchPage >= state.searchPages;
  const container = $("#search-results");
  if (!data.items || !data.items.length) {
    container.innerHTML = '<div class="empty panel">没有找到结果。</div>';
    return;
  }
  container.innerHTML = data.items.map((item) => `<article class="result-card">
    <h3>${escapeHtml(item.small_descr || item.name)}</h3>
    <div class="result-details">
      <span>ID：${escapeHtml(item.id)}</span>
      <span>大小：${escapeHtml(item.size_display || item.size)}</span>
      <span>分类：${escapeHtml(item.category)}</span>
      <span>优惠：${escapeHtml(item.discount_display || item.discount)}</span>
      <span>做种：${escapeHtml(item.seeders)} / 下载：${escapeHtml(item.leechers)}</span>
    </div>
    <div class="result-actions">
      <label class="grow">添加分类<select class="search-category" data-id="${escapeHtml(item.id)}">${categoryOptions("")}</select></label>
      <button class="button primary add-search-result" data-id="${escapeHtml(item.id)}">添加到 qB</button>
    </div>
  </article>`).join("");
}

async function loadSearch(page = 1) {
  showNotice("search-notice", "正在搜索…");
  try {
    const query = new URLSearchParams({ keyword: state.searchKeyword, page: String(Math.max(1, page)) });
    const data = await requestJson(`/api/search?${query}`);
    renderSearch(data);
    showNotice("search-notice", "");
  } catch (error) {
    showNotice("search-notice", errorText(error), true);
    $("#search-results").innerHTML = '<div class="empty panel">搜索失败，请检查 M-Team 设置。</div>';
  }
}

const CONNECTION_SETTING_FIELDS = [
  "web_host", "web_allowed_subnets", "qbit_url", "qbit_username", "qbit_password", "qbit_api_key",
  "qbit_default_category", "qbit_default_tags", "qbit_verify_cert",
  "mt_host", "mt_api_key", "mt_rss_url_brush", "mt_rss_url_movie",
  "use_ipv6_download",
];

const BRUSH_SETTING_FIELDS = [
  "brush_enabled", "brush_interval_seconds", "brush_category", "brush_tags",
  "brush_candidate_reject_cache_minutes", "brush_check_tracker_status",
  "brush_min_torrent_size_gb", "brush_max_torrent_size_gb",
  "brush_seed_publish_before_hours",
  "brush_downloaders_to_seeders_ratio",
  "brush_max_space_gb", "brush_max_unfinished_downloads",
  "brush_retention_downloaders_to_seeders_ratio", "brush_retention_upload_mb_per_hour",
  "brush_retention_min_seeding_hours", "brush_score_min", "brush_score_min_minutes",
  "brush_max_score_deletes_per_cycle",
];

const COMMON_SETTING_FIELDS = [
  "common_user_agent", "common_max_total_tasks", "common_min_free_space_gb", "common_save_path", "common_torrent_dir",
  "common_auto_reannounce_enabled", "common_auto_reannounce_age_minutes",
  "common_auto_reannounce_interval_min_seconds", "common_auto_reannounce_interval_max_seconds",
  "common_auto_reannounce_peer_growth_percent", "common_auto_reannounce_max_attempts",
  "seedbox_auto_pause_tasks",
  "bark_enabled", "bark_api_key", "bark_seedbox_enabled", "bark_account_info_failure_enabled",
  "bark_brush_failure_enabled", "bark_download_complete_enabled",
  "common_qbit_healthy_empty_confirmations", "common_api_delay_min_seconds", "common_api_delay_max_seconds",
  "common_free_remaining_hours", "common_incomplete_timeout_hours",
  "common_incomplete_timeout_same_as_free_time", "common_delete_unfinished_not_free",
  "common_stall_dl_timeout_minutes", "common_stall_dl_cooldown_hours", "common_log_retention_days",
];

const MAGIC_SETTING_FIELDS = [
  "magic_enabled", "magic_target_bonus", "magic_category", "magic_tags",
  "magic_snapshot_interval_seconds", "magic_candidate_refresh_seconds", "magic_history_candidate_interval_seconds",
  "magic_min_torrent_size_gb", "magic_max_torrent_size_gb", "magic_allow_2x_free",
  "magic_max_add_per_cycle", "magic_max_delete_per_cycle", "magic_max_details_per_cycle",
  "magic_candidate_failure_cooldown_seconds", "magic_max_space_gb",
  "magic_replacement_enabled", "magic_replacement_reserve_gb", "magic_replacement_min_delta_b",
  "magic_replacement_min_density_gain", "magic_replacement_max_size_delta_gb",
  "magic_replacement_max_size_growth_ratio", "magic_replacement_cooldown_hours",
  "magic_replacement_verify_snapshots", "magic_replacement_verify_timeout_seconds",
  "magic_max_site_snapshot_age_seconds", "magic_transient_failure_retry_seconds",
  "magic_stop_margin_bonus", "magic_resume_gap_bonus", "magic_excess_pause_margin_bonus",
];

const PERCENT_SETTING_FIELDS = new Set([
  "magic_replacement_min_density_gain",
  "magic_replacement_max_size_growth_ratio",
]);

function readSettingsForm(formId) {
  const form = $(`#${formId}`);
  const fields = formId === "connection-settings-form"
    ? CONNECTION_SETTING_FIELDS
    : formId === "common-settings-form"
      ? COMMON_SETTING_FIELDS
      : formId === "brush-settings-form"
        ? BRUSH_SETTING_FIELDS
        : MAGIC_SETTING_FIELDS;
  const values = {};
  for (const name of fields) {
    const field = form.elements.namedItem(name);
    if (field.dataset.secretName && field.dataset.secretTouched !== "true") continue;
    if (field.type === "checkbox") values[name] = field.checked;
    else if (PERCENT_SETTING_FIELDS.has(name)) values[name] = Number(field.value) / 100;
    else values[name] = field.type === "password" ? field.value : field.value.trim();
  }
  return values;
}

function fillSettings(data) {
  const connectionForm = $("#connection-settings-form");
  const commonForm = $("#common-settings-form");
  const brushForm = $("#brush-settings-form");
  const magicForm = $("#magic-settings-form");
  for (const [form, fields] of [
    [connectionForm, CONNECTION_SETTING_FIELDS],
    [commonForm, COMMON_SETTING_FIELDS],
    [brushForm, BRUSH_SETTING_FIELDS],
    [magicForm, MAGIC_SETTING_FIELDS],
  ]) {
    if (!form) continue;
    for (const name of fields) {
      const field = form.elements.namedItem(name);
      if (!field) continue;
      if (data[name] === undefined) continue;
      if (field.type === "checkbox") field.checked = data[name] === true;
      else if (PERCENT_SETTING_FIELDS.has(name)) field.value = Number(data[name] ?? 0) * 100;
      else field.value = data[name] ?? "";
    }
  }
  connectionForm.elements.namedItem("qbit_verify_cert").checked = data.qbit_verify_cert !== false;
  connectionForm.elements.namedItem("use_ipv6_download").checked = data.use_ipv6_download === true;
  brushForm.elements.namedItem("brush_enabled").checked = data.brush_enabled === true;
  if (commonForm) {
    commonForm.elements.namedItem("common_incomplete_timeout_same_as_free_time").checked = data.common_incomplete_timeout_same_as_free_time !== false;
    commonForm.elements.namedItem("common_delete_unfinished_not_free").checked = data.common_delete_unfinished_not_free !== false;
  }
  if (magicForm) {
    magicForm.elements.namedItem("magic_enabled").checked = data.magic_enabled === true;
    const target = magicForm.elements.namedItem("magic_target_bonus");
    const output = $("#magic-target-output");
    if (target && output) output.textContent = target.value;
  }
  syncIncompleteTimeoutField();
  const status = data.secret_status || {};
  for (const form of [connectionForm, commonForm]) {
    form.querySelectorAll("[data-secret-name]").forEach((field) => {
      const configured = status[field.dataset.secretName] === true;
      field.dataset.hasSavedSecret = String(configured);
      field.placeholder = configured ? "********" : "未设置";
      field.dataset.secretTouched = "false";
    });
  }
  $("#bark-api-key-status").textContent = status.bark_api_key ? "API Key 已设置" : "API Key 尚未设置";
}

function syncIncompleteTimeoutField() {
  const form = $("#common-settings-form");
  if (!form) return;
  const sameAsFreeTime = form.elements.namedItem("common_incomplete_timeout_same_as_free_time").checked;
  form.elements.namedItem("common_incomplete_timeout_hours").disabled = sameAsFreeTime;
  form.elements.namedItem("common_incomplete_timeout_hours").required = !sameAsFreeTime;
}

async function toggleSecretField(button) {
  const input = button.closest(".secret-control")?.querySelector("input");
  if (!input) return;
  if (input.type === "password") {
    if (!input.value && input.dataset.hasSavedSecret === "true" && input.dataset.secretName) {
      button.disabled = true;
      try {
        const query = new URLSearchParams({ name: input.dataset.secretName });
        const result = await requestJson(`/api/settings/secrets?${query}`);
        input.value = result.value || "";
      } catch (error) {
        notifyErrorToast(error);
        return;
      } finally {
        button.disabled = false;
      }
    }
    input.type = "text";
    button.setAttribute("aria-label", "隐藏内容");
    button.title = "隐藏内容";
  } else {
    input.type = "password";
    button.setAttribute("aria-label", "显示内容");
    button.title = "显示内容";
  }
}

function hideSecretField(input) {
  if (!input) return;
  input.type = "password";
  const button = input.closest(".secret-control")?.querySelector(".secret-toggle");
  if (button) {
    button.setAttribute("aria-label", "显示内容");
    button.title = "显示内容";
  }
}

function alignHelpTip(tip) {
  if (!tip) return;
  tip.classList.remove("edge-left", "edge-right");
  const rect = tip.getBoundingClientRect();
  const halfPopoverWidth = Math.min(170, Math.max(0, (window.innerWidth - 40) / 2));
  if (rect.left + rect.width / 2 < halfPopoverWidth + 20) {
    tip.classList.add("edge-left");
  } else if (window.innerWidth - (rect.left + rect.width / 2) < halfPopoverWidth + 20) {
    tip.classList.add("edge-right");
  }
}

async function saveSettings(event) {
  event.preventDefault();
  const form = event.currentTarget;
  const status = form.querySelector(".settings-status");
  status.textContent = "正在保存…";
  status.className = "settings-status test-result";
  try {
    state.settings = await requestJson("/api/settings", {
      method: "POST",
      body: JSON.stringify(readSettingsForm(form.id)),
    });
    fillSettings(state.settings);
    status.textContent = "设置已保存";
    status.className = "settings-status test-result success";
    const toastMessage = {
      "connection-settings-form": "连接设置已保存",
      "common-settings-form": "通用设置已保存",
      "brush-settings-form": "刷流设置已保存",
      "magic-settings-form": "刷魔设置已保存",
    }[form.id] || "设置已保存";
    showToast(toastMessage);
    await loadCategories();
    await loadBrushStatus();
    await loadMagicStatus();
  } catch (error) {
    status.textContent = errorText(error);
    status.className = "settings-status test-result error";
  }
}

async function testService(service) {
  const resultId = service === "rss" ? "test-rss" : `test-${service}`;
  setTestResult(resultId, "测试中…");
  try {
    const formId = service === "bark" ? "common-settings-form" : "connection-settings-form";
    const data = await requestJson(`/api/test/${service}`, {
      method: "POST",
      body: JSON.stringify(readSettingsForm(formId)),
    });
    const detail = service === "qbit"
      ? `版本：${data.version}`
      : service === "rss"
        ? `条目：${data.items}`
        : service === "mteam"
          ? `结果数：${data.total}`
          : "";
    setTestResult(resultId, detail ? `${data.message}（${detail}）` : data.message, true);
  } catch (error) {
    setTestResult(resultId, errorText(error), false);
  }
}

async function reannounceTasks(hashes, button = null) {
  if (!hashes.length) return;
  const originalText = button?.textContent;
  if (button) {
    button.disabled = true;
    button.textContent = "请求中…";
  }
  try {
    const result = await requestJson("/api/tasks/reannounce", {
      method: "POST",
      body: JSON.stringify({ hashes }),
    });
    state.selectedBrushHashes.clear();
    showToast(result.message || "已发送 reannounce 请求");
    await loadTasks();
  } catch (error) {
    notifyErrorToast(error);
  } finally {
    if (button) {
      button.textContent = originalText || "重新汇报 tracker";
      button.disabled = button.id === "brush-reannounce-selected"
        ? state.selectedBrushHashes.size === 0
        : false;
    }
  }
}

async function deleteTask(button) {
  const hash = button.dataset.hash;
  let deleteFiles = false;
  if (window.confirm("是否同时删除任务和文件？\n点击“确定”将删除文件。")) {
    deleteFiles = true;
  } else if (!window.confirm("改为仅删除任务并保留文件？")) {
    return;
  }
  try {
    await requestJson(`/api/tasks/${encodeURIComponent(hash)}`, {
      method: "DELETE",
      body: JSON.stringify({ delete_files: deleteFiles }),
    });
    showToast(deleteFiles ? "任务和文件删除请求已发送" : "任务删除请求已发送");
    await loadTasks();
  } catch (error) {
    notifyErrorToast(error);
  }
}

async function toggleBrush() {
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

async function toggleMagic() {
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

async function refreshMagic() {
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

function manualPreviewText(preview) {
  const current = preview.current || {};
  const after = preview.after || {};
  const lines = [
    "任务：" + (preview.name || preview.id || "—"),
    "大小：" + (preview.size_display || "—"),
    "预计 A：" + magicNumber(preview.candidate_a_estimate),
    "当前刷魔占用：" + (current.magic_used_display || "—"),
    "添加后刷魔占用：" + (after.magic_used_display || "—"),
    "当前刷魔空间上限：" + (current.magic_max_space_display || "—"),
    "当前 qBittorrent 剩余空间：" + (current.qbit_free_space_display || "—"),
    "添加后 qBittorrent 剩余空间：" + (after.qbit_free_space_display || "—"),
  ];
  if (preview.conflicts?.length) {
    lines.push("", "需要处理的限制：");
    for (const conflict of preview.conflicts) lines.push("· " + conflict.message);
  }
  const cleanup = preview.cleanup || {};
  if (cleanup.items?.length) {
    lines.push("", "删除预计任务并添加将删除：");
    for (const item of cleanup.items) {
      lines.push("· " + (item.name || item.mteam_id || item.hash) + "，" + (item.size_display || "—"));
    }
  }
  if (preview.new_max_space_gb !== null && preview.new_max_space_gb !== undefined) {
    lines.push("", "提高上限并添加后，刷魔空间上限为 " + preview.new_max_space_gb + " GiB。");
  }
  if (preview.status === "blocked") lines.push("", "当前设置下没有可执行的添加方案。");
  return lines.join("\n");
}

function openManualPreview(preview) {
  state.magicManualPreview = preview;
  const dialog = $("#magic-manual-dialog");
  $("#magic-manual-preview").textContent = manualPreviewText(preview);
  const options = preview.options || [];
  $("#magic-manual-confirm").hidden = preview.status !== "ready";
  $("#magic-manual-cleanup").hidden = !options.includes("cleanup");
  $("#magic-manual-expand").hidden = !options.includes("expand");
  if (preview.status === "ready") $("#magic-manual-cleanup").hidden = true;
  if (typeof dialog.showModal === "function") dialog.showModal();
  else dialog.hidden = false;
}

function closeManualPreview() {
  const dialog = $("#magic-manual-dialog");
  state.magicManualPreview = null;
  if (dialog.open && typeof dialog.close === "function") dialog.close();
  else dialog.hidden = true;
}

async function submitManualMagic(preview, mode) {
  const button = $("#add-manual-magic");
  const dialogButtons = [$("#magic-manual-cancel"), $("#magic-manual-confirm"), $("#magic-manual-cleanup"), $("#magic-manual-expand")];
  button.disabled = true;
  dialogButtons.forEach((item) => { if (item) item.disabled = true; });
  try {
    const data = await requestJson("/api/magic/add", {
      method: "POST",
      body: JSON.stringify({
        id: preview.id,
        confirmation_token: preview.preview_token || "",
        mode,
      }),
    });
    $("#magic-manual-id").value = "";
    closeManualPreview();
    showToast(data.message || "刷魔任务已添加");
    await loadTasks();
    await loadMagicStatus();
  } catch (error) {
    notifyErrorToast(error);
  } finally {
    button.disabled = false;
    dialogButtons.forEach((item) => { if (item) item.disabled = false; });
  }
}

async function addManualMagic() {
  const input = $("#magic-manual-id");
  const button = $("#add-manual-magic");
  const torrentId = input.value.trim();
  if (!/^\d+$/.test(torrentId)) {
    showToast("M-Team 种子 ID 必须是数字");
    input.focus();
    return;
  }
  button.disabled = true;
  try {
    const preview = await requestJson("/api/magic/add/preview", {
      method: "POST",
      body: JSON.stringify({ id: torrentId }),
    });
    openManualPreview(preview);
  } catch (error) {
    notifyErrorToast(error);
  } finally {
    button.disabled = false;
  }
}

async function migrateBrushCategory() {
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

async function addSearchResult(button) {
  const card = button.closest(".result-card");
  const category = card.querySelector(".search-category").value;
  button.disabled = true;
  try {
    const data = await requestJson("/api/tasks/add", {
      method: "POST",
      body: JSON.stringify({ id: button.dataset.id, category }),
    });
    showToast(data.already_exists ? "任务已经存在" : "种子已添加到 qBittorrent");
    button.textContent = data.already_exists ? "已存在" : "已添加";
    if (!data.already_exists) await loadTasks();
  } catch (error) {
    button.disabled = false;
    notifyErrorToast(error);
  }
}

function bindEvents() {
  const qbitDashboard = $("#qbit-dashboard");
  try {
    if (window.localStorage.getItem("qbit-dashboard-collapsed") === "true") {
      qbitDashboard.open = false;
    }
  } catch (_error) {
    // The panel remains usable when local storage is disabled.
  }
  qbitDashboard.addEventListener("toggle", () => {
    try {
      window.localStorage.setItem("qbit-dashboard-collapsed", String(!qbitDashboard.open));
    } catch (_error) {
      // Persisting the preference is optional.
    }
  });
  document.addEventListener("input", (event) => {
    const field = event.target.closest("[data-secret-name]");
    if (field) field.dataset.secretTouched = "true";
  });
  document.addEventListener("click", (event) => {
    const toggle = event.target.closest(".secret-toggle");
    if (toggle) toggleSecretField(toggle);
    const helpButton = event.target.closest(".help-trigger");
    if (helpButton) {
      const tip = helpButton.closest(".help-tip");
      alignHelpTip(tip);
      const open = tip.classList.toggle("is-open");
      helpButton.setAttribute("aria-expanded", String(open));
      document.querySelectorAll(".help-tip.is-open").forEach((other) => {
        if (other === tip) return;
        other.classList.remove("is-open");
        other.querySelector(".help-trigger")?.setAttribute("aria-expanded", "false");
      });
      return;
    }
    if (!event.target.closest(".help-tip")) {
      document.querySelectorAll(".help-tip.is-open").forEach((tip) => {
        tip.classList.remove("is-open");
        tip.querySelector(".help-trigger")?.setAttribute("aria-expanded", "false");
      });
    }
  });
  document.addEventListener("pointerover", (event) => {
    const helpButton = event.target.closest?.(".help-trigger");
    if (helpButton) alignHelpTip(helpButton.closest(".help-tip"));
  });
  document.addEventListener("focusin", (event) => {
    const helpButton = event.target.closest?.(".help-trigger");
    if (helpButton) alignHelpTip(helpButton.closest(".help-tip"));
  });
  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") return;
    document.querySelectorAll(".help-tip.is-open").forEach((tip) => {
      tip.classList.remove("is-open");
      tip.querySelector(".help-trigger")?.setAttribute("aria-expanded", "false");
    });
  });
  $("#account-info").addEventListener("click", (event) => {
    const button = event.target.closest(".masked-address, .privacy-reveal");
    if (!button) return;
    const revealed = button.classList.toggle("is-revealed");
    if (button.matches(".privacy-reveal")) {
      button.setAttribute("aria-expanded", String(revealed));
      button.setAttribute("aria-label", `${revealed ? "隐藏" : "显示"} UID`);
      button.title = revealed ? "点击隐藏 UID" : "点击显示 UID";
      return;
    }
    const family = button.dataset.family;
    button.setAttribute("aria-expanded", String(revealed));
    button.setAttribute("aria-label", `${revealed ? "隐藏" : "显示"}完整 ${family} 地址`);
    button.title = revealed ? "点击隐藏地址" : "点击显示完整地址";
  });
  $("#brush-task-prev").addEventListener("click", () => {
    state.brushTaskPage = Math.max(1, state.brushTaskPage - 1);
    refreshTaskGroup("brush");
  });
  $("#brush-task-next").addEventListener("click", () => {
    state.brushTaskPage += 1;
    refreshTaskGroup("brush");
  });
  $("#brush-task-page-size").addEventListener("change", (event) => {
    state.brushTaskPageSize = Number(event.target.value) || 10;
    state.brushTaskPage = 1;
    refreshTaskGroup("brush");
  });
  $("#brush-select-page").addEventListener("change", (event) => {
    const ordered = TaskSort.sortTasks(state.taskItems.brush || [], state.taskSort.brush);
    const start = (state.brushTaskPage - 1) * state.brushTaskPageSize;
    const visible = ordered.slice(start, start + state.brushTaskPageSize);
    for (const task of visible) {
      const hash = String(task.hash || "").toLowerCase();
      if (event.target.checked) state.selectedBrushHashes.add(hash);
      else state.selectedBrushHashes.delete(hash);
    }
    refreshTaskGroup("brush");
  });
  $("#brush-tasks-body").addEventListener("change", (event) => {
    const checkbox = event.target.closest(".brush-task-select");
    if (!checkbox) return;
    const hash = String(checkbox.dataset.hash || "").toLowerCase();
    if (checkbox.checked) state.selectedBrushHashes.add(hash);
    else state.selectedBrushHashes.delete(hash);
    updateBrushTaskSelectionUi();
  });
  $("#brush-reannounce-selected").addEventListener("click", (event) => {
    reannounceTasks([...state.selectedBrushHashes], event.currentTarget);
  });
  $("#brush-candidate-trigger").addEventListener("click", openBrushCandidateDialog);
  $("#brush-candidate-close").addEventListener("click", closeBrushCandidateDialog);
  $("#brush-candidate-done").addEventListener("click", closeBrushCandidateDialog);
  $("#brush-candidate-dialog").addEventListener("click", (event) => {
    if (event.target === event.currentTarget) closeBrushCandidateDialog();
  });
  document.querySelectorAll(".nav-button").forEach((button) => {
    button.addEventListener("click", () => switchView(button.dataset.view));
  });
  bindSortHandlers();
  $("#message-bell").addEventListener("click", () => setMessagePanelOpen(!state.messagePanelOpen));
  $("#message-close").addEventListener("click", () => setMessagePanelOpen(false));
  $("#message-refresh").addEventListener("click", () => loadMessages(1));
  $("#message-severity").addEventListener("change", (event) => {
    state.messageLevel = event.target.value;
    loadMessages(1);
  });
  $("#message-prev").addEventListener("click", () => loadMessages(state.messagePage - 1));
  $("#message-next").addEventListener("click", () => loadMessages(state.messagePage + 1));
  $("#message-list").addEventListener("click", (event) => {
    if (event.target.closest(".message-load-retry")) {
      loadMessages(1);
      return;
    }
    const item = event.target.closest(".message-item");
    if (item) openMessageDetail(item.dataset.messageId);
  });
  window.setInterval(updateRelativeMessageTimes, 30_000);
  $("#message-detail-close").addEventListener("click", closeMessageDetail);
  $("#message-detail-done").addEventListener("click", closeMessageDetail);
  $("#message-copy-stack").addEventListener("click", copyMessageStack);
  $("#refresh-account-info").addEventListener("click", () => loadAccountInfo({ forceRefresh: true }));
  $("#error-toasts").addEventListener("click", (event) => {
    const detail = event.target.closest(".error-toast-detail");
    if (detail?.dataset.messageId) openMessageDetail(detail.dataset.messageId);
  });
  document.addEventListener("click", (event) => {
    if (state.messagePanelOpen && !$("#message-center").contains(event.target)) setMessagePanelOpen(false);
  });
  $("#refresh-tasks").addEventListener("click", () => loadTasks({ refreshMTeam: true }));
  $("#toggle-brush").addEventListener("click", toggleBrush);
  $("#toggle-magic").addEventListener("click", toggleMagic);
  $("#refresh-magic").addEventListener("click", refreshMagic);
  $("#add-manual-magic").addEventListener("click", addManualMagic);
  $("#magic-manual-cancel").addEventListener("click", closeManualPreview);
  $("#magic-manual-confirm").addEventListener("click", () => {
    if (state.magicManualPreview) submitManualMagic(state.magicManualPreview, "keep");
  });
  $("#magic-manual-cleanup").addEventListener("click", () => {
    if (state.magicManualPreview) submitManualMagic(state.magicManualPreview, "cleanup");
  });
  $("#magic-manual-expand").addEventListener("click", () => {
    if (state.magicManualPreview) submitManualMagic(state.magicManualPreview, "expand");
  });
  $("#magic-manual-id").addEventListener("keydown", (event) => {
    if (event.key === "Enter") addManualMagic();
  });
  $("#magic-candidate-prev").addEventListener("click", () => {
    state.magicCandidatePage = Math.max(1, state.magicCandidatePage - 1);
    renderMagicCandidatePage();
  });
  $("#magic-candidate-next").addEventListener("click", () => {
    state.magicCandidatePage = Math.min(state.magicCandidatePages, state.magicCandidatePage + 1);
    renderMagicCandidatePage();
  });
  $("#migrate-brush-category").addEventListener("click", migrateBrushCategory);
  $("#refresh-categories").addEventListener("click", async () => {
    try {
      await loadCategories();
      showToast("分类已刷新");
    } catch (error) {
      notifyErrorToast(error);
    }
  });
  $("#search-prev").addEventListener("click", () => loadSearch(state.searchPage - 1));
  $("#search-next").addEventListener("click", () => loadSearch(state.searchPage + 1));
  $("#search-form").addEventListener("submit", (event) => {
    event.preventDefault();
    state.searchKeyword = $("#search-keyword").value.trim();
    state.searchPage = 1;
    if (state.searchKeyword) loadSearch(1);
  });
  $("#connection-settings-form").addEventListener("submit", saveSettings);
  $("#common-settings-form").addEventListener("submit", saveSettings);
  $("#brush-settings-form").addEventListener("submit", saveSettings);
  $("#magic-settings-form").addEventListener("submit", saveSettings);
  $("#auth-settings-form").addEventListener("submit", saveAuthSettings);
  $("#auth-login-form").addEventListener("submit", submitPasswordLogin);
  $("#auth-passkey-login").addEventListener("click", submitPasskeyLogin);
  $("#logout-button").addEventListener("click", logout);
  $("#auth-passkey-add").addEventListener("click", registerPasskey);
  $("#auth-passkey-list").addEventListener("click", (event) => {
    const button = event.target.closest(".auth-passkey-remove");
    if (button) removePasskey(button.dataset.id);
  });
  $("#auth-api-key-rotate").addEventListener("click", rotateServiceApiKey);
  $("#auth-api-key-copy").addEventListener("click", copyServiceApiKey);
  $("#magic-settings-form").elements.namedItem("magic_target_bonus").addEventListener("input", (event) => {
    $("#magic-target-output").textContent = event.target.value;
  });
  $("#common-settings-form").elements.namedItem("common_incomplete_timeout_same_as_free_time").addEventListener("change", syncIncompleteTimeoutField);
  document.querySelectorAll("[data-test]").forEach((button) => {
    button.addEventListener("click", () => testService(button.dataset.test));
  });
  ["#brush-tasks-body", "#magic-tasks-body", "#other-tasks-body"].forEach((selector) => $(selector).addEventListener("click", (event) => {
    const deleteButton = event.target.closest(".delete-task");
    const reannounceButton = event.target.closest(".reannounce-task");
    if (deleteButton) deleteTask(deleteButton);
    if (reannounceButton) reannounceTasks([reannounceButton.dataset.hash], reannounceButton);
  }));
  $("#search-results").addEventListener("click", (event) => {
    const button = event.target.closest(".add-search-result");
    if (button) addSearchResult(button);
  });
}

function setAuthTokens(tokens) {
  state.auth.apiKey = tokens.api_key || "";
  state.auth.csrfToken = tokens.csrf_token || "";
  state.auth.authenticated = true;
  state.auth.enabled = true;
  $("#auth-login-overlay").hidden = true;
  $("#logout-button").hidden = false;
  disconnectStatusEvents();
  connectStatusEvents();
  if (state.messagePanelOpen) loadMessages(1);
}

function showAuthLogin(note = "请输入用户名和密码。", isError = false) {
  const overlay = $("#auth-login-overlay");
  overlay.hidden = false;
  $("#auth-login-note").textContent = note;
  $("#auth-login-error").textContent = isError ? note : "";
  $("#logout-button").hidden = true;
  const canPasskey = state.auth.status.has_passkeys
    && state.auth.status.webauthn_available
    && window.isSecureContext
    && Boolean(navigator.credentials?.get);
  $("#auth-passkey-login").hidden = !canPasskey;
}

async function ensureAppStarted() {
  if (state.auth.booted) return;
  state.auth.booted = true;
  connectStatusEvents();
  window.setInterval(renderBrushCountdown, 1000);
  try {
    state.settings = await requestJson("/api/settings");
    fillSettings(state.settings);
  } catch (error) {
    notifyErrorToast(error);
  }
  try {
    await loadCategories();
  } catch (_error) {
    // The settings page remains available even while qBittorrent is offline.
  }
  await loadTasks({ refreshMTeam: true });
  window.setInterval(() => {
    if (!appAccessGranted()) return;
    if (state.currentView === "tasks") loadTasks();
    else if (!document.hidden && state.currentView === "common-settings") loadQbitFreeSpace();
  }, 15000);
  window.setInterval(() => {
    if (appAccessGranted() && !state.eventsConnected) {
      loadBrushStatus();
      loadMagicStatus();
    }
  }, 10000);
  window.setInterval(() => {
    if (appAccessGranted() && state.currentView === "tasks") loadMTeamInfo();
  }, 180000);
  window.addEventListener("focus", () => {
    if (appAccessGranted() && state.currentView === "tasks") loadTasks();
  });
  document.addEventListener("visibilitychange", () => {
    if (appAccessGranted() && !document.hidden && state.currentView === "tasks") loadTasks();
  });
}

function setTheme(theme, persist = true) {
  const selected = theme === "dark" ? "dark" : "light";
  const root = document.documentElement;
  if (root.dataset.theme !== selected) {
    root.classList.add("theme-transition");
    window.clearTimeout(state.themeTransitionTimer);
    state.themeTransitionTimer = window.setTimeout(() => {
      root.classList.remove("theme-transition");
      state.themeTransitionTimer = 0;
    }, 320);
  }
  root.dataset.theme = selected;
  if (persist) {
    try { localStorage.setItem("mt-helper-theme", selected); } catch (_error) {}
  }
  const button = $("#theme-toggle");
  if (button) {
    const dark = selected === "dark";
    button.textContent = dark ? "☀️ 日间模式" : "🌙 夜间模式";
    button.setAttribute("aria-label", dark ? "切换到日间模式" : "切换到夜间模式");
  }
}

function bindThemeToggle() {
  setTheme(document.documentElement.dataset.theme || "light", false);
  $("#theme-toggle").addEventListener("click", () => {
    const nextTheme = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
    setTheme(nextTheme);
  });
}

async function init() {
  bindThemeToggle();
  bindEvents();
  try {
    const authStatus = await requestJson("/api/auth/status", { allowNotFound: true });
    if (authStatus === null) {
      // Older server processes do not expose login routes. Login is opt-in,
      // so a missing capability must not lock the user out of the application.
      state.auth.status = { enabled: false, configured: false, has_passkeys: false };
      state.auth.enabled = false;
      state.auth.authenticated = false;
      $("#auth-login-overlay").hidden = true;
      $("#logout-button").hidden = true;
      await ensureAppStarted();
      return;
    }
    state.auth.status = authStatus;
    state.auth.enabled = state.auth.status.enabled === true;
    state.auth.configured = state.auth.status.configured === true;
    const session = await requestJson("/api/auth/session");
    if (session.enabled && session.authenticated) {
      setAuthTokens(session);
      await ensureAppStarted();
      return;
    }
    if (session.enabled) {
      showAuthLogin("请登录后使用管理界面。", false);
      return;
    }
    state.auth.enabled = false;
    state.auth.authenticated = false;
    $("#auth-login-overlay").hidden = true;
    $("#logout-button").hidden = true;
    await ensureAppStarted();
  } catch (error) {
    showAuthLogin("无法检查登录状态，请刷新页面后重试。", true);
    notifyErrorToast(error);
  }
}

async function submitPasswordLogin(event) {
  event?.preventDefault();
  const username = $("#auth-login-username").value.trim();
  const passwordField = $("#auth-login-password");
  const password = passwordField.value;
  $("#auth-login-error").textContent = "正在验证…";
  try {
    const result = await requestJson("/api/auth/login", {
      method: "POST",
      body: JSON.stringify({ username, password }),
    });
    state.auth.status.enabled = true;
    setAuthTokens(result);
    $("#auth-login-error").textContent = "";
    await ensureAppStarted();
  } catch (error) {
    const suffix = error.status === 429 ? `（请等待 ${error.retryAfter || 30} 秒）` : "";
    $("#auth-login-error").textContent = `${error.message}${suffix}`;
  } finally {
    passwordField.value = "";
    hideSecretField(passwordField);
  }
}

async function submitPasskeyLogin() {
  const username = $("#auth-login-username").value.trim();
  if (!username) {
    $("#auth-login-error").textContent = "请先填写用户名。";
    return;
  }
  if (!window.isSecureContext || !navigator.credentials?.get) {
    $("#auth-login-error").textContent = "通行密钥登录需要 HTTPS 或 localhost 安全上下文。";
    return;
  }
  try {
    $("#auth-login-error").textContent = "正在等待通行密钥…";
    const result = await requestJson("/api/auth/passkeys/login/options", {
      method: "POST",
      body: JSON.stringify({ username }),
    });
    const options = result.options;
    options.challenge = base64UrlToBuffer(options.challenge);
    for (const item of options.allowCredentials || []) {
      item.id = base64UrlToBuffer(item.id);
    }
    const credential = await navigator.credentials.get({ publicKey: options });
    const session = await requestJson("/api/auth/passkeys/login/verify", {
      method: "POST",
      body: JSON.stringify({ credential: serializeAssertion(credential) }),
    });
    setAuthTokens(session);
    await ensureAppStarted();
  } catch (error) {
    $("#auth-login-error").textContent = error.message || "通行密钥登录失败。";
  }
}

async function logout() {
  try {
    await requestJson("/api/auth/logout", { method: "POST", body: "{}" });
  } catch (_error) {
    // Clearing the local browser key is sufficient if the session already expired.
  }
  state.auth.apiKey = "";
  state.auth.csrfToken = "";
  state.auth.authenticated = false;
  disconnectStatusEvents();
  showAuthLogin("已退出登录。", false);
}

async function loadAuthSettings() {
  try {
    const settings = await requestJson("/api/auth/settings");
    const form = $("#auth-settings-form");
    form.elements.namedItem("enabled").checked = settings.enabled === true;
    form.elements.namedItem("username").value = settings.username || "";
    form.elements.namedItem("password").value = "";
    hideSecretField(form.elements.namedItem("username"));
    hideSecretField(form.elements.namedItem("password"));
    form.elements.namedItem("max_retries").value = settings.max_retries ?? 5;
    form.elements.namedItem("login_timeout_seconds").value = settings.login_timeout_seconds ?? 0;
    $("#auth-api-key-status").textContent = settings.api_key_configured
      ? "已生成服务 API key；明文不会再次显示。"
      : "尚未生成服务 API key。启用网页登录验证时会生成。";
    renderPasskeys(settings.passkeys || []);
    const canRegister = state.auth.status.webauthn_available
      && window.isSecureContext
      && Boolean(navigator.credentials?.create);
    $("#auth-passkey-add").disabled = !settings.enabled || !canRegister;
    if (!state.auth.status.webauthn_available) {
      $("#auth-passkey-status").textContent = "通行密钥依赖未安装。请安装 requirements-web.txt。";
    } else if (!window.isSecureContext) {
      $("#auth-passkey-status").textContent = "当前来源不是安全上下文；请使用 HTTPS 或 localhost。";
    } else {
      $("#auth-passkey-status").textContent = "当前浏览器支持安全上下文。";
    }
  } catch (error) {
    $("#auth-settings-status").textContent = error.message;
    $("#auth-settings-status").className = "test-result error";
  }
}

async function saveAuthSettings(event) {
  event.preventDefault();
  const form = event.currentTarget;
  const username = form.elements.namedItem("username").value.trim();
  const passwordField = form.elements.namedItem("password");
  const password = passwordField.value;
  const wasAuthenticated = state.auth.authenticated;
  const payload = {
    enabled: form.elements.namedItem("enabled").checked,
    username,
    password,
    max_retries: Number(form.elements.namedItem("max_retries").value),
    login_timeout_seconds: Number(form.elements.namedItem("login_timeout_seconds").value),
  };
  const status = $("#auth-settings-status");
  status.textContent = "正在保存…";
  status.className = "test-result";
  try {
    const result = await requestJson("/api/auth/configure", {
      method: "POST",
      body: JSON.stringify(payload),
    });
    const settings = result.settings;
    state.auth.enabled = settings.enabled === true;
    state.auth.configured = settings.configured === true;
    if (result.api_key) {
      $("#auth-api-key-once").value = result.api_key;
      hideSecretField($("#auth-api-key-once"));
      $("#auth-api-key-result").hidden = false;
    } else if (!settings.enabled) {
      $("#auth-api-key-once").value = "";
      $("#auth-api-key-result").hidden = true;
    }
    passwordField.value = "";
    hideSecretField(passwordField);
    hideSecretField(form.elements.namedItem("username"));
    status.textContent = "登录设置已保存";
    status.className = "test-result success";
    if (settings.enabled && !wasAuthenticated) {
      state.auth.status.enabled = true;
      $("#auth-login-username").value = username;
      if (password) {
        $("#auth-login-password").value = password;
        await submitPasswordLogin();
      } else {
        showAuthLogin("登录验证已启用，请重新登录。", false);
      }
    } else if (!settings.enabled) {
      state.auth.apiKey = "";
      state.auth.csrfToken = "";
      state.auth.authenticated = false;
      $("#logout-button").hidden = true;
      $("#auth-api-key-status").textContent = "登录验证已关闭，服务 API key 已撤销。";
    }
    if (settings.enabled) await loadAuthSettings();
  } catch (error) {
    status.textContent = error.message;
    status.className = "test-result error";
  }
}

function renderPasskeys(items) {
  const list = $("#auth-passkey-list");
  if (!items.length) {
    list.innerHTML = '<li class="task-meta">尚未注册通行密钥。</li>';
    return;
  }
  list.innerHTML = items.map((item) => `<li>
    <span>${escapeHtml(item.name || "通行密钥")}</span>
    <button class="button danger small auth-passkey-remove" type="button" data-id="${escapeHtml(item.id)}">删除</button>
  </li>`).join("");
}

function base64UrlToBuffer(value) {
  const normalized = String(value).replaceAll("-", "+").replaceAll("_", "/");
  const binary = atob(normalized + "=".repeat((4 - normalized.length % 4) % 4));
  return Uint8Array.from(binary, (character) => character.charCodeAt(0));
}

function bufferToBase64Url(value) {
  const bytes = new Uint8Array(value);
  let binary = "";
  for (let index = 0; index < bytes.length; index += 1) binary += String.fromCharCode(bytes[index]);
  return btoa(binary).replaceAll("+", "-").replaceAll("/", "_").replaceAll("=", "");
}

function serializeAssertion(credential) {
  return {
    id: credential.id,
    rawId: bufferToBase64Url(credential.rawId),
    type: credential.type,
    authenticatorAttachment: credential.authenticatorAttachment,
    clientExtensionResults: credential.getClientExtensionResults(),
    response: {
      authenticatorData: bufferToBase64Url(credential.response.authenticatorData),
      clientDataJSON: bufferToBase64Url(credential.response.clientDataJSON),
      signature: bufferToBase64Url(credential.response.signature),
      userHandle: credential.response.userHandle
        ? bufferToBase64Url(credential.response.userHandle)
        : null,
    },
  };
}

function serializeAttestation(credential) {
  return {
    id: credential.id,
    rawId: bufferToBase64Url(credential.rawId),
    type: credential.type,
    authenticatorAttachment: credential.authenticatorAttachment,
    clientExtensionResults: credential.getClientExtensionResults(),
    response: {
      attestationObject: bufferToBase64Url(credential.response.attestationObject),
      clientDataJSON: bufferToBase64Url(credential.response.clientDataJSON),
      transports: credential.response.getTransports?.() || [],
    },
  };
}

async function registerPasskey() {
  if (!window.isSecureContext || !navigator.credentials?.create) {
    $("#auth-passkey-status").textContent = "通行密钥注册需要 HTTPS 或 localhost 安全上下文。";
    return;
  }
  try {
    $("#auth-passkey-status").textContent = "请在浏览器提示中确认通行密钥…";
    const data = await requestJson("/api/auth/passkeys/register/options", {
      method: "POST",
      body: "{}",
    });
    const options = data.options;
    options.challenge = base64UrlToBuffer(options.challenge);
    options.user.id = base64UrlToBuffer(options.user.id);
    for (const item of options.excludeCredentials || []) item.id = base64UrlToBuffer(item.id);
    const credential = await navigator.credentials.create({ publicKey: options });
    const result = await requestJson("/api/auth/passkeys/register/verify", {
      method: "POST",
      body: JSON.stringify({
        name: $("#auth-passkey-name").value.trim(),
        credential: serializeAttestation(credential),
      }),
    });
    renderPasskeys(result.passkeys || []);
    state.auth.status.has_passkeys = true;
    $("#auth-passkey-status").textContent = "通行密钥已注册。";
  } catch (error) {
    $("#auth-passkey-status").textContent = error.message || "通行密钥注册失败。";
  }
}

async function removePasskey(id) {
  try {
    const result = await requestJson("/api/auth/passkeys/remove", {
      method: "POST",
      body: JSON.stringify({ id }),
    });
    renderPasskeys(result.passkeys || []);
    state.auth.status.has_passkeys = Boolean(result.passkeys?.length);
  } catch (error) {
    $("#auth-passkey-status").textContent = error.message;
  }
}

async function rotateServiceApiKey() {
  try {
    const result = await requestJson("/api/auth/api-key/rotate", {
      method: "POST",
      body: "{}",
    });
    $("#auth-api-key-once").value = result.api_key;
    hideSecretField($("#auth-api-key-once"));
    $("#auth-api-key-result").hidden = false;
    $("#auth-api-key-status").textContent = "API key 已轮换。旧 key 已撤销；新 key 只显示这一次。";
  } catch (error) {
    $("#auth-api-key-status").textContent = error.message;
  }
}

async function copyServiceApiKey() {
  const input = $("#auth-api-key-once");
  try {
    await navigator.clipboard.writeText(input.value);
  } catch (_error) {
    input.focus();
    input.select();
    document.execCommand("copy");
  }
  showToast("API key 已复制");
}

document.addEventListener("DOMContentLoaded", init);
