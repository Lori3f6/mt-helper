// One write queue for all settings forms. Only acknowledged revisions are cleared.
const controllers = new Map();
let writes = Promise.resolve();
let eventsBound = false;

export function autoSaveFor(form) { return controllers.get(form); }

export function resumeAutoSaves() {
  for (const controller of controllers.values()) controller.schedule(0);
}

export function bindAutoSave(form, options) {
  for (const field of form.elements) {
    if (field.type === "number") field.required = !field.disabled;
  }
  const dirty = new Map();
  const composing = new Set();
  const status = form.querySelector("[data-autosave-status]");
  const feedback = status.closest("[data-autosave-feedback]");
  const retry = form.querySelector("[data-autosave-retry]");
  let revision = 0;
  let timer = null;
  let dueAt = 0;
  let queued = false;
  let saving = false;
  let initialized = false;
  let failures = 0;
  let loadError = "";

  function display(message, kind = "") {
    status.textContent = message;
    status.className = `settings-status test-result ${kind}`.trim();
    if (feedback) feedback.hidden = !message;
    form.dataset.saveState = kind || "pending";
    if (retry) retry.hidden = kind !== "error";
  }

  function commitOnBlur(field) {
    return field?.dataset.secretName || options.blurFields?.includes(field?.name);
  }

  function schedule(delay = 700) {
    window.clearTimeout(timer);
    if (!dirty.size || !initialized) return;
    dueAt = Date.now() + delay;
    timer = window.setTimeout(() => {
      if (queued) return;
      queued = true;
      writes = writes.then(send, send);
    }, delay);
  }

  async function send() {
    queued = false;
    if (!dirty.size || saving || !initialized) return;
    if (dueAt > Date.now()) {
      schedule(dueAt - Date.now());
      return;
    }
    if (options.ready && !options.ready()) {
      display("登录后继续自动保存");
      return;
    }
    const focused = document.activeElement;
    if (composing.size) return;
    if (focused?.form === form && dirty.has(focused.name) && commitOnBlur(focused)) {
      display("离开输入框后自动保存");
      return;
    }
    for (const field of form.elements) {
      if (field.willValidate && !field.validity.valid) field.setAttribute("aria-invalid", "true");
      else field.removeAttribute("aria-invalid");
    }
    if (!form.checkValidity()) {
      display("请完成或修正标记的设置项后自动保存", "warning");
      return;
    }
    const values = options.read();
    const invalid = options.validate?.(values);
    if (invalid) {
      display(invalid, "warning");
      return;
    }
    const versions = new Map(dirty);
    const submitted = {};
    for (const [name, version] of versions) {
      if (Object.hasOwn(values, name)) submitted[name] = values[name];
      else if (dirty.get(name) === version) dirty.delete(name);
    }
    if (!Object.keys(submitted).length) return;
    saving = true;
    display("正在自动保存…");
    let saved = false;
    try {
      const result = await options.save(submitted, values);
      await options.onSaved?.(result, {
        submitted, values,
        isCurrent: (name) => dirty.get(name) === versions.get(name),
      });
      for (const [name, version] of versions) {
        if (dirty.get(name) === version) dirty.delete(name);
      }
      failures = 0;
      loadError = "";
      saved = true;
      display(dirty.size ? "等待自动保存…" : "", dirty.size ? "" : "success");
    } catch (error) {
      display(`未保存：${error.message || "请求失败"}`, "error");
      // Retrying a settings patch is safe; keep draft values out of persistent browser storage.
      if ((!error.status || error.status >= 500) && failures < 3) {
        failures += 1;
        schedule(1000 * 2 ** failures);
      }
    } finally {
      saving = false;
      if (saved && dirty.size) schedule();
    }
  }

  const controller = {
    schedule,
    hasChanges: () => dirty.size > 0 || saving,
    isDirty: (name) => dirty.has(name),
    initialize() {
      initialized = true;
      loadError = "";
      if (dirty.size) schedule();
      else display("", "idle");
    },
    loadFailed(message) {
      loadError = `读取设置失败：${message}，点击重试`;
      display(loadError, "error");
    },
    edit(field, event) {
      if (!field.name || field.disabled || field.readOnly) return;
      revision += 1;
      dirty.set(field.name, revision);
      field.removeAttribute("aria-invalid");
      if (field.dataset.secretName) field.dataset.secretTouched = "true";
      failures = 0;
      display(loadError || "等待自动保存…", loadError ? "error" : "");
      window.clearTimeout(timer);
      if (event.isComposing || composing.has(field.name)) return;
      if (event.type === "input" && commitOnBlur(field)) return;
      // A text field's change event may arrive while it still has focus.
      schedule(event.type === "change" ? 0 : 700);
    },
    compose(field, active) {
      if (active) composing.add(field.name);
      else {
        composing.delete(field.name);
        if (!commitOnBlur(field)) schedule();
      }
    },
    blur(field) {
      if (dirty.has(field.name)) schedule(0);
    },
  };
  controllers.set(form, controller);
  form.addEventListener("submit", (event) => { event.preventDefault(); schedule(0); });
  retry?.addEventListener("click", () => {
    failures = 0;
    if (loadError) {
      display("正在重新读取设置…");
      Promise.resolve(options.load?.()).catch(() => {});
    } else schedule(0);
  });
  if (!eventsBound) {
    eventsBound = true;
    for (const type of ["input", "change"]) {
      document.addEventListener(type, (event) => controllers.get(event.target.form)?.edit(event.target, event));
    }
    document.addEventListener("compositionstart", (event) => controllers.get(event.target.form)?.compose(event.target, true));
    document.addEventListener("compositionend", (event) => controllers.get(event.target.form)?.compose(event.target, false));
    document.addEventListener("focusout", (event) => controllers.get(event.target.form)?.blur(event.target));
    window.addEventListener("online", resumeAutoSaves);
    window.addEventListener("beforeunload", (event) => {
      if ([...controllers.values()].some((item) => item.hasChanges())) {
        event.preventDefault();
        event.returnValue = "";
      }
    });
  }
  return controller;
}
