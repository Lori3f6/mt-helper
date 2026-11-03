import { $ } from "./dom.js";
import { brushSites } from "./brush-sites.js";
import { state } from "./state.js";

export function cooldownRemaining(site, elapsed = 0) {
  return Math.max(0, Math.ceil(Number(site.cooldown_remaining_seconds) || 0) - Math.max(0, elapsed));
}

export function cooldownText(site, elapsed = 0) {
  const seconds = cooldownRemaining(site, elapsed);
  const hours = Math.floor(seconds / 3600);
  const minutes = Math.floor(seconds % 3600 / 60);
  return `接口冷却中 · 剩余 ${hours ? `${hours} 小时 ` : ""}${minutes} 分 ${seconds % 60} 秒`;
}

export function renderCooldownBanner(elapsed = Math.floor((Date.now() - state.brushSitesReceivedAt) / 1000)) {
  const banner = $("#brush-cooldown-banner");
  if (!banner) return;
  const sites = brushSites().filter(site => cooldownRemaining(site, elapsed) > 0);
  banner.hidden = !sites.length;
  banner.textContent = sites.map(site => `${site.site_name}：${cooldownText(site, elapsed)}。${site.cooldown_source === "fallback" ? "服务端未提供有效时间，采用保守冷却。" : "按服务端返回的冷却时间等待。"}${site.enabled === false ? "本站刷流已停用。" : "冷却结束后才重试请求。"}`).join("\n");
}
