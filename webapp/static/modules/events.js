import { loadAccountInfo } from "./account.js";
import { bindAuthAutoSave, copyServiceApiKey, loadAuthSettings, logout, registerPasskey, removePasskey, rotateServiceApiKey, submitPasskeyLogin, submitPasswordLogin } from "./auth.js";
import { bindBrushDashboard, closeBrushCandidateDialog, loadBrushStatus, migrateBrushCategory, openBrushCandidateDialog, renderBrushToggles, toggleAllBrush, toggleBrush } from "./brush.js";
import { brushTasksForSite } from "./brush-sites.js";
import { deleteAllBrushTasks } from "./bulk-delete.js";
import { addSearchResult, loadCategories, loadSearch } from "./catalog.js";
import { bindTaskTabs } from "./dashboard.js";
import { $, alignHelpTip, showToast } from "./dom.js";
import { refreshMagic, renderMagicCandidatePage, toggleMagic } from "./magic.js";
import { addManualMagic, closeManualPreview, submitManualMagic } from "./manual.js";
import { closeMessageDetail, copyMessageStack, loadMessages, notifyErrorToast, openMessageDetail, setMessagePanelOpen, updateRelativeMessageTimes } from "./messages.js";
import { bindPagination } from "./pagination.js";
import { bindSettingsAutoSave, bindSiteSettingsUi, loadSettings, testService, toggleSecretField, updateBrushSpaceLimitHint } from "./settings.js";
import { updateSortIndicators } from "./sorting.js";
import { state } from "./state.js";
import { protectBrushTasks, deleteTask, loadQbitFreeSpace, loadTasks, reannounceTasks, refreshTaskGroup, selectBrushTaskSite, updateBrushTaskSelectionUi } from "./tasks.js";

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
  if (viewName === "tasks") {
    loadTasks({ refreshMTeam: true });
    loadBrushStatus();
  }
  if (viewName === "common-settings") {
    loadQbitFreeSpace();
    void loadSettings().catch(() => {});
  }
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
  bindBrushDashboard();
  try {
    state.brushTaskSiteId = window.localStorage.getItem("brush-task-site") || state.brushTaskSiteId;
  } catch (_error) { /* Optional preference. */ }
  const siteTabs = $("#brush-task-site-tabs");
  siteTabs.addEventListener("click", (event) => {
    const tab = event.target.closest("[data-brush-task-site]");
    if (tab) {
      selectBrushTaskSite(tab.dataset.brushTaskSite);
      renderBrushToggles();
    }
  });
  siteTabs.addEventListener("keydown", (event) => {
    const tabs = [...siteTabs.querySelectorAll("[data-brush-task-site]")];
    const index = tabs.indexOf(event.target.closest("[data-brush-task-site]"));
    if (index < 0) return;
    let next;
    if (event.key === "ArrowRight") next = (index + 1) % tabs.length;
    else if (event.key === "ArrowLeft") next = (index + tabs.length - 1) % tabs.length;
    else if (event.key === "Home") next = 0;
    else if (event.key === "End") next = tabs.length - 1;
    else return;
    event.preventDefault();
    selectBrushTaskSite(tabs[next].dataset.brushTaskSite, { focus: true });
    renderBrushToggles();
  });
  bindTaskTabs((table) => refreshTaskGroup(table, { forcePeerStats: true }));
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
    const button = event.target.closest(".privacy-reveal");
    if (!button) return;
    const revealed = button.classList.toggle("is-revealed");
    button.setAttribute("aria-expanded", String(revealed));
    button.setAttribute("aria-label", `${revealed ? "隐藏" : "显示"} UID`);
    button.title = revealed ? "点击隐藏 UID" : "点击显示 UID";
  });
  bindPagination("brush-task", page => {
    state.brushTaskPage = page;
    refreshTaskGroup("brush", { forcePeerStats: true });
  });
  $("#brush-task-page-size").addEventListener("change", (event) => {
    state.brushTaskPageSize = Number(event.target.value) || 10;
    state.brushTaskPage = 1;
    refreshTaskGroup("brush", { forcePeerStats: true });
  });
  $("#brush-select-page").addEventListener("change", (event) => {
    const ordered = TaskSort.sortTasks(brushTasksForSite(), state.taskSort.brush);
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
  $("#brush-site-list").addEventListener("click", (event) => {
    const candidate = event.target.closest("[data-brush-candidate-site]");
    if (candidate) openBrushCandidateDialog(candidate.dataset.brushCandidateSite);
    const toggle = event.target.closest("[data-brush-site-toggle]");
    if (toggle) toggleBrush(toggle.dataset.brushSiteToggle);
    const remove = event.target.closest("[data-brush-site-delete]");
    if (remove) deleteAllBrushTasks(remove.dataset.brushSiteDelete, remove);
  });
  $("#brush-delete-all").addEventListener("click", event => deleteAllBrushTasks(state.brushTaskSiteId, event.currentTarget));
  $("#brush-candidate-close").addEventListener("click", closeBrushCandidateDialog);
  $("#brush-candidate-done").addEventListener("click", closeBrushCandidateDialog);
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
  bindPagination("message", loadMessages);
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
  $("#refresh-tasks").addEventListener("click", () => {
    loadTasks({ refreshMTeam: true });
    loadBrushStatus();
  });
  $("#toggle-brush").addEventListener("click", () => toggleAllBrush());
  $("#toggle-magic").addEventListener("click", toggleMagic);
  $("#refresh-magic").addEventListener("click", refreshMagic);
  $("#add-manual-magic").addEventListener("click", addManualMagic);
  $("#magic-manual-cancel").addEventListener("click", closeManualPreview);
  $("#magic-manual-dialog").addEventListener("close", () => { state.magicManualPreview = null; });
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
  bindPagination("magic-candidate", page => {
    state.magicCandidatePage = page;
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
  bindPagination("search", loadSearch);
  $("#search-form").addEventListener("submit", (event) => {
    event.preventDefault();
    state.searchKeyword = $("#search-keyword").value.trim();
    state.searchPage = 1;
    if (state.searchKeyword) loadSearch(1);
  });
  bindSettingsAutoSave();
  bindSiteSettingsUi();
  bindAuthAutoSave();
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
  $("#brush-protect-selected").addEventListener("click", () => protectBrushTasks([...state.selectedBrushHashes]));
  for (const name of ["common_brush_max_space_gb", "brush_max_space_gb"]) {
    const form = name.startsWith("common_") ? $("#common-settings-form") : $("#brush-settings-form");
    form.elements.namedItem(name).addEventListener("input", updateBrushSpaceLimitHint);
  }
  document.querySelectorAll("[data-test]").forEach((button) => {
    button.addEventListener("click", () => testService(button.dataset.test));
  });
  ["#brush-tasks-body", "#magic-tasks-body", "#other-tasks-body"].forEach((selector) => $(selector).addEventListener("click", (event) => {
    const protectButton = event.target.closest(".protect-task");
    if (protectButton) protectBrushTasks([protectButton.dataset.hash], protectButton.dataset.protected === "true");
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
