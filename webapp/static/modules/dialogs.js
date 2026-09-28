// Shared modal lifecycle: native focus handling, backdrop dismissal and motion.
const dialogs = new WeakMap();
const active = [];
const reducedMotion = () => window.matchMedia?.("(prefers-reduced-motion: reduce)")?.matches;

function focusable(dialog) {
  return [...dialog.querySelectorAll('button, input, select, textarea, a[href], [tabindex]')]
    .filter(element => !element.disabled && element.tabIndex >= 0 && element.getClientRects().length);
}

function syncBackdrop() {
  document.body.classList.toggle("dialog-fallback-open", active.some(dialog => dialog.hasAttribute("data-dialog-fallback")));
}

function prepare(dialog) {
  if (dialogs.has(dialog)) return dialogs.get(dialog);
  const entry = { opener: null, timer: null, outsidePress: false };
  dialogs.set(dialog, entry);
  dialog.addEventListener("cancel", event => {
    event.preventDefault();
    closeDialog(dialog);
  });
  const outside = event => {
    const rect = dialog.getBoundingClientRect();
    return event.target === dialog && (event.clientX < rect.left || event.clientX > rect.right
      || event.clientY < rect.top || event.clientY > rect.bottom);
  };
  dialog.addEventListener("pointerdown", event => { entry.outsidePress = outside(event); });
  dialog.addEventListener("click", event => {
    const button = event.target.closest("[data-dialog-close]");
    if (button) closeDialog(dialog, button.dataset.dialogClose);
    else if (entry.outsidePress && outside(event)) closeDialog(dialog);
    entry.outsidePress = false;
  });
  dialog.addEventListener("keydown", event => {
    if (!dialog.hasAttribute("data-dialog-fallback")) return;
    if (event.key === "Escape") {
      event.preventDefault();
      closeDialog(dialog);
    } else if (event.key === "Tab") {
      const elements = focusable(dialog);
      const first = elements[0] || dialog;
      const last = elements.at(-1) || dialog;
      if (!elements.length || (event.shiftKey ? document.activeElement === first : document.activeElement === last)) {
        event.preventDefault();
        (event.shiftKey ? last : first).focus();
      }
    }
  });
  dialog.addEventListener("close", () => {
    window.clearTimeout(entry.timer);
    entry.timer = null;
    dialog.classList.remove("is-closing");
    dialog.removeAttribute("data-dialog-fallback");
    const index = active.indexOf(dialog);
    if (index >= 0) active.splice(index, 1);
    syncBackdrop();
    if (entry.opener?.isConnected && !entry.opener.closest("[hidden]")) entry.opener.focus({ preventScroll: true });
  });
  return entry;
}

export function openDialog(dialog) {
  const entry = prepare(dialog);
  window.clearTimeout(entry.timer);
  entry.timer = null;
  dialog.classList.remove("is-closing");
  if (dialog.hasAttribute("open")) return;
  entry.opener = document.activeElement;
  dialog.returnValue = "";
  dialog.hidden = false;
  dialog.setAttribute("aria-modal", "true");
  dialog.tabIndex = -1;
  active.push(dialog);
  if (typeof dialog.showModal === "function") dialog.showModal();
  else {
    dialog.setAttribute("open", "");
    dialog.setAttribute("data-dialog-fallback", "");
    syncBackdrop();
    (dialog.querySelector("[autofocus]") || focusable(dialog)[0] || dialog).focus();
  }
}

export function closeDialog(dialog, value = "") {
  if (!dialog.hasAttribute("open") || dialog.classList.contains("is-closing")) return;
  const entry = prepare(dialog);
  const finish = () => {
    if (typeof dialog.close === "function") dialog.close(value);
    else {
      dialog.returnValue = value;
      dialog.removeAttribute("open");
      dialog.dispatchEvent(new Event("close"));
    }
  };
  if (reducedMotion()) finish();
  else {
    dialog.classList.add("is-closing");
    entry.timer = window.setTimeout(finish, 160);
  }
}
