import { state } from "./state.js";

export function updateSortIndicators(table) {
  const sort = state.taskSort[table];
  document.querySelectorAll(`thead[data-sort-table="${table}"] th[data-sort-key]`).forEach((th) => {
    if (sort.key !== th.dataset.sortKey || !sort.order) {
      th.removeAttribute("aria-sort");
      return;
    }
    th.setAttribute("aria-sort", sort.order === "asc" ? "ascending" : "descending");
  });
}
