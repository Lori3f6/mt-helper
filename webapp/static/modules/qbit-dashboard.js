import { $ } from "./dom.js";
import { formatBytes, formatMagicCount, formatSpeed } from "./format.js";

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
  if (status.connected) {
    const banner = $("#qbit-connection-banner");
    if (banner) {
      banner.hidden = true;
      banner.textContent = "";
    }
  }
  const transferAvailable = status.connected && status.stats_available;
  const countsAvailable = status.connected && status.task_counts_available;
  const values = {
    "#qbit-upload-speed": transferAvailable ? formatSpeed(status.upload_speed) : "—",
    "#qbit-download-speed": transferAvailable ? formatSpeed(status.download_speed) : "—",
    "#qbit-uploaded": transferAvailable ? formatBytes(status.uploaded) : "—",
    "#qbit-downloaded": transferAvailable ? formatBytes(status.downloaded) : "—",
    "#qbit-seeds": countsAvailable ? formatMagicCount(status.seeds) : "—",
    "#qbit-peers": countsAvailable ? formatMagicCount(status.peers) : "—",
    "#qbit-task-count": countsAvailable ? formatMagicCount(status.task_count) : "—",
    "#qbit-downloading-count": countsAvailable ? formatMagicCount(status.downloading_count) : "—",
    "#qbit-seeding-count": countsAvailable ? formatMagicCount(status.seeding_count) : "—",
    "#qbit-paused-count": countsAvailable ? formatMagicCount(status.paused_count) : "—",
    "#qbit-free-space": status.connected && status.free_space_available
      ? formatBytes(status.free_space_bytes) : "—",
  };
  for (const [selector, value] of Object.entries(values)) {
    const element = $(selector);
    if (element) element.textContent = value;
  }
  const summary = $("#qbit-summary-line");
  if (summary) {
    summary.textContent = [
      compactConnection,
      `↑ ${values["#qbit-upload-speed"]} · ${values["#qbit-uploaded"]}（${values["#qbit-peers"]} Peers）`,
      `↓ ${values["#qbit-download-speed"]} · ${values["#qbit-downloaded"]}（${values["#qbit-seeds"]} Seeds）`,
      `任务 ${values["#qbit-task-count"]}`,
      `下载 ${values["#qbit-downloading-count"]} / 做种 ${values["#qbit-seeding-count"]}`,
      `暂停/停止 ${values["#qbit-paused-count"]}`,
      `磁盘可用 ${values["#qbit-free-space"]}`,
    ].join(" · ");
  }
}
