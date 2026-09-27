import { escapeHtml } from "./format.js";

const rendered = new WeakMap();
const labels = {
  pending: "待处理", checking: "判断中", qualified: "待添加", adding: "添加中",
  added: "已添加", not_qualified: "未添加", failed: "失败", skipped: "已跳过",
};

function row(item) {
  const result = Object.hasOwn(labels, item.result) ? item.result : "pending";
  const retry = Number(item.retry_count) > 0
    ? ` · 重试 ${Number(item.retry_count)}/${Number(item.retry_total) || 3}` : "";
  return `<li class="cycle-result-row">
    <div class="cycle-result-heading"><strong>${escapeHtml(item.name || "未知名称")}</strong><span class="cycle-result-badge ${result}">${labels[result]}</span></div>
    <div class="task-meta">${item.position ? `#${Number(item.position)} · ` : ""}ID ${escapeHtml(item.torrent_id || "—")}${escapeHtml(retry)}</div>
    <p>${escapeHtml(item.reason || (result === "pending" ? "等待筛选" : "未记录原因"))}</p>
  </li>`;
}

export function renderCycleReport(container, report, { historical = false } = {}) {
  if (!container) return;
  const signature = JSON.stringify([report, historical]);
  if (rendered.get(container) === signature) return;
  rendered.set(container, signature);
  const items = Array.isArray(report?.items) ? report.items : [];
  const added = items.filter((item) => item.result === "added");
  const remaining = items.filter((item) => item.result !== "added");
  const waiting = remaining.filter((item) => ["pending", "checking", "qualified", "adding"].includes(item.result)).length;
  const status = { running: "进行中", success: "已结束", stopped: "已停止", error: "异常中止" }[report?.status] || (historical ? "历史记录" : "尚未开始");
  const empty = historical && !report
    ? "该历史记录未保存完整候选明细。新刷流周期会记录每项任务及理由。"
    : report?.reason || "尚未读取本轮 RSS 候选。";
  container.innerHTML = `<div class="cycle-report-summary"><span>${status}</span><span>共 ${items.length} 项</span>${waiting ? `<span>待处理 ${waiting} 项</span>` : ""}</div>
    <p class="task-meta">${escapeHtml(empty)}</p>
    <section class="cycle-result-group"><h3>本次已添加 <span>${added.length}</span></h3>
      ${added.length ? `<ol class="cycle-result-list">${added.map(row).join("")}</ol>` : '<p class="cycle-result-empty">暂无已添加任务</p>'}</section>
    <section class="cycle-result-group"><h3>本次未添加 <span>${remaining.length}</span></h3>
      ${remaining.length ? `<ol class="cycle-result-list">${remaining.map(row).join("")}</ol>` : '<p class="cycle-result-empty">暂无未添加任务</p>'}</section>`;
}
