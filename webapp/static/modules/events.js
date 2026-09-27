import { loadAccountInfo } from "./account.js";
import { copyServiceApiKey, loadAuthSettings, logout, registerPasskey, removePasskey, rotateServiceApiKey, saveAuthSettings, submitPasskeyLogin, submitPasswordLogin } from "./auth.js";
import { closeBrushCandidateDialog, migrateBrushCategory, openBrushCandidateDialog, toggleBrush } from "./brush.js";
import { addSearchResult, loadCategories, loadSearch } from "./catalog.js";
import { $, alignHelpTip, showToast } from "./dom.js";
import { refreshMagic, renderMagicCandidatePage, toggleMagic } from "./magic.js";
import { addManualMagic, closeManualPreview, submitManualMagic } from "./manual.js";
import { closeMessageDetail, copyMessageStack, loadMessages, notifyErrorToast, openMessageDetail, setMessagePanelOpen, updateRelativeMessageTimes } from "./messages.js";
import { saveSettings, syncIncompleteTimeoutField, testService, toggleSecretField } from "./settings.js";
import { updateSortIndicators } from "./sorting.js";
import { state } from "./state.js";
import { deleteTask, loadQbitFreeSpace, loadTasks, reannounceTasks, refreshTaskGroup, updateBrushTaskSelectionUi } from "./tasks.js";

export function switchView(viewName) {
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
  if (viewName === "common-settings") loadQbitFreeSpace();
  if (viewName === "connection-settings") loadAuthSettings();
}

export function bindSortHandlers() {
  document.querySelectorAll("thead[data-sort-table]").forEach((thead) => {
    thead.addEventListener("click", (event) => {
      const th = event.target.closest("th[data-sort-key]");
      if (!th) return;
      const table = thead.dataset.sortTable;
      state.taskSort[table] = TaskSort.nextSortState(state.taskSort[table], th.dataset.sortKey);
      updateSortIndicators(table);
      if (table === "magic-candidates") renderMagicCandidatePage();
      else refreshTaskGroup(table);
    });
  });
}

export function bindEvents() {
  const qbitDashboard = $("#qbit-dashboard");
  try {
    if (window.localStorage.getItem("qbit-dashboard-collapsed") === "true") {
      qbitDashboard.open = false;
    }
  } catch (_error) {
    // The panel remains usable when local storage is disabled.
  }
  qbitDashboard.addEventListener("toggle", () => {
    try {
      window.localStorage.setItem("qbit-dashboard-collapsed", String(!qbitDashboard.open));
    } catch (_error) {
      // Persisting the preference is optional.
    }
  });
  document.addEventListener("input", (event) => {
    const field = event.target.closest("[data-secret-name]");
    if (field) field.dataset.secretTouched = "true";
  });
  document.addEventListener("click", (event) => {
    const toggle = event.target.closest(".secret-toggle");
    if (toggle) toggleSecretField(toggle);
    const helpButton = event.target.closest(".help-trigger");
    if (helpButton) {
      const tip = helpButton.closest(".help-tip");
      alignHelpTip(tip);
      const open = tip.classList.toggle("is-open");
      helpButton.setAttribute("aria-expanded", String(open));
      document.querySelectorAll(".help-tip.is-open").forEach((other) => {
        if (other === tip) return;
        other.classList.remove("is-open");
        other.querySelector(".help-trigger")?.setAttribute("aria-expanded", "false");
      });
      return;
    }
    if (!event.target.closest(".help-tip")) {
      document.querySelectorAll(".help-tip.is-open").forEach((tip) => {
        tip.classList.remove("is-open");
        tip.querySelector(".help-trigger")?.setAttribute("aria-expanded", "false");
      });
    }
  });
  document.addEventListener("pointerover", (event) => {
    const helpButton = event.target.closest?.(".help-trigger");
    if (helpButton) alignHelpTip(helpButton.closest(".help-tip"));
  });
  document.addEventListener("focusin", (event) => {
    const helpButton = event.target.closest?.(".help-trigger");
    if (helpButton) alignHelpTip(helpButton.closest(".help-tip"));
  });
  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") return;
    document.querySelectorAll(".help-tip.is-open").forEach((tip) => {
      tip.classList.remove("is-open");
      tip.querySelector(".help-trigger")?.setAttribute("aria-expanded", "false");
    });
  });
  $("#account-info").addEventListener("click", (event) => {
    const button = event.target.closest(".masked-address, .privacy-reveal");
    if (!button) return;
    const revealed = button.classList.toggle("is-revealed");
    if (button.matches(".privacy-reveal")) {
      button.setAttribute("aria-expanded", String(revealed));
      button.setAttribute("aria-label", `${revealed ? "隐藏" : "显示"} UID`);
      button.title = revealed ? "点击隐藏 UID" : "点击显示 UID";
      return;
    }
    const family = button.dataset.family;
    button.setAttribute("aria-expanded", String(revealed));
    button.setAttribute("aria-label", `${revealed ? "隐藏" : "显示"}完整 ${family} 地址`);
    button.title = revealed ? "点击隐藏地址" : "点击显示完整地址";
  });
  $("#brush-task-prev").addEventListener("click", () => {
    state.brushTaskPage = Math.max(1, state.brushTaskPage - 1);
    refreshTaskGroup("brush");
  });
  $("#brush-task-next").addEventListener("click", () => {
    state.brushTaskPage += 1;
    refreshTaskGroup("brush");
  });
  $("#brush-task-page-size").addEventListener("change", (event) => {
    state.brushTaskPageSize = Number(event.target.value) || 10;
    state.brushTaskPage = 1;
    refreshTaskGroup("brush");
  });
  $("#brush-select-page").addEventListener("change", (event) => {
    const ordered = TaskSort.sortTasks(state.taskItems.brush || [], state.taskSort.brush);
    const start = (state.brushTaskPage - 1) * state.brushTaskPageSize;
    const visible = ordered.slice(start, start + state.brushTaskPageSize);
    for (const task of visible) {
      const hash = String(task.hash || "").toLowerCase();
      if (event.target.checked) state.selectedBrushHashes.add(hash);
      else state.selectedBrushHashes.delete(hash);
    }
    refreshTaskGroup("brush");
  });
  $("#brush-tasks-body").addEventListener("change", (event) => {
    const checkbox = event.target.closest(".brush-task-select");
    if (!checkbox) return;
    const hash = String(checkbox.dataset.hash || "").toLowerCase();
    if (checkbox.checked) state.selectedBrushHashes.add(hash);
    else state.selectedBrushHashes.delete(hash);
    updateBrushTaskSelectionUi();
  });
  $("#brush-reannounce-selected").addEventListener("click", (event) => {
    reannounceTasks([...state.selectedBrushHashes], event.currentTarget);
  });
  $("#brush-candidate-trigger").addEventListener("click", openBrushCandidateDialog);
  $("#brush-candidate-close").addEventListener("click", closeBrushCandidateDialog);
  $("#brush-candidate-done").addEventListener("click", closeBrushCandidateDialog);
  $("#brush-candidate-dialog").addEventListener("click", (event) => {
    if (event.target === event.currentTarget) closeBrushCandidateDialog();
  });
  document.querySelectorAll(".nav-button").forEach((button) => {
    button.addEventListener("click", () => switchView(button.dataset.view));
  });
  bindSortHandlers();
  $("#message-bell").addEventListener("click", () => setMessagePanelOpen(!state.messagePanelOpen));
  $("#message-close").addEventListener("click", () => setMessagePanelOpen(false));
  $("#message-refresh").addEventListener("click", () => loadMessages(1));
  $("#message-severity").addEventListener("change", (event) => {
    state.messageLevel = event.target.value;
    loadMessages(1);
  });
  $("#message-prev").addEventListener("click", () => loadMessages(state.messagePage - 1));
  $("#message-next").addEventListener("click", () => loadMessages(state.messagePage + 1));
  $("#message-list").addEventListener("click", (event) => {
    if (event.target.closest(".message-load-retry")) {
      loadMessages(1);
      return;
    }
    const item = event.target.closest(".message-item");
    if (item) openMessageDetail(item.dataset.messageId);
  });
  window.setInterval(updateRelativeMessageTimes, 30_000);
  $("#message-detail-close").addEventListener("click", closeMessageDetail);
  $("#message-detail-done").addEventListener("click", closeMessageDetail);
  $("#message-copy-stack").addEventListener("click", copyMessageStack);
  $("#refresh-account-info").addEventListener("click", () => loadAccountInfo({ forceRefresh: true }));
  $("#error-toasts").addEventListener("click", (event) => {
    const detail = event.target.closest(".error-toast-detail");
    if (detail?.dataset.messageId) openMessageDetail(detail.dataset.messageId);
  });
  document.addEventListener("click", (event) => {
    if (state.messagePanelOpen && !$("#message-center").contains(event.target)) setMessagePanelOpen(false);
  });
  $("#refresh-tasks").addEventListener("click", () => loadTasks({ refreshMTeam: true }));
  $("#toggle-brush").addEventListener("click", toggleBrush);
  $("#toggle-magic").addEventListener("click", toggleMagic);
  $("#refresh-magic").addEventListener("click", refreshMagic);
  $("#add-manual-magic").addEventListener("click", addManualMagic);
  $("#magic-manual-cancel").addEventListener("click", closeManualPreview);
  $("#magic-manual-confirm").addEventListener("click", () => {
    if (state.magicManualPreview) submitManualMagic(state.magicManualPreview, "keep");
  });
  $("#magic-manual-cleanup").addEventListener("click", () => {
    if (state.magicManualPreview) submitManualMagic(state.magicManualPreview, "cleanup");
  });
  $("#magic-manual-expand").addEventListener("click", () => {
    if (state.magicManualPreview) submitManualMagic(state.magicManualPreview, "expand");
  });
  $("#magic-manual-id").addEventListener("keydown", (event) => {
    if (event.key === "Enter") addManualMagic();
  });
  $("#magic-candidate-prev").addEventListener("click", () => {
    state.magicCandidatePage = Math.max(1, state.magicCandidatePage - 1);
    renderMagicCandidatePage();
  });
  $("#magic-candidate-next").addEventListener("click", () => {
    state.magicCandidatePage = Math.min(state.magicCandidatePages, state.magicCandidatePage + 1);
    renderMagicCandidatePage();
  });
  $("#migrate-brush-category").addEventListener("click", migrateBrushCategory);
  $("#refresh-categories").addEventListener("click", async () => {
    try {
      await loadCategories();
      showToast("分类已刷新");
    } catch (error) {
      notifyErrorToast(error);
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
  $("#connection-settings-form").addEventListener("submit", saveSettings);
  $("#common-settings-form").addEventListener("submit", saveSettings);
  $("#brush-settings-form").addEventListener("submit", saveSettings);
  $("#magic-settings-form").addEventListener("submit", saveSettings);
  $("#auth-settings-form").addEventListener("submit", saveAuthSettings);
  $("#auth-login-form").addEventListener("submit", submitPasswordLogin);
  $("#auth-passkey-login").addEventListener("click", submitPasskeyLogin);
  $("#logout-button").addEventListener("click", logout);
  $("#auth-passkey-add").addEventListener("click", registerPasskey);
  $("#auth-passkey-list").addEventListener("click", (event) => {
    const button = event.target.closest(".auth-passkey-remove");
    if (button) removePasskey(button.dataset.id);
  });
  $("#auth-api-key-rotate").addEventListener("click", rotateServiceApiKey);
  $("#auth-api-key-copy").addEventListener("click", copyServiceApiKey);
  $("#magic-settings-form").elements.namedItem("magic_target_bonus").addEventListener("input", (event) => {
    $("#magic-target-output").textContent = event.target.value;
  });
  $("#common-settings-form").elements.namedItem("common_incomplete_timeout_same_as_free_time").addEventListener("change", syncIncompleteTimeoutField);
  document.querySelectorAll("[data-test]").forEach((button) => {
    button.addEventListener("click", () => testService(button.dataset.test));
  });
  ["#brush-tasks-body", "#magic-tasks-body", "#other-tasks-body"].forEach((selector) => $(selector).addEventListener("click", (event) => {
    const deleteButton = event.target.closest(".delete-task");
    const reannounceButton = event.target.closest(".reannounce-task");
    if (deleteButton) deleteTask(deleteButton);
    if (reannounceButton) reannounceTasks([reannounceButton.dataset.hash], reannounceButton);
  }));
  $("#search-results").addEventListener("click", (event) => {
    const button = event.target.closest(".add-search-result");
    if (button) addSearchResult(button);
  });
}
