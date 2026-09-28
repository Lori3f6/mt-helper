import { escapeHtml, formatBytes, formatDuration, formatSpeed } from "./format.js";

function known(value) {
  return value !== null && value !== undefined && value !== "";
}

function amount(value, digits = 0) {
  return known(value) && Number.isFinite(Number(value)) ? Number(value).toFixed(digits) : "—";
}

function dateTime(value) {
  if (!known(value)) return "—";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "—" : date.toLocaleString("zh-CN", { hour12: false });
}

function duration(value) {
  return known(value) ? formatDuration(value) : "—";
}

function fields(items) {
  return `<dl class="deletion-detail-grid">${items.map(([label, value]) => `<div><dt>${escapeHtml(label)}</dt><dd>${escapeHtml(value ?? "—")}</dd></div>`).join("")}</dl>`;
}

export function renderDeletionReport(container, message) {
  const payload = message.payload || {};
  const snapshot = payload.task_snapshot;
  const task = snapshot || payload;
  const addedAt = dateTime(task.added_at);
  const progress = known(task.progress) ? `${amount(Number(task.progress) * 100, 2)}%` : "—";
  const fileAction = typeof task.delete_files === "boolean"
    ? task.delete_files ? "删除任务及文件" : "仅删除任务，保留文件" : "未记录";
  const hourlyUpload = known(task.upload_bytes_per_hour) ? `${formatBytes(task.upload_bytes_per_hour)}/小时` : "—";
  container.innerHTML = `<h3>删除前的任务信息</h3>
    ${snapshot ? `<p class="task-meta">数据采集于 ${escapeHtml(dateTime(task.observed_at))}</p>` : '<p class="notice warning">该历史通知未保存删除前的任务快照，缺失数据无法补全。</p>'}
    <dl class="deletion-detail-identity">
      <dt>任务名称</dt><dd>${escapeHtml(task.name || "未知任务")}</dd>
      <dt>删除原因</dt><dd>${escapeHtml(payload.reason || message.details || message.message || "未记录")}</dd>
    </dl>
    ${fields([
      ["添加时间", `${addedAt}${task.added_at_source === "刷流记录" ? "（刷流记录）" : ""}`],
      ["已加入时长", duration(task.age_seconds)],
      ["进度", progress],
      ["任务状态", task.state ? TaskSort.stateLabel(task.state) : "—"],
      ["文件处理", fileAction],
      ["做种时长", duration(task.seeding_seconds)],
    ])}
    <h3>下载与上传</h3>
    ${fields([
      ["累计下载", formatBytes(task.downloaded_bytes)],
      ["累计上传", formatBytes(task.uploaded_bytes)],
      ["下载速度", formatSpeed(task.download_speed)],
      ["上传速度", formatSpeed(task.upload_speed)],
      ["种子大小", formatBytes(task.size_bytes)],
      ["已完成数据", formatBytes(task.completed_bytes)],
      ["剩余下载", formatBytes(task.remaining_bytes)],
      ["分享率", amount(task.share_ratio, 2)],
      ["近期每小时上传量", hourlyUpload],
      ["收益分", amount(task.score, 1)],
    ])}
    <h3>Peers / Seeders</h3>
    ${fields([
      ["已连接 Peers（下载者）", amount(task.connected_peers)],
      ["已连接 Seeders（做种者）", amount(task.connected_seeders)],
      ["Tracker 下载者总数", amount(task.swarm_peers)],
      ["Tracker 做种者总数", amount(task.swarm_seeders)],
    ])}
    ${snapshot && !task.swarm_counts_available ? '<p class="task-meta">Tracker 总数尚未确认。</p>' : ""}
    ${fields([
      ["M-Team ID", task.mteam_id || "—"],
      ["分类", task.category || (snapshot ? "未分类" : "—")],
      ["优惠", task.discount || "—"],
    ])}
    <dl class="deletion-detail-identity"><dt>qBittorrent Hash</dt><dd>${escapeHtml(task.qbit_hash || "—")}</dd></dl>`;
}
