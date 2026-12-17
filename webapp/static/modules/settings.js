import { requestJson } from "./api.js";
import { loadBrushStatus } from "./brush.js";
import { autoSaveFor, bindAutoSave } from "./autosave.js";
import { closeDialog, openDialog } from "./dialogs.js";
import { $, setTestResult, showToast } from "./dom.js";
import { errorText, notifyErrorToast } from "./messages.js";
import { appAccessGranted, state } from "./state.js";
import { bindAllowedSubnets, renderAllowedSubnets, validateAllowedSubnets } from "./subnets.js";
import { loadTasks } from "./tasks.js";

export const CONNECTION_SETTING_FIELDS = [
  "web_host", "web_allowed_subnets", "qbit_url", "qbit_username", "qbit_password", "qbit_api_key",
  "qbit_verify_cert",
];

export const BRUSH_SETTING_FIELDS = [
  "mt_host", "mt_api_key", "mt_rss_url_brush", "mt_rss_url_movie", "use_ipv6_download",
  "qbit_default_category", "qbit_default_tags",
  "seedbox_auto_pause_tasks",
  "bark_seedbox_enabled", "bark_account_info_failure_enabled",
  "bark_seedbox_level", "bark_account_info_failure_level", "bark_brush_failure_enabled",
  "bark_brush_failure_level", "bark_download_complete_enabled", "bark_download_complete_level",
  "common_api_delay_min_seconds", "common_api_delay_max_seconds",
  "common_free_remaining_hours",
  "brush_enabled", "brush_interval_seconds", "brush_category", "brush_tags",
  "brush_candidate_reject_cache_minutes", "brush_rss_cache_enabled",
  "brush_rss_cache_free_status_enabled", "brush_rss_cache_download_ratio_enabled",
  "brush_rss_cache_free_time_enabled", "brush_rss_cache_size_enabled",
  "brush_rss_cache_publish_time_enabled", "brush_rss_cache_reset_daily", "brush_rss_cache_reset_on_start",
  "brush_min_torrent_size_gb", "brush_max_torrent_size_gb",
  "brush_seed_publish_before_hours",
  "brush_downloaders_to_seeders_ratio",
  "brush_max_space_gb", "brush_max_unfinished_downloads",
];

export const COMMON_SETTING_FIELDS = [
  "bark_enabled", "bark_api_key",
  "common_user_agent", "common_proxy_url", "common_update_check_enabled", "common_max_total_tasks", "common_brush_max_space_gb", "common_min_free_space_gb", "common_save_path", "common_torrent_dir",
  "common_auto_reannounce_enabled", "common_auto_reannounce_age_minutes",
  "common_auto_reannounce_interval_min_seconds", "common_auto_reannounce_interval_max_seconds",
  "common_auto_reannounce_peer_growth_percent", "common_auto_reannounce_max_attempts",
  "common_qbit_healthy_empty_confirmations", "common_log_retention_days",
];

export const GENERIC_SETTING_FIELDS = [
  "enabled", "interval_seconds", "name", "qbit_category", "qbit_tag", "rss_url",
  "max_space_gb", "min_torrent_size_gb", "max_torrent_size_gb",
  "publish_before_hours", "max_unfinished_downloads", "free_only", "free_remaining_hours",
  "downloaders_to_seeders_ratio", "nexusphp_url", "nexusphp_cookie", "nexusphp_torrents_path",
  "nexusphp_timezone", "nexusphp_proxy_url", "nexusphp_timeout_seconds", "nexusphp_request_delay_seconds",
  "nexusphp_auto_refresh_cookie", "kamept_user_id",
  "bark_cookie_expired_enabled", "bark_cookie_expired_level",
  "bark_examination_passed_enabled", "bark_examination_passed_level",
];

export const MAGIC_SETTING_FIELDS = [
  "magic_enabled", "magic_target_bonus", "magic_category", "magic_tags",
  "magic_snapshot_interval_seconds", "magic_candidate_refresh_seconds", "magic_history_candidate_interval_seconds",
  "magic_min_torrent_size_gb", "magic_max_torrent_size_gb", "magic_allow_2x_free",
  "magic_max_add_per_cycle", "magic_max_delete_per_cycle", "magic_max_details_per_cycle",
  "magic_candidate_failure_cooldown_seconds", "magic_max_space_gb",
  "magic_replacement_enabled", "magic_replacement_reserve_gb", "magic_replacement_min_delta_b",
  "magic_replacement_min_density_gain", "magic_replacement_max_size_delta_gb",
  "magic_replacement_max_size_growth_ratio", "magic_replacement_cooldown_hours",
  "magic_replacement_verify_snapshots", "magic_replacement_verify_timeout_seconds",
  "magic_max_site_snapshot_age_seconds", "magic_transient_failure_retry_seconds",
  "magic_stop_margin_bonus", "magic_resume_gap_bonus", "magic_excess_pause_margin_bonus",
];

export const PERCENT_SETTING_FIELDS = new Set([
  "magic_replacement_min_density_gain",
  "magic_replacement_max_size_growth_ratio",
]);

const SETTINGS_FORMS = ["connection-settings-form", "common-settings-form", "brush-settings-form", "generic-brush-settings-form", "magic-settings-form"];
let settingsLoad = null;
let sites = [];
let activeSiteId = "mteam-default";

function siteEnabled(site) {
  return Boolean(site.settings?.[site.adapter_type === "mteams" ? "brush_enabled" : "enabled"]);
}

function renderSiteTabs() {
  const tabs = $("#site-brush-tabs");
  tabs.replaceChildren();
  const orderedSites = [...sites].sort((a, b) => Number(!siteEnabled(a)) - Number(!siteEnabled(b)));
  for (const site of orderedSites) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "button secondary site-brush-tab";
    button.dataset.siteId = site.site_id;
    button.setAttribute("role", "tab");
    button.setAttribute("aria-selected", String(site.site_id === activeSiteId));
    button.textContent = `${site.name}${siteEnabled(site) ? "" : " · 已停用"}`;
    tabs.append(button);
  }
  const globalLimit = Number(state.settings.common_brush_max_space_gb || 0);
  const finite = sites.map((site) => Number(site.brush_space_limit_gb || 0));
  const summary = $("#site-space-summary");
  const selected = sites.find((site) => site.site_id === activeSiteId);
  const status = selected?.brush_status || {};
  $("#delete-site").disabled = !selected;
  $("#site-brush-runtime-status").textContent = `${selected?.name || "站点"}：${
    !siteEnabled(selected || {}) ? "已停用" : status.running ? "正在运行" : status.scheduler_ready ? "等待下一轮" : "等待配置"
  }；已追踪 ${Number(status.tracked_count || 0)} 个任务。`;
  if (!globalLimit || finite.some((limit) => !limit)) {
    summary.textContent = "总上限或部分站点上限未设置；添加任务时仍分别检查已设置的上限。";
  } else {
    const total = finite.reduce((sum, limit) => sum + limit, 0);
    summary.textContent = globalLimit < total
      ? `总刷流上限 ${globalLimit} GB 小于各站上限之和 ${total} GB；总额度会先限制新增任务。`
      : `总刷流上限 ${globalLimit} GB 大于或等于各站上限之和 ${total} GB；各站独立额度会先限制新增任务。`;
  }
}

export function bindSiteSettingsUi() {
  function hasPendingSiteChanges() {
    const activeForm = $(activeSiteId === "mteam-default" || sites.find((site) => site.site_id === activeSiteId)?.adapter_type === "mteams"
      ? "#brush-settings-form" : "#generic-brush-settings-form");
    if (!autoSaveFor(activeForm)?.hasChanges()) return false;
    showToast("当前站点有未保存的修改，请先点击“确认保存”并等待完成。");
    return true;
  }
  $("#site-brush-tabs").addEventListener("click", (event) => {
    const button = event.target.closest("[data-site-id]");
    if (!button || button.dataset.siteId === activeSiteId) return;
    if (hasPendingSiteChanges()) return;
    activeSiteId = button.dataset.siteId;
    fillSettings(state.settings);
    renderSiteTabs();
  });
  const deleteButton = $("#delete-site");
  let deletePending = false;
  deleteButton.addEventListener("click", async () => {
    if (deletePending || hasPendingSiteChanges()) return;
    const selected = sites.find((site) => site.site_id === activeSiteId);
    if (!selected || !window.confirm(`删除站点“${selected.name}”？该站点服务将停止，连接配置将移除。已有下载任务和历史数据会保留。`)) return;
    deletePending = true;
    deleteButton.disabled = true;
    try {
      const result = await requestJson(`/api/sites/${encodeURIComponent(selected.site_id)}`, { method: "DELETE" });
      sites = sites.filter((site) => site.site_id !== selected.site_id);
      activeSiteId = sites.find(siteEnabled)?.site_id || sites[0]?.site_id || "";
      await loadSettings();
      await loadBrushStatus({ force: true });
      showToast(result.message);
    } catch (error) {
      notifyErrorToast(error);
    } finally {
      deletePending = false;
      deleteButton.disabled = sites.length === 0;
    }
  });
  const createDialog = $("#site-create-dialog");
  $("#add-site").addEventListener("click", () => {
    if (!hasPendingSiteChanges()) {
      setTestResult("site-create-status", "");
      openDialog(createDialog);
    }
  });
  $("#site-create-close").addEventListener("click", () => closeDialog(createDialog));
  const createForm = $("#site-create-form");
  createForm.elements.namedItem("adapter_type").addEventListener("change", () => {
    const kind = createForm.elements.namedItem("adapter_type").value;
    const generic = kind === "generic";
    const showCreateFields = (selector, visible) => createForm.querySelectorAll(selector).forEach((element) => {
      element.hidden = !visible;
      element.querySelectorAll("input, select, textarea").forEach((field) => { field.disabled = !visible; });
    });
    showCreateFields("[data-generic-create]", generic);
    createForm.elements.namedItem("rss_url").required = generic;
    showCreateFields("[data-kamept-create]", kind === "kamept");
    if (kind === "kamept" && !createForm.elements.namedItem("nexusphp_url").value) {
      createForm.elements.namedItem("nexusphp_url").value = "https://kamept.com";
    }
    showCreateFields("[data-nexusphp-create]", ["nexusphp", "kamept"].includes(kind));
  });
  createForm.elements.namedItem("adapter_type").dispatchEvent(new Event("change"));
  createForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (hasPendingSiteChanges()) return;
    if (document.activeElement?.form === createForm && ["INPUT", "SELECT", "TEXTAREA"].includes(document.activeElement.tagName)) {
      setTestResult("site-create-status", "请先离开正在编辑的设置项，再点击“创建站点”。");
      return;
    }
    const submit = createForm.querySelector('button[type="submit"]');
    submit.disabled = true;
    const kind = createForm.elements.namedItem("adapter_type").value;
    const name = createForm.elements.namedItem("name").value.trim();
    const settings = kind === "generic" ? {
      ...(createForm.elements.namedItem("qbit_tag").value.trim() ? { qbit_tag: createForm.elements.namedItem("qbit_tag").value.trim() } : {}),
      rss_url: createForm.elements.namedItem("rss_url").value.trim(),
    } : ["nexusphp", "kamept"].includes(kind) ? {
      nexusphp_url: createForm.elements.namedItem("nexusphp_url").value.trim(),
      nexusphp_cookie: createForm.elements.namedItem("nexusphp_cookie").value.trim(),
      nexusphp_auto_refresh_cookie: createForm.elements.namedItem("nexusphp_auto_refresh_cookie").checked,
      ...(kind === "kamept" ? { kamept_user_id: createForm.elements.namedItem("kamept_user_id").value.trim() } : {}),
    } : {};
    setTestResult("site-create-status", "正在创建…");
    try {
      const created = await requestJson("/api/sites", {
        method: "POST", body: JSON.stringify({ adapter_type: kind, name, settings }), notifyErrors: false,
      });
      const response = await requestJson("/api/sites", { notifyErrors: false });
      sites = response.items || [];
      void loadBrushStatus();
      activeSiteId = created.site_id;
      createForm.reset();
      createForm.elements.namedItem("adapter_type").dispatchEvent(new Event("change"));
      closeDialog(createDialog);
      fillSettings(state.settings);
      renderSiteTabs();
      setTestResult("site-create-status", "站点已创建", true);
    } catch (error) {
      setTestResult("site-create-status", errorText(error), false);
    } finally {
      submit.disabled = false;
    }
  });
}

async function loadPendingDownloads() {
  const panel = $("#pending-downloads-panel");
  const list = $("#pending-downloads-items");
  if (!panel || !list) return;
  try {
    const { items = [] } = await requestJson("/api/downloads/pending", { notifyErrors: false });
    list.replaceChildren();
    panel.hidden = items.length === 0;
    for (const item of items) {
      const row = document.createElement("div");
      row.className = "test-line";
      const label = document.createElement("span");
      label.textContent = `${item.site_name} · ${item.name || "未命名种子"}`;
      const check = document.createElement("button");
      check.type = "button";
      check.className = "button secondary small";
      check.textContent = "核对任务";
      check.disabled = ["reserved", "submitting"].includes(item.status);
      let confirmAbsent = false;
      check.addEventListener("click", async () => {
        check.disabled = true;
        try {
          const result = await requestJson("/api/downloads/resolve", {
            method: "POST", body: JSON.stringify({ token: item.token, confirm_absent: confirmAbsent }),
            notifyErrors: false,
          });
          showToast(result.message);
          if (result.status === "absent") {
            confirmAbsent = true;
            check.textContent = "确认请求已结束且任务不存在，解除预留";
          } else {
            await loadPendingDownloads();
          }
        } catch (error) {
          showToast(errorText(error));
        } finally {
          check.disabled = false;
        }
      });
      row.append(label, check);
      list.append(row);
    }
  } catch (error) {
    // A secondary diagnostic read must not block editing connection settings.
    list.textContent = errorText(error);
    panel.hidden = false;
  }
}

export async function loadSettings() {
  if (settingsLoad) return settingsLoad;
  settingsLoad = Promise.all([
    requestJson("/api/settings", { notifyErrors: false }),
    requestJson("/api/sites", { notifyErrors: false }),
  ]).then(([data, siteData]) => {
    state.settings = data;
    sites = siteData.items || [];
    if (!sites.some((site) => site.site_id === activeSiteId)) activeSiteId = sites.find(siteEnabled)?.site_id || sites[0]?.site_id || "";
    fillSettings(data);
    renderSiteTabs();
    void loadPendingDownloads();
  }).catch((error) => {
    for (const id of SETTINGS_FORMS) autoSaveFor($(`#${id}`))?.loadFailed(error.message);
    throw error;
  }).finally(() => { settingsLoad = null; });
  return settingsLoad;
}

export function readSettingsForm(formId) {
  const form = $(`#${formId}`);
  const fields = formId === "connection-settings-form"
    ? CONNECTION_SETTING_FIELDS
    : formId === "common-settings-form"
      ? COMMON_SETTING_FIELDS
      : formId === "brush-settings-form"
        ? BRUSH_SETTING_FIELDS
        : formId === "generic-brush-settings-form"
          ? GENERIC_SETTING_FIELDS
          : MAGIC_SETTING_FIELDS;
  const values = {};
  for (const name of fields) {
    const field = form.elements.namedItem(name);
    if (!field || field.disabled || (field.dataset.secretName && field.dataset.secretTouched !== "true")) continue;
    if (field.type === "checkbox") values[name] = field.checked;
    else if (PERCENT_SETTING_FIELDS.has(name)) values[name] = Number(field.value) / 100;
    else values[name] = field.type === "password" ? field.value : field.value.trim();
  }
  return values;
}

export function renderTorrentDirectoryStatus(data) {
  const status = data.torrent_directory_status;
  const warning = $("#torrent-directory-warning");
  const effective = $("#torrent-directory-effective");
  if (!warning || !effective) return;
  warning.textContent = status?.warning || "";
  warning.hidden = !status?.warning;
  warning.classList.toggle("error", status?.available === false);
  effective.textContent = status?.effective_path ? `当前种子文件保存目录：${status.effective_path}` : "";
  effective.hidden = !status?.effective_path;
}

export function fillSettings(data) {
  renderTorrentDirectoryStatus(data);
  const connectionForm = $("#connection-settings-form");
  const commonForm = $("#common-settings-form");
  const brushForm = $("#brush-settings-form");
  const genericForm = $("#generic-brush-settings-form");
  const magicForm = $("#magic-settings-form");
  const currentSite = sites.find((site) => site.site_id === activeSiteId);
  const brushData = activeSiteId === "mteam-default" ? data : currentSite?.settings || {};
  const browserSite = ["nexusphp", "kamept"].includes(currentSite?.adapter_type);
  brushForm.hidden = !currentSite || currentSite.adapter_type !== "mteams";
  genericForm.hidden = !currentSite || currentSite.adapter_type === "mteams";
  genericForm.querySelectorAll("[data-nexusphp-setting], [data-rss-setting], [data-kamept-setting]").forEach((element) => {
    const hidden = element.hasAttribute("data-kamept-setting") ? currentSite?.adapter_type !== "kamept"
      : element.hasAttribute("data-nexusphp-setting") ? !browserSite : browserSite;
    element.hidden = hidden;
    element.querySelectorAll("input, select, textarea").forEach((field) => { field.disabled = hidden; });
  });
  genericForm.querySelector("legend").textContent = currentSite?.adapter_type === "kamept" ? "KamePT 刷流" : browserSite ? "NexusPHP 刷流" : "通用 RSS 刷流";
  brushForm.querySelectorAll("[data-default-mteam-only]").forEach((element) => {
    element.hidden = activeSiteId !== "mteam-default";
  });
  for (const [form, fields] of [
    [connectionForm, CONNECTION_SETTING_FIELDS],
    [commonForm, COMMON_SETTING_FIELDS],
    [brushForm, BRUSH_SETTING_FIELDS],
    [genericForm, GENERIC_SETTING_FIELDS],
    [magicForm, MAGIC_SETTING_FIELDS],
  ]) {
    if (!form) continue;
    for (const name of fields) {
      const field = form.elements.namedItem(name);
      if (!field || autoSaveFor(form)?.isDirty(name)) continue;
      if (field.dataset.secretName) {
        field.value = "";
        field.type = "password";
        continue;
      }
      const source = form === brushForm ? brushData : form === genericForm
        ? { ...currentSite?.settings, name: currentSite?.name } : data;
      if (source[name] === undefined) continue;
      if (field.type === "checkbox") field.checked = source[name] === true;
      else if (PERCENT_SETTING_FIELDS.has(name)) field.value = Number(source[name] ?? 0) * 100;
      else field.value = source[name] ?? "";
    }
  }
  renderAllowedSubnets();
  if (magicForm) {
    const target = magicForm.elements.namedItem("magic_target_bonus");
    const output = $("#magic-target-output");
    if (target && output) output.textContent = target.value;
  }
  updateBrushSpaceLimitHint();
  const proxyField = commonForm?.elements.namedItem("common_proxy_url");
  const proxyHint = $("#common-proxy-hint");
  if (proxyField) {
    proxyField.disabled = Boolean(data.runtime_in_docker);
  }
  if (proxyHint) {
    proxyHint.textContent = data.runtime_in_docker
      ? "当前为 Docker 环境：请在启动时修改 Docker 环境变量（HTTP_PROXY / HTTPS_PROXY / NO_PROXY）；若为非 Docker 环境启动，则可在此保存至配置文件。"
      : "提示：启动时默认读取环境变量；非 Docker 环境保存后将写入配置文件并即时生效。若使用 Docker 部署，可在启动时修改 Docker 环境变量。";
  }
  const status = data.secret_status || {};
  for (const form of [connectionForm, commonForm, brushForm, genericForm]) {
    form.querySelectorAll("[data-secret-name]").forEach((field) => {
      const sourceStatus = (form === brushForm || form === genericForm) && activeSiteId !== "mteam-default"
        ? currentSite?.secret_status || {} : status;
      const configured = sourceStatus[field.dataset.secretName] === true;
      field.dataset.hasSavedSecret = String(configured);
      field.placeholder = configured ? "********" : "未设置";
      if (!autoSaveFor(form)?.isDirty(field.name)) field.dataset.secretTouched = "false";
    });
  }
  $("#bark-api-key-status").textContent = status.bark_api_key ? "API Key 已设置" : "API Key 尚未设置";
  for (const form of [connectionForm, commonForm, brushForm, genericForm, magicForm]) autoSaveFor(form)?.initialize();
}

export function updateBrushSpaceLimitHint() {
  const globalLimit = Number($("#common-settings-form").elements.namedItem("common_brush_max_space_gb").value);
  const siteLimit = Number($("#brush-settings-form").elements.namedItem("brush_max_space_gb").value);
  const siteName = sites.find((site) => site.site_id === activeSiteId)?.name || "M-Team";
  const hint = $("#brush-space-limit-hint");
  if (!hint) return;
  const globalValid = Number.isFinite(globalLimit) && globalLimit > 0;
  const siteValid = Number.isFinite(siteLimit) && siteLimit > 0;
  if (globalValid && siteValid && globalLimit < siteLimit) {
    hint.textContent = `${siteName} 上限 ${siteLimit} GB 高于总刷流上限 ${globalLimit} GB；实际以总刷流上限为准。`;
  } else if (globalValid && siteValid && globalLimit > siteLimit) {
    hint.textContent = `总刷流上限 ${globalLimit} GB 高于 ${siteName} 上限 ${siteLimit} GB；实际以本站上限为准。`;
  } else if (globalValid && siteValid) {
    hint.textContent = `总刷流上限与 ${siteName} 上限均为 ${siteLimit} GB。`;
  } else if (globalValid) {
    hint.textContent = `${siteName} 未设独立上限；实际以总刷流上限 ${globalLimit} GB 为准。`;
  } else if (siteValid) {
    hint.textContent = `总刷流空间未设上限；实际以 ${siteName} 上限 ${siteLimit} GB 为准。`;
  } else {
    hint.textContent = `总刷流空间和 ${siteName} 空间均未设上限；磁盘剩余空间下限仍生效。`;
  }
}

export async function toggleSecretField(button) {
  const input = button.closest(".secret-control")?.querySelector("input");
  if (!input) return;
  if (input.type === "password") {
    if (!input.value && input.dataset.hasSavedSecret === "true" && input.dataset.secretName) {
      button.disabled = true;
      try {
        const query = new URLSearchParams({ name: input.dataset.secretName });
        const route = ["brush-settings-form", "generic-brush-settings-form"].includes(input.form?.id) && activeSiteId !== "mteam-default"
          ? `/api/sites/${encodeURIComponent(activeSiteId)}/secrets` : "/api/settings/secrets";
        const result = await requestJson(`${route}?${query}`);
        if (input.dataset.secretTouched !== "true") input.value = result.value || "";
      } catch (error) {
        notifyErrorToast(error);
        return;
      } finally {
        button.disabled = false;
      }
    }
    input.type = "text";
    button.setAttribute("aria-label", "隐藏内容");
    button.title = "隐藏内容";
  } else {
    input.type = "password";
    button.setAttribute("aria-label", "显示内容");
    button.title = "显示内容";
  }
}

export function hideSecretField(input) {
  if (!input) return;
  input.type = "password";
  const button = input.closest(".secret-control")?.querySelector(".secret-toggle");
  if (button) {
    button.setAttribute("aria-label", "显示内容");
    button.title = "显示内容";
  }
}

export function bindSettingsAutoSave() {
  bindAllowedSubnets();
  for (const id of SETTINGS_FORMS) {
    const form = $(`#${id}`);
    bindAutoSave(form, {
      ready: appAccessGranted,
      load: loadSettings,
      read: () => readSettingsForm(id),
      validate: validateSettings,
      save: (payload) => {
        if (id === "generic-brush-settings-form" || id === "brush-settings-form" && activeSiteId !== "mteam-default") {
          const { name, ...settings } = payload;
          return requestJson(`/api/sites/${encodeURIComponent(activeSiteId)}`, {
            method: "POST",
            body: JSON.stringify({ ...(name !== undefined ? { name } : {}), settings }),
            notifyErrors: false,
          });
        }
        return requestJson("/api/settings", {
          method: "POST", body: JSON.stringify(payload), notifyErrors: false,
        });
      },
      async onSaved(response, { submitted, isCurrent }) {
        const siteForm = id === "brush-settings-form" && activeSiteId !== "mteam-default"
          || id === "generic-brush-settings-form";
        const data = siteForm
          ? { ...response.settings, name: response.name, secret_status: response.secret_status }
          : response;
        if (siteForm) {
          const index = sites.findIndex((site) => site.site_id === response.site_id);
          if (index >= 0) sites[index] = { ...sites[index], ...response };
        } else {
          state.settings = data;
          if (id === "brush-settings-form") {
            const selected = sites.find((site) => site.site_id === "mteam-default");
            if (selected) selected.settings = { ...selected.settings, ...data };
          }
          renderTorrentDirectoryStatus(data);
        }
        for (const name of Object.keys(submitted)) {
          const field = form.elements.namedItem(name);
          if (!field || !isCurrent(name)) continue;
          if (field.dataset.secretName) {
            const configured = data.secret_status?.[name] === true;
            field.dataset.hasSavedSecret = String(configured);
            field.dataset.secretTouched = "false";
            field.placeholder = configured ? "********" : "未设置";
          } else if (field.type === "checkbox") field.checked = data[name] === true;
          else if (PERCENT_SETTING_FIELDS.has(name)) field.value = Number(data[name] ?? 0) * 100;
          else if (data[name] !== undefined) field.value = data[name];
        }
        if (id === "connection-settings-form") renderAllowedSubnets();
        if (id === "common-settings-form") $("#bark-api-key-status").textContent = data.secret_status?.bark_api_key ? "API Key 已设置" : "API Key 尚未设置";
        if (id === "connection-settings-form" && Object.keys(submitted).some(key => key.startsWith("qbit_"))) {
          await loadTasks();
          await loadBrushStatus({ force: true });
        }
        if (submitted.common_brush_max_space_gb !== undefined || submitted.brush_max_space_gb !== undefined
            || submitted.max_space_gb !== undefined || submitted.name !== undefined
            || submitted.brush_enabled !== undefined || submitted.enabled !== undefined
            || submitted.rss_url !== undefined || submitted.mt_rss_url_brush !== undefined
            || submitted.mt_api_key !== undefined) {
          try {
            sites = (await requestJson("/api/sites", { notifyErrors: false })).items || sites;
            void loadBrushStatus();
            renderSiteTabs();
            updateBrushSpaceLimitHint();
  const proxyField = commonForm?.elements.namedItem("common_proxy_url");
  const proxyHint = $("#common-proxy-hint");
  if (proxyField) {
    proxyField.disabled = Boolean(data.runtime_in_docker);
  }
  if (proxyHint) {
    proxyHint.textContent = data.runtime_in_docker
      ? "当前为 Docker 环境：请在启动时修改 Docker 环境变量（HTTP_PROXY / HTTPS_PROXY / NO_PROXY）；若为非 Docker 环境启动，则可在此保存至配置文件。"
      : "提示：启动时默认读取环境变量；非 Docker 环境保存后将写入配置文件并即时生效。若使用 Docker 部署，可在启动时修改 Docker 环境变量。";
  }
          } catch (_error) { /* The saved setting remains valid. */ }
        }
      },
    });
  }
}

export function validateSettings(values) {
  if (values.web_allowed_subnets !== undefined) {
    const invalidSubnet = validateAllowedSubnets();
    if (invalidSubnet) return invalidSubnet;
  }
  for (const [low, high, label] of [
    ["common_api_delay_min_seconds", "common_api_delay_max_seconds", "API 请求间隔"],
    ["common_auto_reannounce_interval_min_seconds", "common_auto_reannounce_interval_max_seconds", "reannounce 间隔"],
    ["brush_min_torrent_size_gb", "brush_max_torrent_size_gb", "刷流种子大小"],
    ["magic_min_torrent_size_gb", "magic_max_torrent_size_gb", "刷魔种子大小"],
    ["min_torrent_size_gb", "max_torrent_size_gb", "通用站点种子大小"],
  ]) {
    if (values[low] !== undefined && Number(values[low]) > Number(values[high])) {
      return `${label}的最小值不能大于最大值`;
    }
  }
  if (values.web_host !== undefined) {
    const host = values.web_host.trim();
    if (!host) return "请填写网页监听地址";
    if (/^[0-9.]+$/.test(host)) {
      const octets = host.split(".");
      const validIPv4 = octets.length === 4 && octets.every((octet) => {
        const value = Number(octet);
        return octet.length > 0 && !(octet.length > 1 && octet.startsWith("0"))
          && Number.isInteger(value) && value >= 0 && value <= 255;
      });
      if (!validIPv4) return "IPv4 监听地址请填写完整地址，例如 192.168.1.10";
    } else if (host.includes(":")) {
      try {
        new URL(`http://[${host}]/`);
      } catch {
        return "IPv6 监听地址格式无效，请填写有效的 IPv6 地址";
      }
    } else {
      const hostname = host.endsWith(".") ? host.slice(0, -1) : host;
      const labels = hostname.split(".");
      const validHostname = hostname.length <= 253 && labels.every((label) => (
        label.length > 0 && label.length <= 63
        && /^[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?$/.test(label)
      ));
      if (!validHostname) return "网页监听地址格式无效，请填写 IP 地址或有效的主机名";
    }
  }
  return "";
}

export async function testService(service) {
  const resultId = service === "rss" ? "test-rss" : `test-${service}`;
  setTestResult(resultId, "测试中…");
  try {
    const browserSite = ["nexusphp", "kamept"].includes(sites.find(site => site.site_id === activeSiteId)?.adapter_type);
    const formId = service === "bark" ? "common-settings-form" : service === "qbit" ? "connection-settings-form" : service === "nexusphp" || browserSite && service.startsWith("bark") ? "generic-brush-settings-form" : "brush-settings-form";
    const route = activeSiteId !== "mteam-default" && !["qbit", "bark"].includes(service)
      ? `/api/sites/${encodeURIComponent(activeSiteId)}/test/${service}` : `/api/test/${service}`;
    const data = await requestJson(route, {
      method: "POST",
      body: JSON.stringify(readSettingsForm(formId)),
    });
    const detail = service === "qbit"
      ? `版本：${data.version}`
      : service === "rss"
        ? `条目：${data.items}`
        : service === "mteam"
          ? `结果数：${data.total}`
          : "";
    setTestResult(resultId, detail ? `${data.message}（${detail}）` : data.message, true);
    if (service === "qbit") {
      await loadTasks();
      await loadBrushStatus({ force: true });
    }
  } catch (error) {
    setTestResult(resultId, errorText(error), false);
  }
}
