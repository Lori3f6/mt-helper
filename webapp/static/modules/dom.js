

export const $ = (selector) => document.querySelector(selector);

export function showToast(message) {
  const toast = $("#toast");
  toast.textContent = message;
  toast.classList.add("show");
  window.clearTimeout(showToast.timer);
  showToast.timer = window.setTimeout(() => toast.classList.remove("show"), 2800);
}

export function showNotice(id, message, error = false) {
  const element = $(`#${id}`);
  element.textContent = message || "";
  element.hidden = !message;
  element.classList.toggle("error", error);
}

export function setTestResult(id, message, success = false) {
  const element = $(`#${id}`);
  element.textContent = message;
  element.classList.toggle("success", success);
  element.classList.toggle("error", !success);
}

export function alignHelpTip(tip) {
  if (!tip) return;
  tip.classList.remove("edge-left", "edge-right");
  const rect = tip.getBoundingClientRect();
  const halfPopoverWidth = Math.min(170, Math.max(0, (window.innerWidth - 40) / 2));
  if (rect.left + rect.width / 2 < halfPopoverWidth + 20) {
    tip.classList.add("edge-left");
  } else if (window.innerWidth - (rect.left + rect.width / 2) < halfPopoverWidth + 20) {
    tip.classList.add("edge-right");
  }
}
