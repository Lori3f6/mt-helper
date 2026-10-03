import { requestJson } from "./api.js";
import { $, showNotice, showToast } from "./dom.js";
import { escapeHtml } from "./format.js";
import { errorText, notifyErrorToast } from "./messages.js";
import { setPaginationLoading, updatePagination } from "./pagination.js";
import { state } from "./state.js";
import { loadTasks } from "./tasks.js";

export async function loadCategories() {
  const data = await requestJson("/api/categories");
  state.categories = data.items || [];
  const body = $("#categories-body");
  if (!body) return;
  if (!state.categories.length) {
    body.innerHTML = '<tr><td colspan="2" class="empty">暂无分类。</td></tr>';
    return;
  }
  body.innerHTML = state.categories.map((item) => `<tr>
    <td>${escapeHtml(item.name)}</td>
    <td>${escapeHtml(item.save_path || "")}</td>
  </tr>`).join("");
}

export function categoryOptions(selected = "") {
  const options = [`<option value="">无分类</option>`];
  for (const item of state.categories) {
    const name = String(item.name || "");
    options.push(`<option value="${escapeHtml(name)}" ${name === selected ? "selected" : ""}>${escapeHtml(name)}</option>`);
  }
  return options.join("");
}

export function renderSearch(data) {
  state.searchPage = Number(data.page || 1);
  state.searchPages = Number(data.total_pages || 0);
  updatePagination("search", state.searchPage, state.searchPages);
  $("#search-total").textContent = `共 ${data.total || 0} 个`;
  const container = $("#search-results");
  if (!data.items || !data.items.length) {
    container.innerHTML = '<div class="empty panel">没有找到结果。</div>';
    return;
  }
  container.innerHTML = data.items.map((item) => `<article class="result-card">
    <h3>${escapeHtml(item.small_descr || item.name)}</h3>
    <div class="result-details">
      <span>ID：${escapeHtml(item.id)}</span>
      <span>大小：${escapeHtml(item.size_display || item.size)}</span>
      <span>分类：${escapeHtml(item.category)}</span>
      <span>优惠：${escapeHtml(item.discount_display || item.discount)}</span>
      <span>做种：${escapeHtml(item.seeders)} / 下载：${escapeHtml(item.leechers)}</span>
    </div>
    <div class="result-actions">
      <label class="grow">添加分类<select class="search-category" data-id="${escapeHtml(item.id)}">${categoryOptions("")}</select></label>
      <button class="button primary add-search-result" data-id="${escapeHtml(item.id)}">添加到 qB</button>
    </div>
  </article>`).join("");
}

export async function loadSearch(page = 1) {
  setPaginationLoading("search", true);
  showNotice("search-notice", "正在搜索…");
  try {
    const query = new URLSearchParams({ keyword: state.searchKeyword, page: String(Math.max(1, page)) });
    const data = await requestJson(`/api/search?${query}`);
    renderSearch(data);
    showNotice("search-notice", "");
  } catch (error) {
    showNotice("search-notice", errorText(error), true);
    $("#search-results").innerHTML = '<div class="empty panel">搜索失败，请检查 M-Team 设置。</div>';
  } finally {
    setPaginationLoading("search", false);
  }
}

export async function addSearchResult(button) {
  const card = button.closest(".result-card");
  const category = card.querySelector(".search-category").value;
  button.disabled = true;
  try {
    const data = await requestJson("/api/tasks/add", {
      method: "POST",
      body: JSON.stringify({ id: button.dataset.id, category }),
    });
    showToast(data.synced_to_brush ? "任务已存在，已同步到刷流列表" : data.already_exists ? "任务已经存在" : "种子已添加到 qBittorrent");
    button.textContent = data.already_exists ? "已存在" : "已添加";
    if (!data.already_exists || data.synced_to_brush) await loadTasks();
  } catch (error) {
    button.disabled = false;
    notifyErrorToast(error);
  }
}
