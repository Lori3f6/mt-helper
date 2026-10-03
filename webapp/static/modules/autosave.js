// One write queue for all settings forms. Only acknowledged revisions are cleared.
const controllers = new Map();
let writes = Promise.resolve();
let eventsBound = false;

export function autoSaveFor(form) { return controllers.get(form); }

export function resumeAutoSaves() {
  for (const controller of controllers.values()) controller.schedule(0);
}

export function formHasOnlyParameters(form) {
  const fields = [...form.elements].filter((field) => field.name && !field.readOnly
    && !["button", "submit", "reset"].includes(field.type));
  return fields.length > 0 && fields.every((field) => (
    !field.dataset.secretName
    && !/(?:^|_)(?:ip|host|port|domain|address|url|path|dir|username|password)(?:_|$)/i.test(field.name.replace(/([a-z])([A-Z])/g, "$1_$2"))
    && (["number", "range", "checkbox"].includes(field.type) || field.dataset.parameter === "true")
  ));
}

export function bindAutoSave(form, options) {
  const manual = options.manual === true || !formHasOnlyParameters(form);
  form.dataset.saveMode = manual ? "manual" : "auto";
  for (const field of form.elements) {
    if (field.type === "number") field.required = !field.disabled;
  }
  const dirty = new Map();
  const blurred = new Map();
  const composing = new Set();
  const status = form.querySelector("[data-autosave-status]");
  const feedback = status.closest("[data-autosave-feedback]");
  const retry = form.querySelector("[data-autosave-retry]");
  const saveButton = form.querySelector("[data-settings-save]");
  if (saveButton) saveButton.hidden = !manual;
  const banner = form.querySelector(".settings-autosave-banner");
  if (banner) banner.textContent = manual
    ? "本表单包含连接、目录或标识配置。修改后，请点击“确认保存”应用整张表单。"
    : "参数修改后，离开设置项时自动保存并应用。";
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
    if (feedback) feedback.hidden = !manual && !message;
    form.dataset.saveState = kind || "pending";
    if (retry) retry.hidden = kind !== "error";
    if (saveButton) saveButton.disabled = !initialized || !dirty.size || saving || queued;
  }

  function pendingMessage() {
    return manual ? "修改尚未保存，请点击“确认保存”" : "离开设置项后自动保存";
  }

  function schedule(delay = 0) {
    if (manual) return;
    window.clearTimeout(timer);
    if (!dirty.size || !initialized || ![...dirty].some(([name, version]) => blurred.get(name) === version)) return;
    dueAt = Date.now() + delay;
    timer = window.setTimeout(() => {
      if (queued) return;
      queued = true;
      writes = writes.then(() => send(), () => send());
    }, delay);
  }

  function readValidated() {
    for (const field of form.elements) {
      if (field.willValidate && !field.validity.valid) field.setAttribute("aria-invalid", "true");
      else field.removeAttribute("aria-invalid");
    }
    if (!form.checkValidity()) {
      display("请完成或修正标记的设置项后保存", "warning");
      return null;
    }
    const values = options.read();
    const invalid = options.validate?.(values);
    if (invalid) {
      display(invalid, "warning");
      return null;
    }
    return values;
  }

  function confirm() {
    if (!initialized || !dirty.size || saving || queued) return;
    const focused = document.activeElement;
    if (composing.size || focused?.form === form && ["INPUT", "SELECT", "TEXTAREA"].includes(focused.tagName)) {
      display("请先离开正在编辑的设置项，再点击“确认保存”");
      return;
    }
    const values = readValidated();
    if (!values) return;
    const confirmation = { values, versions: new Map(dirty) };
    queued = true;
    display("等待保存…");
    writes = writes.then(() => send(confirmation), () => send(confirmation));
  }

  async function send(confirmation = null) {
    queued = false;
    if (!dirty.size || saving || !initialized || manual && !confirmation) return;
    if (!manual && dueAt > Date.now()) {
      schedule(dueAt - Date.now());
      return;
    }
    if (options.ready && !options.ready()) {
      display(manual ? "登录后点击“确认保存”" : "登录后继续自动保存");
      return;
    }
    const focused = document.activeElement;
    if (composing.size) return;
    const versions = confirmation?.versions || new Map([...dirty].filter(([name, version]) => (
      blurred.get(name) === version && !(focused?.form === form && focused.name === name)
    )));
    if (!versions.size) { display(pendingMessage()); return; }
    const values = confirmation?.values || readValidated();
    if (!values) return;
    const submitted = {};
    for (const [name, version] of versions) {
      if (Object.hasOwn(values, name)) submitted[name] = values[name];
      else if (dirty.get(name) === version) dirty.delete(name);
    }
    if (!Object.keys(submitted).length) return;
    saving = true;
    display(manual ? "正在保存…" : "正在自动保存…");
    let saved = false;
    try {
      const result = await options.save(submitted, values);
      await options.onSaved?.(result, {
        submitted, values,
        isCurrent: (name) => dirty.get(name) === versions.get(name),
      });
      for (const [name, version] of versions) {
        if (dirty.get(name) === version) {
          dirty.delete(name);
          blurred.delete(name);
        }
      }
      failures = 0;
      loadError = "";
      saved = true;
      display(dirty.size ? pendingMessage() : manual ? "已保存" : "", dirty.size ? "" : "success");
    } catch (error) {
      display(`未保存：${error.message || "请求失败"}`, "error");
      // Retrying a settings patch is safe; keep draft values out of persistent browser storage.
      if (!manual && (!error.status || error.status >= 500) && failures < 3) {
        failures += 1;
        schedule(1000 * 2 ** failures);
      }
    } finally {
      saving = false;
      if (saved && dirty.size) schedule();
      if (saveButton) saveButton.disabled = !initialized || !dirty.size || queued;
    }
  }

  const controller = {
    schedule,
    confirm,
    hasChanges: () => dirty.size > 0 || saving,
    isDirty: (name) => dirty.has(name),
    initialize() {
      initialized = true;
      loadError = "";
      if (dirty.size) { display(pendingMessage()); schedule(); }
      else display("", "idle");
    },
    loadFailed(message) {
      loadError = `读取设置失败：${message}，点击重试`;
      display(loadError, "error");
    },
    edit(field) {
      if (!field.name || field.disabled || field.readOnly) return;
      revision += 1;
      dirty.set(field.name, revision);
      blurred.delete(field.name);
      field.removeAttribute("aria-invalid");
      if (field.dataset.secretName) field.dataset.secretTouched = "true";
      failures = 0;
      display(loadError || pendingMessage(), loadError ? "error" : "");
      window.clearTimeout(timer);
      // All edits stay local until focus leaves this particular setting.
    },
    compose(field, active) {
      if (active) composing.add(field.name);
      else {
        composing.delete(field.name);
        if (blurred.get(field.name) === dirty.get(field.name)) schedule();
      }
    },
    blur(field) {
      if (dirty.has(field.name)) {
        blurred.set(field.name, dirty.get(field.name));
        schedule(0);
      }
    },
  };
  controllers.set(form, controller);
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    if (manual) confirm();
    else schedule(0);
  });
  retry?.addEventListener("click", () => {
    failures = 0;
    if (loadError) {
      display("正在重新读取设置…");
      Promise.resolve(options.load?.()).catch(() => {});
    } else if (manual) confirm();
    else schedule(0);
  });
  if (!eventsBound) {
    eventsBound = true;
    for (const type of ["input", "change"]) {
      document.addEventListener(type, (event) => controllers.get(event.target.form)?.edit(event.target));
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
  display("", "idle");
  return controller;
}
