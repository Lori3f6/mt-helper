import { escapeHtml } from "./format.js";
import { renderExistingTask, withLiveTaskDetails } from "./rss-task-details.js";

const rendered = new WeakMap();
const labels = {
  pending: "待处理", checking: "判断中", qualified: "待添加", adding: "添加中",
  added: "已添加", not_qualified: "未添加", failed: "失败", skipped: "已跳过",
  existing: "已存在",
};

function candidateInfo(item) {
  let result = Object.hasOwn(labels, item.result) ? item.result : "pending";
  let reason = String(item.reason || (result === "pending" ? "等待筛选" : "未记录原因"));
  // Recognize the explicit reasons persisted before existing tasks had their own outcome.
  if (result === "not_qualified" && ["已经在 qBittorrent 任务列表", "已经加入刷流"].includes(reason)) result = "existing";
  const legacyCache = reason.match(/^缓存判定（([\s\S]*)）$/);
  if (legacyCache) reason = legacyCache[1];
  // Cached judgments and historical notifications may use the old precision.
  reason = reason.replace(/下载\/做种 (\d+(?:\.\d+)?(?:e[+-]?\d+)?)/g, (match, value) =>
    Number.isFinite(Number(value)) ? `下载/做种 ${Number(value).toFixed(3)}` : match);
  const qualified = result === "existing" ? null
    : typeof item.qualified === "boolean" ? item.qualified
      : ["qualified", "adding", "added"].includes(result) ? true
        : result === "not_qualified" ? false : null;
  return { result, reason, qualified, cached: Boolean(item.cached || legacyCache) };
}

export function renderCandidateJudgment(item, { includeStatus = false } = {}) {
  const { result, reason, qualified, cached } = candidateInfo(item);
  const badges = [];
  if (qualified !== null) badges.push(`<span class="cycle-result-badge ${qualified ? "qualified" : "not_qualified"}">${qualified ? "符合" : "不符合"}</span>`);
  if (cached) badges.push('<span class="cycle-result-badge cached">缓存</span>');
  if (includeStatus && !["qualified", "not_qualified"].includes(result)) badges.push(`<span class="cycle-result-badge ${result}">${labels[result]}</span>`);
  return `<span class="cycle-judgment">${badges.join("")}<span>${escapeHtml(reason)}</span></span>`;
}

function row(item, options) {
  const { result } = candidateInfo(item);
  const retry = Number(item.retry_count) > 0
    ? ` · 重试 ${Number(item.retry_count)}/${Number(item.retry_total) || 3}` : "";
  return `<li class="cycle-result-row">
    <div class="cycle-result-heading"><strong>${escapeHtml(item.name || "未知名称")}</strong><span class="cycle-result-badge ${result}">${labels[result]}</span></div>
    <div class="task-meta">${item.position ? `#${Number(item.position)} · ` : ""}ID ${escapeHtml(item.torrent_id || "—")}${escapeHtml(retry)}</div>
    <p>${renderCandidateJudgment(item)}</p>
    ${result === "existing" ? renderExistingTask(item, options) : ""}
  </li>`;
}

export function renderCycleReport(container, report, { historical = false, liveTasks = [], liveTasksAt = null } = {}) {
  if (!container) return;
  const originalItems = Array.isArray(report?.items) ? report.items : [];
  const items = historical ? originalItems : withLiveTaskDetails(originalItems, liveTasks, liveTasksAt);
  const signature = JSON.stringify([{ ...report, items }, historical, historical ? null : Math.floor(Date.now() / 60000)]);
  const previous = rendered.get(container);
  if (previous?.signature === signature) return;
  const existingDetails = container.querySelector("[data-cycle-existing]");
  const runKey = `${report?.site_id || ""}/${report?.run_id || ""}`;
  const sameRun = previous?.runKey === runKey;
  const existingOpen = sameRun && Boolean(existingDetails?.open);
  const restoreFocus = sameRun && existingDetails?.querySelector("summary") === document.activeElement;
  rendered.set(container, { signature, runKey });
  const added = items.filter((item) => item.result === "added");
  const existing = items.filter((item) => candidateInfo(item).result === "existing");
  const remaining = items.filter((item) => item.result !== "added" && candidateInfo(item).result !== "existing");
  const waiting = remaining.filter((item) => ["pending", "checking", "qualified", "adding"].includes(item.result)).length;
  const status = { running: "进行中", success: "已结束", stopped: "已停止", error: "异常中止" }[report?.status] || (historical ? "历史记录" : "尚未开始");
  const empty = historical && !report
    ? "该历史记录未保存完整候选明细。新刷流周期会记录每项任务及理由。"
    : report?.reason || "尚未读取本轮 RSS 候选。";
  container.innerHTML = `<div class="cycle-report-summary"><span>${status}</span><span>共 ${items.length} 项</span>${waiting ? `<span>待处理 ${waiting} 项</span>` : ""}</div>
    <p class="task-meta">${escapeHtml(empty)}</p>
    <section class="cycle-result-group"><h3>本次已添加 <span>${added.length}</span></h3>
      ${added.length ? `<ol class="cycle-result-list">${added.map((item) => row(item, { historical })).join("")}</ol>` : '<p class="cycle-result-empty">暂无已添加任务</p>'}</section>
    <section class="cycle-result-group"><h3>本次未添加 <span>${remaining.length}</span></h3>
      ${remaining.length ? `<ol class="cycle-result-list">${remaining.map((item) => row(item, { historical })).join("")}</ol>` : '<p class="cycle-result-empty">暂无未添加任务</p>'}</section>
    <details class="cycle-result-group cycle-existing-group" data-cycle-existing${existingOpen ? " open" : ""}>
      <summary>已存在 <span>${existing.length}</span></summary>
      ${existing.length ? `<ol class="cycle-result-list">${existing.map((item) => row(item, { historical })).join("")}</ol>` : '<p class="cycle-result-empty">暂无已存在任务</p>'}</details>`;
  if (restoreFocus) container.querySelector("[data-cycle-existing] summary")?.focus({ preventScroll: true });
}
