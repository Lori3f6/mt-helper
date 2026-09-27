// Task navigation keeps all table state alive while switching the visible panel.
export function bindTaskTabs(onSelect = () => {}) {
  const tabs = [...document.querySelectorAll("[data-task-tab]")];
  function select(name, focus = false) {
    let changed = false;
    for (const tab of tabs) {
      const selected = tab.dataset.taskTab === name;
      if (selected && tab.getAttribute("aria-selected") !== "true") changed = true;
      tab.setAttribute("aria-selected", String(selected));
      tab.tabIndex = selected ? 0 : -1;
      document.getElementById(tab.getAttribute("aria-controls")).hidden = !selected;
      if (selected && focus) tab.focus();
    }
    try { window.localStorage.setItem("task-group-tab", name); } catch (_error) { /* Optional preference. */ }
    if (changed) onSelect(name);
  }
  for (const [index, tab] of tabs.entries()) {
    tab.addEventListener("click", () => select(tab.dataset.taskTab));
    tab.addEventListener("keydown", (event) => {
      let next;
      if (event.key === "ArrowRight") next = (index + 1) % tabs.length;
      else if (event.key === "ArrowLeft") next = (index + tabs.length - 1) % tabs.length;
      else if (event.key === "Home") next = 0;
      else if (event.key === "End") next = tabs.length - 1;
      else return;
      event.preventDefault();
      select(tabs[next].dataset.taskTab, true);
    });
  }
  try {
    const saved = window.localStorage.getItem("task-group-tab");
    if (tabs.some((tab) => tab.dataset.taskTab === saved)) select(saved);
  } catch (_error) { /* Keep the default tab when storage is unavailable. */ }
}
