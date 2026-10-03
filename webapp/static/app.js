import { loadMTeamInfo } from "./modules/account.js";
import { configureRequests, requestJson } from "./modules/api.js";
import { configureAuth, setAuthTokens, showAuthLogin } from "./modules/auth.js";
import { loadBrushStatus, renderBrushCountdown } from "./modules/brush.js";
import { loadCategories } from "./modules/catalog.js";
import { $ } from "./modules/dom.js";
import { bindEvents } from "./modules/events.js";
import { loadMagicStatus } from "./modules/magic.js";
import { notifyErrorToast, showErrorToast } from "./modules/messages.js";
import { loadSettings } from "./modules/settings.js";
import { appAccessGranted, state } from "./modules/state.js";
import { connectStatusEvents, disconnectStatusEvents } from "./modules/streams.js";
import { loadQbitFreeSpace, loadTasks, updateReannounceButtons } from "./modules/tasks.js";
import { bindThemeToggle } from "./modules/theme.js";

export async function ensureAppStarted() {
  if (state.auth.booted) return;
  state.auth.booted = true;
  connectStatusEvents();
  window.setInterval(renderBrushCountdown, 1000);
  window.setInterval(updateReannounceButtons, 1000);
  try {
    await loadSettings();
  } catch (error) {
    notifyErrorToast(error);
  }
  try {
    await loadCategories();
  } catch (_error) {
    // The settings page remains available even while qBittorrent is offline.
  }
  await Promise.all([loadTasks({ refreshMTeam: true }), loadBrushStatus()]);
  window.setInterval(() => {
    if (!appAccessGranted()) return;
    if (state.currentView === "tasks") loadTasks();
    else if (!document.hidden && state.currentView === "common-settings") loadQbitFreeSpace();
  }, 15000);
  window.setInterval(() => {
    if (appAccessGranted() && !state.eventsConnected) {
      loadBrushStatus();
      loadMagicStatus();
    }
  }, 10000);
  window.setInterval(() => {
    if (appAccessGranted() && state.currentView === "tasks") loadMTeamInfo();
  }, 180000);
  window.addEventListener("focus", () => {
    if (appAccessGranted() && state.currentView === "tasks") loadTasks();
  });
  document.addEventListener("visibilitychange", () => {
    if (appAccessGranted() && !document.hidden && state.currentView === "tasks") loadTasks();
  });
}

export async function init() {
  bindThemeToggle();
  bindEvents();
  try {
    const authStatus = await requestJson("/api/auth/status", { allowNotFound: true });
    if (authStatus === null) {
      // Older server processes do not expose login routes. Login is opt-in,
      // so a missing capability must not lock the user out of the application.
      state.auth.status = { enabled: false, configured: false, has_passkeys: false };
      state.auth.enabled = false;
      state.auth.authenticated = false;
      $("#auth-login-overlay").hidden = true;
      $("#logout-button").hidden = true;
      await ensureAppStarted();
      return;
    }
    state.auth.status = authStatus;
    state.auth.enabled = state.auth.status.enabled === true;
    state.auth.configured = state.auth.status.configured === true;
    const session = await requestJson("/api/auth/session");
    if (session.enabled && session.authenticated) {
      setAuthTokens(session);
      await ensureAppStarted();
      return;
    }
    if (session.enabled) {
      showAuthLogin("请登录后使用管理界面。", false);
      return;
    }
    state.auth.enabled = false;
    state.auth.authenticated = false;
    $("#auth-login-overlay").hidden = true;
    $("#logout-button").hidden = true;
    await ensureAppStarted();
  } catch (error) {
    showAuthLogin("无法检查登录状态，请刷新页面后重试。", true);
    notifyErrorToast(error);
  }
}

configureRequests({
  onError: notifyErrorToast,
  onErrorMessage: showErrorToast,
  onAuthExpired: () => { disconnectStatusEvents(); showAuthLogin("登录状态已过期，请重新登录。", true); },
});
configureAuth({ onAuthenticated: ensureAppStarted });
document.addEventListener("DOMContentLoaded", init);
