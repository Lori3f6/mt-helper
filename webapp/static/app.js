const state = {
  categories: [],
  accountLoading: false,
  brushLogHours: 24,
  brushLogPage: 1,
  brushLogPages: 0,
  brushLogsLoading: false,
  currentView: "tasks",
  examinationsLoading: false,
  searchPage: 1,
  searchPages: 0,
  searchKeyword: "",
  settings: {},
  tasksLoaded: false,
  tasksLoading: false,
  taskItems: { brush: [], other: [] },
  taskSort: { brush: { key: null, order: null }, other: { key: null, order: null } },
  brushStatusLoading: false,
};

const TASK_GROUPS = [
  { table: "brush", bodySelector: "#brush-tasks-body" },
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
  const response = await fetch(url, {
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    const error = new Error(data.error || `请求失败（HTTP ${response.status}）`);
    error.status = response.status;
    error.errorAt = data.error_at || "";
    error.traceId = data.trace_id || "";
    error.errorType = data.error_type || "";
    error.traceback = data.traceback || "";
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

function discountBadge(task) {
  if (!task.discount_display) return "";
  const label = task.discount_expired ? `${task.discount_display}已结束` : task.discount_display;
  const className = task.discount_expired ? "discount-expired" : "discount-active";
  return `<span class="discount-badge ${className}" title="M-Team 优惠状态">${escapeHtml(label)}</span>`;
}

function scoreText(value) {
  if (value === null || value === undefined || value === "") return "—";
  const amount = Number(value);
  if (!Number.isFinite(amount)) return "—";
  return Number.isInteger(amount) ? String(amount) : amount.toFixed(1);
}

function taskRow(task) {
    const hash = escapeHtml(task.hash);
    const progress = Math.max(0, Math.min(100, Number(task.progress || 0)));
    return `<tr>
      <td><div class="task-name">${escapeHtml(task.name)}${discountBadge(task)}</div><div class="task-meta">${hash}</div></td>
      <td class="task-score" title="与保种清理判定同一套算法，可据此设置最低收益分">${escapeHtml(scoreText(task.score))}</td>
      <td>${escapeHtml(TaskSort.stateLabel(task.state))}</td>
      <td>${progress.toFixed(1)}%<div class="progress"><span style="width:${progress}%"></span></div></td>
      <td>${escapeHtml(task.size_display)}</td>
      <td>${escapeHtml(formatSpeed(task.upspeed))}</td>
      <td>${escapeHtml(formatSpeed(task.dlspeed))}</td>
      <td>${escapeHtml(formatBytes(task.uploaded))}</td>
      <td>${escapeHtml(formatBytes(task.downloaded))}</td>
      <td><select class="task-category" data-hash="${hash}">${categoryOptions(task.category || "")}</select></td>
      <td><div class="actions">
        <button class="button secondary small save-category" data-hash="${hash}">保存分类</button>
        <button class="button danger small delete-task" data-hash="${hash}">删除</button>
      </div></td>
    </tr>`;
}

function renderTaskGroup(bodySelector, items, sortState) {
  const body = $(bodySelector);
  const ordered = TaskSort.sortTasks(items || [], sortState);
  if (!ordered.length) {
    body.innerHTML = '<tr><td colspan="11" class="empty">暂无任务。</td></tr>';
    return;
  }
  body.innerHTML = ordered.map(taskRow).join("");
}

function renderTasks(data) {
  state.taskItems.brush = data.brush_items || [];
  state.taskItems.other = data.other_items || [];
  $("#brush-task-count").textContent = `共 ${data.brush_total ?? state.taskItems.brush.length} 个`;
  $("#other-task-count").textContent = `（${data.other_total ?? state.taskItems.other.length} 个）`;
  renderTaskGroup("#brush-tasks-body", state.taskItems.brush, state.taskSort.brush);
  renderTaskGroup("#other-tasks-body", state.taskItems.other, state.taskSort.other);
}

function refreshTaskGroup(table) {
  const group = TASK_GROUPS.find((item) => item.table === table);
  if (!group) return;
  renderTaskGroup(group.bodySelector, state.taskItems[table], state.taskSort[table]);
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

function bindSortHandlers() {
  document.querySelectorAll("thead[data-sort-table]").forEach((thead) => {
    thead.addEventListener("click", (event) => {
      const th = event.target.closest("th[data-sort-key]");
      if (!th) return;
      const table = thead.dataset.sortTable;
      state.taskSort[table] = TaskSort.nextSortState(state.taskSort[table], th.dataset.sortKey);
      updateSortIndicators(table);
      refreshTaskGroup(table);
    });
  });
}

function formatLogTime(value) {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return String(value || "—");
  return date.toLocaleString("zh-CN", { hour12: false });
}

function logStatusLabel(status) {
  return { running: "运行中", success: "完成", stopped: "已停止", error: "错误" }[status] || status || "—";
}

function renderBrushLogs(data) {
  state.brushLogPage = Number(data.page || 1);
  state.brushLogPages = Number(data.total_pages || 0);
  const total = Number(data.total || 0);
  $("#brush-log-page").textContent = `第 ${state.brushLogPages ? state.brushLogPage : 0} / ${state.brushLogPages} 页（共 ${total} 条）`;
  $("#brush-log-prev").disabled = state.brushLogPage <= 1;
  $("#brush-log-next").disabled = !state.brushLogPages || state.brushLogPage >= state.brushLogPages;
  const body = $("#brush-logs-body");
  if (!data.items || !data.items.length) {
    body.innerHTML = '<tr><td colspan="4" class="empty">所选时间范围内没有日志。</td></tr>';
    return;
  }
  body.innerHTML = data.items.map((item) => {
    let type = "—";
    let detail = item.message || "";
    if (item.event_type === "cycle") {
      type = `刷流周期 · ${logStatusLabel(item.status)}`;
      detail = `新增 ${Number(item.added_count || 0)} 个，删除 ${Number(item.deleted_count || 0)} 个`;
      if (item.message) detail += `；${item.message}`;
    } else if (item.event_type === "added") {
      type = "新增任务";
      detail = `优惠：${item.discount_display || item.discount || "普通"}`;
      if (item.category) detail += `；分类：${item.category}`;
      if (item.size_display) detail += `；大小：${item.size_display}`;
    } else if (item.event_type === "deleted") {
      type = `${item.source || "刷流"} · 删除任务`;
      detail = item.reason || item.message || "未记录删除原因";
    }
    const task = item.name
      ? `<div class="task-name">${escapeHtml(item.name)}</div><div class="task-meta">M-Team ID：${escapeHtml(item.mteam_id || "—")}${item.qbit_hash ? ` · hash：${escapeHtml(item.qbit_hash)}` : ""}</div>`
      : "—";
    return `<tr>
      <td>${escapeHtml(formatLogTime(item.occurred_at))}</td>
      <td>${escapeHtml(type)}</td>
      <td>${task}</td>
      <td>${escapeHtml(detail)}</td>
    </tr>`;
  }).join("");
}

async function loadBrushLogs({ page = state.brushLogPage, hours = state.brushLogHours } = {}) {
  if (state.brushLogsLoading) return;
  state.brushLogsLoading = true;
  try {
    const query = new URLSearchParams({
      page: String(Math.max(1, page)),
      page_size: "20",
      hours: String(Math.max(1, hours)),
    });
    const data = await requestJson(`/api/brush/logs?${query}`);
    state.brushLogHours = Number(data.hours || hours);
    renderBrushLogs(data);
    showNotice("brush-logs-notice", "");
  } catch (error) {
    showNotice("brush-logs-notice", errorText(error), true);
    $("#brush-logs-body").innerHTML = '<tr><td colspan="4" class="empty">无法加载刷流日志。</td></tr>';
  } finally {
    state.brushLogsLoading = false;
  }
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
  return `<div class="examination-goal">
    <div class="examination-goal-heading"><span>${escapeHtml(label)}</span><span>${escapeHtml(formatter(current))} / ${escapeHtml(formatter(target))}</span></div>
    <div class="progress"><span style="width:${percent}%"></span></div>
  </div>`;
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

async function loadExaminations() {
  if (state.examinationsLoading) return;
  state.examinationsLoading = true;
  const panel = $("#examinations-panel");
  const notice = $("#examinations-notice");
  try {
    const data = await requestJson("/api/examinations");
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

function renderAccountInfo(data) {
  const panel = $("#account-info");
  const notice = $("#account-info-notice");
  const values = $("#account-info-values");
  panel.hidden = false;
  notice.hidden = true;
  notice.classList.remove("error");
  const shareRate = data.share_rate === null || data.share_rate === undefined || data.share_rate === ""
    ? "—"
    : String(data.share_rate);
  values.innerHTML = [
    `<span>用户名：${escapeHtml(data.username || "—")}</span>`,
    `<span>魔力值：${escapeHtml(formatAccountNumber(data.bonus))}</span>`,
    `<span>分享率：${escapeHtml(shareRate)}</span>`,
    `<span>上传量：${escapeHtml(formatAccountBytes(data.uploaded))}</span>`,
    `<span>下载量：${escapeHtml(formatAccountBytes(data.downloaded))}</span>`,
    `<span>当前活动：上传 ↑${escapeHtml(formatAccountNumber(data.uploading))} 下载 ↓${escapeHtml(formatAccountNumber(data.downloading))}</span>`,
  ].join("");
}

async function loadAccountInfo() {
  if (state.accountLoading) return;
  state.accountLoading = true;
  const panel = $("#account-info");
  const notice = $("#account-info-notice");
  try {
    const data = await requestJson("/api/account");
    renderAccountInfo(data);
  } catch (error) {
    panel.hidden = true;
    notice.hidden = false;
    notice.textContent = errorText(error);
    notice.classList.add("error");
    $("#account-info-values").innerHTML = "";
  } finally {
    state.accountLoading = false;
  }
}

function loadMTeamInfo() {
  return Promise.all([loadExaminations(), loadAccountInfo()]);
}

async function loadBrushStatus() {
  if (state.brushStatusLoading) return;
  state.brushStatusLoading = true;
  try {
    const data = await requestJson("/api/brush/status");
    const status = data.running ? "正在运行" : data.enabled ? "已启用，等待下一轮" : "已关闭";
    let detail = data.last_message ? `；${data.last_message}` : "";
    if (data.last_error) {
      detail += `\n${errorText({
        message: data.last_error,
        errorAt: data.last_error_at,
        traceId: data.last_trace_id,
        errorType: data.last_error_type,
        traceback: data.last_traceback,
      })}`;
    }
    $("#brush-status-text").textContent = `${status}${detail}`;
    $("#brush-count").textContent = `已追踪 ${data.tracked_count || 0} 个任务`;
    const startButton = $("#start-brush");
    const stopButton = $("#stop-brush");
    if (startButton) {
      startButton.disabled = data.enabled || data.running;
    }
    if (stopButton) {
      stopButton.disabled = !data.enabled && !data.running;
    }
  } catch (error) {
    $("#brush-status-text").textContent = errorText(error);
  } finally {
    state.brushStatusLoading = false;
  }
}

async function loadTasks({ refreshMTeam = false } = {}) {
  if (state.tasksLoading) return;
  state.tasksLoading = true;
  const logLoad = loadBrushLogs();
  if (!state.tasksLoaded) showNotice("tasks-notice", "正在加载任务…");
  const mteamLoad = refreshMTeam ? loadMTeamInfo() : Promise.resolve();
  try {
    const data = await requestJson("/api/tasks?page=1&page_size=100");
    renderTasks(data);
    await loadBrushStatus();
    state.tasksLoaded = true;
    showNotice("tasks-notice", "");
  } catch (error) {
    showNotice("tasks-notice", errorText(error), true);
    $("#brush-tasks-body").innerHTML = '<tr><td colspan="11" class="empty">无法加载任务，请检查设置和 qBittorrent 状态。</td></tr>';
    $("#other-tasks-body").innerHTML = '<tr><td colspan="11" class="empty">无法加载任务，请检查设置和 qBittorrent 状态。</td></tr>';
  } finally {
    state.tasksLoading = false;
  }
  await mteamLoad;
  await logLoad;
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

function readSettingsForm() {
  const form = $("#settings-form");
  const clearSecrets = [];
  if (form.clear_qbit_username.checked) clearSecrets.push("qbit_username");
  if (form.clear_qbit_password.checked) clearSecrets.push("qbit_password");
  if (form.clear_qbit_api_key.checked) clearSecrets.push("qbit_api_key");
  if (form.clear_mt_api_key.checked) clearSecrets.push("mt_api_key");
  return {
    qbit_url: form.qbit_url.value.trim(),
    qbit_username: form.qbit_username.value,
    qbit_password: form.qbit_password.value,
    qbit_api_key: form.qbit_api_key.value,
    qbit_default_category: form.qbit_default_category.value.trim(),
    qbit_default_tags: form.qbit_default_tags.value.trim(),
    qbit_verify_cert: form.qbit_verify_cert.checked,
    mt_host: form.mt_host.value.trim(),
    mt_api_key: form.mt_api_key.value,
    mt_rss_url_brush: form.mt_rss_url_brush.value.trim(),
    mt_rss_url_movie: form.mt_rss_url_movie.value.trim(),
    use_ipv6_download: form.use_ipv6_download.checked,
    brush_enabled: form.brush_enabled.checked,
    brush_interval_seconds: form.brush_interval_seconds.value,
    brush_category: form.brush_category.value.trim(),
    brush_tags: form.brush_tags.value.trim(),
    brush_save_path: form.brush_save_path.value.trim(),
    brush_torrent_dir: form.brush_torrent_dir.value.trim(),
    brush_min_torrent_size_gb: form.brush_min_torrent_size_gb.value,
    brush_max_torrent_size_gb: form.brush_max_torrent_size_gb.value,
    brush_seed_free_time_hours: form.brush_seed_free_time_hours.value,
    brush_seed_publish_before_hours: form.brush_seed_publish_before_hours.value,
    brush_incomplete_timeout_hours: form.brush_incomplete_timeout_hours.value,
    brush_incomplete_timeout_same_as_free_time: form.brush_incomplete_timeout_same_as_free_time.checked,
    brush_delete_unfinished_not_free: form.brush_delete_unfinished_not_free.checked,
    brush_downloaders_to_seeders_ratio: form.brush_downloaders_to_seeders_ratio.value,
    brush_disk_space_limit_gb: form.brush_disk_space_limit_gb.value,
    brush_max_unfinished_downloads: form.brush_max_unfinished_downloads.value,
    brush_api_request_delay_min: form.brush_api_request_delay_min.value,
    brush_api_request_delay_max: form.brush_api_request_delay_max.value,
    brush_retention_downloaders_to_seeders_ratio: form.brush_retention_downloaders_to_seeders_ratio.value,
    brush_retention_upload_mb_per_hour: form.brush_retention_upload_mb_per_hour.value,
    brush_retention_min_seeding_hours: form.brush_retention_min_seeding_hours.value,
    brush_retention_stall_dl_minutes: form.brush_retention_stall_dl_minutes.value,
    brush_retention_stall_dl_cooldown_hours: form.brush_retention_stall_dl_cooldown_hours.value,
    brush_score_min: form.brush_score_min.value,
    brush_delivery_baseline_percent: form.brush_delivery_baseline_percent.value,
    brush_score_min_minutes: form.brush_score_min_minutes.value,
    brush_max_score_deletes_per_cycle: form.brush_max_score_deletes_per_cycle.value,
    brush_log_retention_days: form.brush_log_retention_days.value,
    clear_secrets: clearSecrets,
  };
}

function fillSettings(data) {
  const form = $("#settings-form");
  for (const name of [
    "qbit_url", "qbit_default_category", "qbit_default_tags", "mt_host", "mt_rss_url_brush", "mt_rss_url_movie",
    "brush_interval_seconds", "brush_category", "brush_tags", "brush_save_path", "brush_torrent_dir",
    "brush_min_torrent_size_gb", "brush_max_torrent_size_gb", "brush_seed_free_time_hours",
    "brush_seed_publish_before_hours", "brush_incomplete_timeout_hours", "brush_downloaders_to_seeders_ratio", "brush_disk_space_limit_gb",
    "brush_max_unfinished_downloads", "brush_api_request_delay_min", "brush_api_request_delay_max",
    "brush_retention_downloaders_to_seeders_ratio", "brush_retention_upload_mb_per_hour",
    "brush_retention_min_seeding_hours", "brush_retention_stall_dl_minutes", "brush_retention_stall_dl_cooldown_hours",
    "brush_score_min", "brush_score_min_minutes", "brush_max_score_deletes_per_cycle",
    "brush_delivery_baseline_percent",
    "brush_log_retention_days",
  ]) {
    if (data[name] !== undefined) form[name].value = data[name] ?? "";
  }
  form.qbit_verify_cert.checked = data.qbit_verify_cert !== false;
  form.use_ipv6_download.checked = data.use_ipv6_download === true;
  form.brush_enabled.checked = data.brush_enabled === true;
  form.brush_incomplete_timeout_same_as_free_time.checked = data.brush_incomplete_timeout_same_as_free_time !== false;
  form.brush_delete_unfinished_not_free.checked = data.brush_delete_unfinished_not_free !== false;
  syncIncompleteTimeoutField();
  const status = data.secret_status || {};
  form.qbit_username.placeholder = status.qbit_username ? "已保存，留空保持不变" : "尚未设置";
  form.qbit_password.placeholder = status.qbit_password ? "已保存，留空保持不变" : "尚未设置";
  form.qbit_api_key.placeholder = status.qbit_api_key ? "已保存，留空保持不变" : "尚未设置";
  form.mt_api_key.placeholder = status.mt_api_key ? "已保存，留空保持不变" : "尚未设置";
}

function syncIncompleteTimeoutField() {
  const form = $("#settings-form");
  if (!form) return;
  const sameAsFreeTime = form.brush_incomplete_timeout_same_as_free_time.checked;
  form.brush_incomplete_timeout_hours.disabled = sameAsFreeTime;
  form.brush_incomplete_timeout_hours.required = !sameAsFreeTime;
}

async function saveSettings(event) {
  event.preventDefault();
  const statuses = document.querySelectorAll(".settings-status");
  statuses.forEach((status) => {
    status.textContent = "正在保存…";
    status.className = "settings-status test-result";
  });
  try {
    state.settings = await requestJson("/api/settings", {
      method: "POST",
      body: JSON.stringify(readSettingsForm()),
    });
    fillSettings(state.settings);
    $("#settings-form").qbit_password.value = "";
    $("#settings-form").qbit_api_key.value = "";
    $("#settings-form").mt_api_key.value = "";
    statuses.forEach((status) => {
      status.textContent = "设置已保存";
      status.className = "settings-status test-result success";
    });
    showToast("设置已保存");
    await loadCategories();
    await loadBrushStatus();
  } catch (error) {
    statuses.forEach((status) => {
      status.textContent = errorText(error);
      status.className = "settings-status test-result error";
    });
  }
}

async function testService(service) {
  const resultId = service === "rss" ? "test-rss" : `test-${service}`;
  setTestResult(resultId, "测试中…");
  try {
    const data = await requestJson(`/api/test/${service}`, {
      method: "POST",
      body: JSON.stringify(readSettingsForm()),
    });
    const detail = service === "qbit" ? `版本：${data.version}` : service === "rss" ? `条目：${data.items}` : `结果数：${data.total}`;
    setTestResult(resultId, `${data.message}（${detail}）`, true);
  } catch (error) {
    setTestResult(resultId, errorText(error), false);
  }
}

async function saveTaskCategory(button) {
  const row = button.closest("tr");
  const select = row.querySelector(".task-category");
  try {
    await requestJson(`/api/tasks/${encodeURIComponent(button.dataset.hash)}/category`, {
      method: "POST",
      body: JSON.stringify({ category: select.value }),
    });
    showToast("分类更新成功");
  } catch (error) {
    showToast(errorText(error));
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
    showToast(errorText(error));
  }
}

async function startBrush() {
  try {
    const data = await requestJson("/api/brush/start", { method: "POST", body: "{}" });
    showToast(data.message || "刷流已开始");
    await loadBrushStatus();
  } catch (error) {
    showToast(errorText(error));
  }
}

async function stopBrush() {
  try {
    const data = await requestJson("/api/brush/stop", { method: "POST", body: "{}" });
    showToast(data.message || "刷流已停止");
    await loadBrushStatus();
  } catch (error) {
    showToast(errorText(error));
  }
}

async function migrateBrushCategory() {
  const category = $("#settings-form").brush_category.value.trim();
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
  } catch (error) {
    button.disabled = false;
    showToast(errorText(error));
  }
}

function bindEvents() {
  document.querySelectorAll(".nav-button").forEach((button) => {
    button.addEventListener("click", () => switchView(button.dataset.view));
  });
  bindSortHandlers();
  $("#refresh-tasks").addEventListener("click", () => loadTasks({ refreshMTeam: true }));
  $("#refresh-brush-logs").addEventListener("click", () => loadBrushLogs({ page: 1 }));
  $("#brush-log-hours").addEventListener("change", (event) => {
    state.brushLogHours = Number(event.target.value) || 24;
    loadBrushLogs({ page: 1, hours: state.brushLogHours });
  });
  $("#brush-log-prev").addEventListener("click", () => loadBrushLogs({ page: state.brushLogPage - 1 }));
  $("#brush-log-next").addEventListener("click", () => loadBrushLogs({ page: state.brushLogPage + 1 }));
  $("#start-brush").addEventListener("click", startBrush);
  $("#stop-brush").addEventListener("click", stopBrush);
  $("#migrate-brush-category").addEventListener("click", migrateBrushCategory);
  $("#refresh-categories").addEventListener("click", async () => {
    try {
      await loadCategories();
      showToast("分类已刷新");
    } catch (error) {
      showToast(errorText(error));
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
  $("#settings-form").addEventListener("submit", saveSettings);
  $("#settings-form").brush_incomplete_timeout_same_as_free_time.addEventListener("change", syncIncompleteTimeoutField);
  document.querySelectorAll("[data-test]").forEach((button) => {
    button.addEventListener("click", () => testService(button.dataset.test));
  });
  ["#brush-tasks-body", "#other-tasks-body"].forEach((selector) => $(selector).addEventListener("click", (event) => {
    const categoryButton = event.target.closest(".save-category");
    const deleteButton = event.target.closest(".delete-task");
    if (categoryButton) saveTaskCategory(categoryButton);
    if (deleteButton) deleteTask(deleteButton);
  }));
  $("#search-results").addEventListener("click", (event) => {
    const button = event.target.closest(".add-search-result");
    if (button) addSearchResult(button);
  });
}

async function init() {
  bindEvents();
  try {
    state.settings = await requestJson("/api/settings");
    fillSettings(state.settings);
  } catch (error) {
    showToast(errorText(error));
  }
  try {
    await loadCategories();
  } catch (_error) {
    // The settings page remains available even while qBittorrent is offline.
  }
  await loadTasks({ refreshMTeam: true });
  window.setInterval(() => {
    if (state.currentView === "tasks") loadTasks();
  }, 3000);
  window.setInterval(() => {
    if (state.currentView === "tasks") loadMTeamInfo();
  }, 180000);
}

document.addEventListener("DOMContentLoaded", init);
