import { $, showToast } from "./dom.js";

const pagers = new Map();

function pager(prefix) {
  if (!pagers.has(prefix)) pagers.set(prefix, { page: 0, pages: 0, loading: false, navigating: false });
  return pagers.get(prefix);
}

function paint(prefix, force = false) {
  const state = pager(prefix);
  const input = $(`#${prefix}-page`);
  if (!input) return;
  const busy = state.loading || state.navigating;
  // Background refreshes must not replace a page number being edited.
  if (force || document.activeElement !== input || !state.pages) input.value = String(state.page);
  input.disabled = !state.pages;
  input.readOnly = busy;
  input.setAttribute("aria-busy", String(busy));
  $(`#${prefix}-pages`).textContent = String(state.pages);
  $(`#${prefix}-prev`).disabled = busy || state.page <= 1;
  $(`#${prefix}-next`).disabled = busy || !state.pages || state.page >= state.pages;
}

export function updatePagination(prefix, page, pages) {
  const state = pager(prefix);
  state.pages = Math.max(0, Math.trunc(Number(pages) || 0));
  state.page = state.pages ? Math.max(1, Math.min(state.pages, Math.trunc(Number(page) || 1))) : 0;
  paint(prefix);
}

export function setPaginationLoading(prefix, loading) {
  pager(prefix).loading = loading;
  paint(prefix);
}

export function bindPagination(prefix, navigate) {
  const input = $(`#${prefix}-page`);
  if (!input) return;
  const go = async value => {
    const state = pager(prefix);
    if (state.loading || state.navigating || !state.pages) return;
    const raw = String(value).trim();
    const number = /^\d+$/.test(raw) ? Number(raw) : NaN;
    if (!Number.isSafeInteger(number)) {
      paint(prefix, true);
      return;
    }
    const next = Math.max(1, Math.min(state.pages, number));
    input.value = String(next);
    if (next === state.page) return;
    state.navigating = true;
    paint(prefix);
    try {
      await navigate(next);
    } catch (error) {
      showToast(error.message || "无法切换页码");
    } finally {
      state.navigating = false;
      paint(prefix, true);
    }
  };
  input.addEventListener("change", () => go(input.value));
  input.addEventListener("keydown", event => {
    if (event.key === "Enter") {
      event.preventDefault();
      go(input.value);
    } else if (event.key === "Escape") paint(prefix, true);
  });
  $(`#${prefix}-prev`).addEventListener("click", () => go(pager(prefix).page - 1));
  $(`#${prefix}-next`).addEventListener("click", () => go(pager(prefix).page + 1));
  paint(prefix, true);
}
