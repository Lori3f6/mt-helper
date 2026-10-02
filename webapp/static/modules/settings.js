import { requestJson } from "./api.js";
import { autoSaveFor, bindAutoSave } from "./autosave.js";
import { $, setTestResult } from "./dom.js";
import { errorText, notifyErrorToast } from "./messages.js";
import { appAccessGranted, state } from "./state.js";

export const CONNECTION_SETTING_FIELDS = [
  "web_host", "web_allowed_subnets", "qbit_url", "qbit_username", "qbit_password", "qbit_api_key",
  "qbit_default_category", "qbit_default_tags", "qbit_verify_cert",
  "mt_host", "mt_api_key", "mt_rss_url_brush", "mt_rss_url_movie",
  "use_ipv6_download",
];

export const BRUSH_SETTING_FIELDS = [
  "brush_enabled", "brush_interval_seconds", "brush_category", "brush_tags",
  "brush_candidate_reject_cache_minutes", "brush_rss_cache_enabled",
  "brush_rss_cache_free_status_enabled", "brush_rss_cache_download_ratio_enabled",
  "brush_rss_cache_free_time_enabled", "brush_rss_cache_size_enabled",
  "brush_rss_cache_publish_time_enabled", "brush_rss_cache_reset_daily", "brush_rss_cache_reset_on_start",
  "brush_check_tracker_status",
  "brush_min_torrent_size_gb", "brush_max_torrent_size_gb",
  "brush_seed_publish_before_hours",
  "brush_downloaders_to_seeders_ratio",
  "brush_max_space_gb", "brush_max_unfinished_downloads",
  "brush_retention_downloaders_to_seeders_ratio", "brush_retention_upload_mb_per_hour",
  "brush_retention_min_seeding_hours", "brush_score_min", "brush_score_min_minutes",
  "brush_max_score_deletes_per_cycle",
];

export const COMMON_SETTING_FIELDS = [
  "common_user_agent", "common_max_total_tasks", "common_brush_max_space_gb", "common_min_free_space_gb", "common_save_path", "common_torrent_dir",
  "common_auto_reannounce_enabled", "common_auto_reannounce_age_minutes",
  "common_auto_reannounce_interval_min_seconds", "common_auto_reannounce_interval_max_seconds",
  "common_auto_reannounce_peer_growth_percent", "common_auto_reannounce_max_attempts",
  "seedbox_auto_pause_tasks",
  "bark_enabled", "bark_api_key", "bark_seedbox_enabled", "bark_account_info_failure_enabled",
  "bark_seedbox_level", "bark_account_info_failure_level", "bark_brush_failure_enabled",
  "bark_brush_failure_level", "bark_download_complete_enabled", "bark_download_complete_level",
  "common_qbit_healthy_empty_confirmations", "common_api_delay_min_seconds", "common_api_delay_max_seconds",
  "common_free_remaining_hours", "common_incomplete_timeout_hours",
  "common_incomplete_timeout_same_as_free_time", "common_delete_unfinished_not_free",
  "common_stall_dl_timeout_minutes", "common_stall_dl_cooldown_hours", "common_log_retention_days",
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

const SETTINGS_FORMS = ["connection-settings-form", "common-settings-form", "brush-settings-form", "magic-settings-form"];
let settingsLoad = null;

export async function loadSettings() {
  if (settingsLoad) return settingsLoad;
  settingsLoad = requestJson("/api/settings", { notifyErrors: false }).then((data) => {
    state.settings = data;
    fillSettings(data);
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

export function fillSettings(data) {
  const connectionForm = $("#connection-settings-form");
  const commonForm = $("#common-settings-form");
  const brushForm = $("#brush-settings-form");
  const magicForm = $("#magic-settings-form");
  for (const [form, fields] of [
    [connectionForm, CONNECTION_SETTING_FIELDS],
    [commonForm, COMMON_SETTING_FIELDS],
    [brushForm, BRUSH_SETTING_FIELDS],
    [magicForm, MAGIC_SETTING_FIELDS],
  ]) {
    if (!form) continue;
    for (const name of fields) {
      const field = form.elements.namedItem(name);
      if (!field || autoSaveFor(form)?.isDirty(name)) continue;
      if (data[name] === undefined) continue;
      if (field.type === "checkbox") field.checked = data[name] === true;
      else if (PERCENT_SETTING_FIELDS.has(name)) field.value = Number(data[name] ?? 0) * 100;
      else field.value = data[name] ?? "";
    }
  }
  if (magicForm) {
    const target = magicForm.elements.namedItem("magic_target_bonus");
    const output = $("#magic-target-output");
    if (target && output) output.textContent = target.value;
  }
  syncIncompleteTimeoutField();
  updateBrushSpaceLimitHint();
  const status = data.secret_status || {};
  for (const form of [connectionForm, commonForm]) {
    form.querySelectorAll("[data-secret-name]").forEach((field) => {
      const configured = status[field.dataset.secretName] === true;
      field.dataset.hasSavedSecret = String(configured);
      field.placeholder = configured ? "********" : "未设置";
      if (!autoSaveFor(form)?.isDirty(field.name)) field.dataset.secretTouched = "false";
    });
  }
  $("#bark-api-key-status").textContent = status.bark_api_key ? "API Key 已设置" : "API Key 尚未设置";
  for (const form of [connectionForm, commonForm, brushForm, magicForm]) autoSaveFor(form)?.initialize();
}

export function syncIncompleteTimeoutField() {
  const form = $("#common-settings-form");
  if (!form) return;
  const sameAsFreeTime = form.elements.namedItem("common_incomplete_timeout_same_as_free_time").checked;
  form.elements.namedItem("common_incomplete_timeout_hours").disabled = sameAsFreeTime;
  form.elements.namedItem("common_incomplete_timeout_hours").required = !sameAsFreeTime;
}

export function updateBrushSpaceLimitHint() {
  const globalLimit = Number($("#common-settings-form").elements.namedItem("common_brush_max_space_gb").value);
  const siteLimit = Number($("#brush-settings-form").elements.namedItem("brush_max_space_gb").value);
  const hint = $("#brush-space-limit-hint");
  if (!hint) return;
  const globalValid = Number.isFinite(globalLimit) && globalLimit > 0;
  const siteValid = Number.isFinite(siteLimit) && siteLimit > 0;
  if (globalValid && siteValid && globalLimit < siteLimit) {
    hint.textContent = `M-Team 上限 ${siteLimit} GB 高于总刷流上限 ${globalLimit} GB；实际以总刷流上限为准。`;
  } else if (globalValid && siteValid && globalLimit > siteLimit) {
    hint.textContent = `总刷流上限 ${globalLimit} GB 高于 M-Team 上限 ${siteLimit} GB；实际以本站上限为准。`;
  } else if (globalValid && siteValid) {
    hint.textContent = `总刷流上限与 M-Team 上限均为 ${siteLimit} GB。`;
  } else if (globalValid) {
    hint.textContent = `M-Team 未设独立上限；实际以总刷流上限 ${globalLimit} GB 为准。`;
  } else if (siteValid) {
    hint.textContent = `总刷流空间未设上限；实际以 M-Team 上限 ${siteLimit} GB 为准。`;
  } else {
    hint.textContent = "总刷流空间和 M-Team 空间均未设上限；磁盘剩余空间下限仍生效。";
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
        const result = await requestJson(`/api/settings/secrets?${query}`);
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
  for (const id of SETTINGS_FORMS) {
    const form = $(`#${id}`);
    bindAutoSave(form, {
      ready: appAccessGranted,
      load: loadSettings,
      blurFields: ["web_host", "web_allowed_subnets"],
      read: () => readSettingsForm(id),
      validate: validateSettings,
      save: (payload) => requestJson("/api/settings", {
        method: "POST", body: JSON.stringify(payload), notifyErrors: false,
      }),
      onSaved(data, { submitted, isCurrent }) {
        state.settings = data;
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
        $("#bark-api-key-status").textContent = data.secret_status?.bark_api_key ? "API Key 已设置" : "API Key 尚未设置";
        syncIncompleteTimeoutField();
      },
    });
  }
}

export function validateSettings(values) {
  for (const [low, high, label] of [
    ["common_api_delay_min_seconds", "common_api_delay_max_seconds", "API 请求间隔"],
    ["common_auto_reannounce_interval_min_seconds", "common_auto_reannounce_interval_max_seconds", "reannounce 间隔"],
    ["brush_min_torrent_size_gb", "brush_max_torrent_size_gb", "刷流种子大小"],
    ["magic_min_torrent_size_gb", "magic_max_torrent_size_gb", "刷魔种子大小"],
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
    const formId = service === "bark" || service.startsWith("bark-")
      ? "common-settings-form"
      : "connection-settings-form";
    const data = await requestJson(`/api/test/${service}`, {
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
  } catch (error) {
    setTestResult(resultId, errorText(error), false);
  }
}
