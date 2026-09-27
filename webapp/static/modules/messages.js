import { requestJson } from "./api.js";
import { renderCycleReport } from "./cycle-report.js";
import { renderDeletionReport } from "./deletion-report.js";
import { closeDialog, openDialog } from "./dialogs.js";
import { $, showToast } from "./dom.js";
import { escapeHtml } from "./format.js";
import { setPaginationLoading, updatePagination } from "./pagination.js";
import { state } from "./state.js";

let pendingMessagePage = null;

export function errorText(error) {
  const lines = [error.message || String(error)];
  if (error.errorAt) lines.push(`错误触发时间：${error.errorAt}`);
  if (error.traceId) lines.push(`追踪编号：${error.traceId}`);
  if (error.errorType) lines.push(`错误类型：${error.errorType}`);
  if (error.traceback) lines.push(`\n错误追踪：\n${error.traceback}`);
  return lines.join("\n");
}

export function notifyErrorToast(error) {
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

export function showErrorToast(message) {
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

export function formatMessageTime(value) {
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? String(value || "—") : date.toLocaleString("zh-CN", { hour12: false });
}

export function formatRelativeMessageTime(value) {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return String(value || "—");
  const seconds = Math.max(0, Math.floor((Date.now() - date.getTime()) / 1000));
  if (seconds < 60) return `${seconds}秒前`;
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes}分钟前`;
  return `${Math.floor(minutes / 60)}小时前`;
}

export function updateRelativeMessageTimes() {
  document.querySelectorAll("#message-list time[data-message-time]").forEach((element) => {
    element.textContent = formatRelativeMessageTime(Number(element.dataset.messageTime));
  });
}

export function renderMessages(data) {
  state.messagePage = Number(data.page || 1);
  state.messagePages = Number(data.total_pages || 0);
  const total = Number(data.total || 0);
  $("#message-total").textContent = `${total} 条消息`;
  updatePagination("message", state.messagePage, state.messagePages);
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
    const taskName = item.event_type === "deleted" ? String(item.payload?.name || "") : "";
    const text = String(item.message || "");
    const summary = taskName && !text.startsWith(`${taskName}：`) ? `${taskName}：${text}` : text;
    const timeAttributes = validDate
      ? `datetime="${escapeHtml(date.toISOString())}" data-message-time="${date.getTime()}"`
      : "";
    return `<button class="message-item ${severity}" type="button" data-message-id="${Number(item.id) || 0}">
      <div class="message-item-heading"><strong><span class="message-level ${severity}">${severityLabel}</span>${escapeHtml(item.title || "消息")}</strong><time ${timeAttributes} title="${escapeHtml(fullTime)}">${escapeHtml(relativeTime)}</time></div>
      <p>${escapeHtml(summary)}</p>
      <div class="message-item-meta">${escapeHtml(item.source || "系统")}${item.error_type ? ` · ${escapeHtml(item.error_type)}` : ""}${item.trace_id ? ` · 追踪 ${escapeHtml(item.trace_id)}` : ""}</div>
    </button>`;
  }).join("");
}

export async function loadMessages(page = state.messagePage) {
  if (state.messagesLoading) {
    state.messagesRefreshPending = true;
    pendingMessagePage = page;
    return;
  }
  state.messagesLoading = true;
  setPaginationLoading("message", true);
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
    setPaginationLoading("message", false);
    if (state.messagesRefreshPending) {
      state.messagesRefreshPending = false;
      const nextPage = pendingMessagePage ?? state.messagePage;
      pendingMessagePage = null;
      if (state.messagePanelOpen) loadMessages(nextPage);
    }
  }
}

export function updateMessageUnread() {
  const badge = $("#message-unread");
  badge.hidden = state.messageUnread <= 0;
  badge.textContent = state.messageUnread > 99 ? "99+" : String(state.messageUnread);
}

export function setMessagePanelOpen(open) {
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
    window.requestAnimationFrame(() => window.requestAnimationFrame(() => {
      if (state.messagePanelOpen) panel.classList.add("is-open");
    }));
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

export function receiveMessage(message) {
  if (!message?.id) return;
  if (message.severity === "error") showErrorToast(message);
  if (state.messagePanelOpen) {
    if (state.messagesLoading) state.messagesRefreshPending = true;
    else if (state.messagePage === 1) loadMessages(1);
    else {
      state.messageUnread += 1;
      updateMessageUnread();
    }
  } else {
    state.messageUnread += 1;
    updateMessageUnread();
  }
}

export async function openMessageDetail(messageId) {
  try {
    const message = await requestJson(`/api/messages/${encodeURIComponent(messageId)}`);
    $("#message-detail-meta").textContent = `${message.source || "系统"} · ${message.event_type || "消息"} · ${formatMessageTime(message.occurred_at)}${message.trace_id ? ` · 追踪编号 ${message.trace_id}` : ""}`;
    $("#message-detail-title").textContent = message.title || "消息详情";
    $("#message-detail-message").textContent = message.message || "";
    const payload = { ...(message.payload || {}) };
    delete payload.traceback;
    delete payload.trace_id;
    delete payload.error_type;
    const isCycle = message.event_type === "cycle" || Boolean(payload.cycle_report);
    const isDeletion = message.event_type === "deleted" && !isCycle
      && (Boolean(payload.task_snapshot) || ["保种检查", "磁盘超限"].includes(message.source));
    const report = $("#message-cycle-report");
    report.hidden = !isCycle;
    if (isCycle) renderCycleReport(report, payload.cycle_report, { historical: true });
    const deletion = $("#message-deletion-report");
    deletion.hidden = !isDeletion;
    if (isDeletion) renderDeletionReport(deletion, message);
    const extra = isCycle || isDeletion ? "" : message.details || (Object.keys(payload).length ? JSON.stringify(payload, null, 2) : "");
    const extraElement = $("#message-detail-extra");
    extraElement.textContent = extra;
    extraElement.hidden = !extra;
    const stack = String(message.traceback || "");
    $("#message-stack-heading").hidden = !stack;
    $("#message-detail-stack").textContent = stack;
    $("#message-detail-stack").hidden = !stack;
    $("#message-copy-stack").disabled = !stack;
    const dialog = $("#message-detail-dialog");
    openDialog(dialog);
  } catch (_error) {
    showToast("无法读取消息详情");
  }
}

export function closeMessageDetail() {
  const dialog = $("#message-detail-dialog");
  closeDialog(dialog);
}

export async function copyMessageStack() {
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
