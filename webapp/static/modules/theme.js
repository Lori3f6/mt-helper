import { $ } from "./dom.js";
import { state } from "./state.js";

export function setTheme(theme, persist = true) {
  const selected = theme === "dark" ? "dark" : "light";
  const root = document.documentElement;
  if (root.dataset.theme !== selected) {
    root.classList.add("theme-transition");
    window.clearTimeout(state.themeTransitionTimer);
    state.themeTransitionTimer = window.setTimeout(() => {
      root.classList.remove("theme-transition");
      state.themeTransitionTimer = 0;
    }, 320);
  }
  root.dataset.theme = selected;
  if (persist) {
    try { localStorage.setItem("mt-helper-theme", selected); } catch (_error) {}
  }
  const button = $("#theme-toggle");
  if (button) {
    const dark = selected === "dark";
    button.textContent = dark ? "☀️ 日间模式" : "🌙 夜间模式";
    button.setAttribute("aria-label", dark ? "切换到日间模式" : "切换到夜间模式");
  }
}

export function bindThemeToggle() {
  setTheme(document.documentElement.dataset.theme || "light", false);
  $("#theme-toggle").addEventListener("click", () => {
    const nextTheme = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
    setTheme(nextTheme);
  });
}
