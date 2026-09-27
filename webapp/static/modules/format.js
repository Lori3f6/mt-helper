

export function escapeHtml(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#039;");
}

export function formatBytes(value) {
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

export function formatSpeed(value) {
  const text = formatBytes(value);
  return text === "—" ? text : `${text}/s`;
}

export function discountTag(discountDisplay, expired = false, completed = false) {
  if (!discountDisplay || (expired && completed)) return "";
  const label = expired ? `${discountDisplay}已结束` : discountDisplay;
  const className = expired ? "discount-expired" : "discount-active";
  return `<span class="discount-badge ${className}" title="M-Team 优惠状态">${escapeHtml(label)}</span>`;
}

export function discountBadge(task) {
  const completed = Number(task.progress || 0) >= 100;
  return discountTag(task.discount_display, Boolean(task.discount_expired), completed);
}

export function scoreText(value) {
  if (value === null || value === undefined || value === "") return "—";
  const amount = Number(value);
  if (!Number.isFinite(amount)) return "—";
  return Number.isInteger(amount) ? String(amount) : amount.toFixed(1);
}

export function formatDuration(seconds) {
  const remaining = Math.max(0, Math.ceil(Number(seconds) || 0));
  if (remaining >= 3600) {
    const hours = Math.floor(remaining / 3600);
    const minutes = Math.floor((remaining % 3600) / 60);
    return minutes ? `${hours}小时${minutes}分钟` : `${hours}小时`;
  }
  if (remaining >= 60) return `${Math.ceil(remaining / 60)}分钟`;
  return `${remaining}秒`;
}

export function magicNumber(value, digits = 3) {
  if (value === null || value === undefined || value === "") return "—";
  const amount = Number(value);
  if (!Number.isFinite(amount)) return "—";
  return amount.toFixed(digits);
}

export function formatMagicCount(value) {
  if (value === null || value === undefined || value === "") return "—";
  const amount = Number(value);
  if (!Number.isFinite(amount)) return "—";
  return String(Math.max(0, Math.trunc(amount)));
}

export function formatSeedingWeeks(weeks) {
  const amount = Number(weeks);
  if (!Number.isFinite(amount) || amount < 0) return "—";
  return `${amount.toFixed(2)} 周`;
}
