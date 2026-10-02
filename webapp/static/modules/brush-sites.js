import { $ } from "./dom.js";
import { formatBytes, formatSpeed } from "./format.js";
import { state } from "./state.js";

export const DEFAULT_BRUSH_SITE_ID = "mteam-default";

export function sortBrushSites(sites) {
  return [...sites].sort((a, b) => Number(a.enabled === false) - Number(b.enabled === false));
}

export function taskSiteId(task) {
  return String(task.site_id || DEFAULT_BRUSH_SITE_ID);
}

export function brushTasksForSite(siteId = state.brushTaskSiteId) {
  return state.taskItems.brush.filter((task) => taskSiteId(task) === siteId);
}

export function brushSites() {
  const sites = state.brushSites.length || state.brushSitesReceivedAt ? [...state.brushSites] : [
    { site_id: DEFAULT_BRUSH_SITE_ID, site_name: "M-Team" },
  ];
  // Tasks can arrive before the first status event or a newly created site's status.
  for (const task of state.taskItems.brush) {
    const siteId = taskSiteId(task);
    if (!sites.some((site) => site.site_id === siteId)) {
      sites.push({ site_id: siteId, site_name: task.site_name || siteId, enabled: false, deleted: task.site_deleted === true });
    }
  }
  return sortBrushSites(sites);
}

export function ensureBrushTaskSite() {
  const sites = brushSites();
  if (!sites.some((site) => site.site_id === state.brushTaskSiteId)) {
    if (!state.brushSites.length) return; // Preserve a saved selection until status arrives.
    state.brushTaskSiteId = sites[0]?.site_id || DEFAULT_BRUSH_SITE_ID;
    state.brushTaskPage = 1;
    state.selectedBrushHashes.clear();
  }
}

export function brushTaskMetrics(tasks) {
  return tasks.reduce((metrics, task) => {
    const size = Math.max(0, Number(task.size) || 0);
    metrics.size += size;
    metrics.downloadedSize += size * Math.max(0, Math.min(1, (Number(task.progress) || 0) / 100));
    metrics.uploadSpeed += Math.max(0, Number(task.upspeed) || 0);
    metrics.downloadSpeed += Math.max(0, Number(task.dlspeed) || 0);
    return metrics;
  }, { size: 0, downloadedSize: 0, uploadSpeed: 0, downloadSpeed: 0 });
}

export function renderBrushSiteMetrics() {
  for (const card of document.querySelectorAll("[data-brush-site-card]")) {
    const metrics = brushTaskMetrics(brushTasksForSite(card.dataset.brushSiteCard));
    const disk = card.querySelector("[data-site-disk]");
    const speed = card.querySelector("[data-site-speed]");
    if (disk) disk.innerHTML = state.tasksLoaded || state.tasksReadAt
      ? `<span class="brush-site-transfer">${formatBytes(metrics.downloadedSize)}</span> / <span class="brush-site-transfer">${formatBytes(metrics.size)}</span>` : "—";
    if (speed) speed.innerHTML = state.tasksLoaded || state.tasksReadAt
      ? `<span class="brush-site-transfer"><span class="speed-arrow up">↑</span>${formatSpeed(metrics.uploadSpeed)}</span> <span class="brush-site-transfer"><span class="speed-arrow down">↓</span>${formatSpeed(metrics.downloadSpeed)}</span>` : "—";
  }
  const metrics = brushTaskMetrics(state.taskItems.brush);
  const disk = $("#brush-disk-stats");
  const speed = $("#brush-speed-stats");
  if (disk) disk.textContent = `${formatBytes(metrics.downloadedSize)} / ${formatBytes(metrics.size)}`;
  if (speed) speed.innerHTML = `<span class="speed-arrow up">↑</span>${formatSpeed(metrics.uploadSpeed)} <span class="speed-arrow down">↓</span>${formatSpeed(metrics.downloadSpeed)}`;
}
