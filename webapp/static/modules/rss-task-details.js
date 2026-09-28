import { escapeHtml, formatBytes } from "./format.js";

function dateValue(value) {
  if (!value) return null;
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? null : date;
}

function relativeAge(addedAt, now) {
  const minutes = Math.floor(Math.max(0, now - addedAt.getTime()) / 60000);
  if (minutes < 60) return `${minutes}分钟前`;
  const hours = Math.floor(minutes / 60);
  return hours < 24 ? `${hours}小时前` : `${Math.floor(hours / 24)}天前`;
}

export function withLiveTaskDetails(items, liveTasks, observedAt) {
  const observed = dateValue(observedAt);
  if (!observed || !liveTasks.length) return items;
  const byHash = new Map();
  const byId = new Map();
  for (const task of liveTasks) {
    if (task.hash) byHash.set(String(task.hash).toLowerCase(), task);
    for (const match of String(task.name || "").matchAll(/\[(\d+)\]/g)) byId.set(match[1], task);
  }
  return items.map((item) => {
    if (item.result !== "existing") return item;
    const snapshot = item.existing_task || {};
    const task = byHash.get(String(snapshot.qbit_hash || "").toLowerCase()) || byId.get(String(item.torrent_id));
    if (!task || (dateValue(snapshot.observed_at)?.getTime() || 0) > observed.getTime()) return item;
    const addedAt = dateValue(Number(task.added_on) > 0 ? Number(task.added_on) * 1000 : null);
    return { ...item, existing_task: {
      ...snapshot,
      observed_at: observed.toISOString(),
      name: task.name,
      qbit_hash: task.hash,
      state: task.state,
      progress: Number.isFinite(Number(task.progress)) ? Number(task.progress) / 100 : null,
      added_at: addedAt ? addedAt.toISOString() : snapshot.added_at,
      added_at_source: addedAt ? "qBittorrent" : snapshot.added_at_source,
      uploaded_bytes: task.uploaded,
      downloaded_bytes: task.downloaded,
    } };
  });
}

export function renderExistingTask(item, { historical = false } = {}) {
  const task = item.existing_task;
  if (!task) return '<p class="task-meta">本轮未记录 qBittorrent 任务详情。</p>';
  const hasProgress = task.progress !== null && task.progress !== undefined && Number.isFinite(Number(task.progress));
  const progress = hasProgress ? Math.max(0, Math.min(100, Number(task.progress) * 100)) : null;
  const addedAt = dateValue(task.added_at);
  const observedAt = dateValue(task.observed_at);
  const asOf = historical ? observedAt?.getTime() : Date.now();
  const addedTime = addedAt
    ? `${addedAt.toLocaleString("zh-CN", { hour12: false })}${asOf ? `（${relativeAge(addedAt, asOf)}）` : ""}${task.added_at_source === "刷流记录" ? " · 刷流记录" : ""}` : "—";
  return `<div class="rss-existing-task">
    <div class="rss-existing-status"><span>${escapeHtml(task.state ? TaskSort.stateLabel(task.state) : "状态未知")}</span><span>${hasProgress ? `${progress.toFixed(1)}%` : "进度未知"}</span></div>
    ${hasProgress ? `<progress class="rss-existing-progress" max="100" value="${progress}" aria-label="${escapeHtml(item.name || "任务")}下载进度">${progress.toFixed(1)}%</progress>` : ""}
    <dl class="rss-existing-metrics">
      <div><dt>累计上传</dt><dd>${escapeHtml(formatBytes(task.uploaded_bytes))}</dd></div>
      <div><dt>累计下载</dt><dd>${escapeHtml(formatBytes(task.downloaded_bytes))}</dd></div>
      <div class="rss-existing-added"><dt>添加时间</dt><dd>${escapeHtml(addedTime)}</dd></div>
    </dl>
    ${observedAt ? `<small class="task-meta">数据读取于 ${escapeHtml(observedAt.toLocaleString("zh-CN", { hour12: false }))}</small>` : ""}
  </div>`;
}
