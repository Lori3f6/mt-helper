import { requestJson } from "./api.js";
import { loadBrushStatus } from "./brush.js";
import { loadCategories } from "./catalog.js";
import { $, setTestResult, showToast } from "./dom.js";
import { loadMagicStatus } from "./magic.js";
import { errorText, notifyErrorToast } from "./messages.js";
import { state } from "./state.js";

export const CONNECTION_SETTING_FIELDS = [
  "web_host", "web_allowed_subnets", "qbit_url", "qbit_username", "qbit_password", "qbit_api_key",
  "qbit_default_category", "qbit_default_tags", "qbit_verify_cert",
  "mt_host", "mt_api_key", "mt_rss_url_brush", "mt_rss_url_movie",
  "use_ipv6_download",
];

export const BRUSH_SETTING_FIELDS = [
  "brush_enabled", "brush_interval_seconds", "brush_category", "brush_tags",
  "brush_candidate_reject_cache_minutes", "brush_check_tracker_status",
  "brush_min_torrent_size_gb", "brush_max_torrent_size_gb",
  "brush_seed_publish_before_hours",
  "brush_downloaders_to_seeders_ratio",
  "brush_max_space_gb", "brush_max_unfinished_downloads",
  "brush_retention_downloaders_to_seeders_ratio", "brush_retention_upload_mb_per_hour",
  "brush_retention_min_seeding_hours", "brush_score_min", "brush_score_min_minutes",
  "brush_max_score_deletes_per_cycle",
];

export const COMMON_SETTING_FIELDS = [
  "common_user_agent", "common_max_total_tasks", "common_min_free_space_gb", "common_save_path", "common_torrent_dir",
  "common_auto_reannounce_enabled", "common_auto_reannounce_age_minutes",
  "common_auto_reannounce_interval_min_seconds", "common_auto_reannounce_interval_max_seconds",
  "common_auto_reannounce_peer_growth_percent", "common_auto_reannounce_max_attempts",
  "seedbox_auto_pause_tasks",
  "bark_enabled", "bark_api_key", "bark_seedbox_enabled", "bark_account_info_failure_enabled",
  "bark_brush_failure_enabled", "bark_download_complete_enabled",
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
    if (field.dataset.secretName && field.dataset.secretTouched !== "true") continue;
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
      if (!field) continue;
      if (data[name] === undefined) continue;
      if (field.type === "checkbox") field.checked = data[name] === true;
      else if (PERCENT_SETTING_FIELDS.has(name)) field.value = Number(data[name] ?? 0) * 100;
      else field.value = data[name] ?? "";
    }
  }
  connectionForm.elements.namedItem("qbit_verify_cert").checked = data.qbit_verify_cert !== false;
  connectionForm.elements.namedItem("use_ipv6_download").checked = data.use_ipv6_download === true;
  brushForm.elements.namedItem("brush_enabled").checked = data.brush_enabled === true;
  if (commonForm) {
    commonForm.elements.namedItem("common_incomplete_timeout_same_as_free_time").checked = data.common_incomplete_timeout_same_as_free_time !== false;
    commonForm.elements.namedItem("common_delete_unfinished_not_free").checked = data.common_delete_unfinished_not_free !== false;
  }
  if (magicForm) {
    magicForm.elements.namedItem("magic_enabled").checked = data.magic_enabled === true;
    const target = magicForm.elements.namedItem("magic_target_bonus");
    const output = $("#magic-target-output");
    if (target && output) output.textContent = target.value;
  }
  syncIncompleteTimeoutField();
  const status = data.secret_status || {};
  for (const form of [connectionForm, commonForm]) {
    form.querySelectorAll("[data-secret-name]").forEach((field) => {
      const configured = status[field.dataset.secretName] === true;
      field.dataset.hasSavedSecret = String(configured);
      field.placeholder = configured ? "********" : "未设置";
      field.dataset.secretTouched = "false";
    });
  }
  $("#bark-api-key-status").textContent = status.bark_api_key ? "API Key 已设置" : "API Key 尚未设置";
}

export function syncIncompleteTimeoutField() {
  const form = $("#common-settings-form");
  if (!form) return;
  const sameAsFreeTime = form.elements.namedItem("common_incomplete_timeout_same_as_free_time").checked;
  form.elements.namedItem("common_incomplete_timeout_hours").disabled = sameAsFreeTime;
  form.elements.namedItem("common_incomplete_timeout_hours").required = !sameAsFreeTime;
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
        input.value = result.value || "";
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

export async function saveSettings(event) {
  event.preventDefault();
  const form = event.currentTarget;
  const status = form.querySelector(".settings-status");
  status.textContent = "正在保存…";
  status.className = "settings-status test-result";
  try {
    state.settings = await requestJson("/api/settings", {
      method: "POST",
      body: JSON.stringify(readSettingsForm(form.id)),
    });
    fillSettings(state.settings);
    status.textContent = "设置已保存";
    status.className = "settings-status test-result success";
    const toastMessage = {
      "connection-settings-form": "连接设置已保存",
      "common-settings-form": "通用设置已保存",
      "brush-settings-form": "刷流设置已保存",
      "magic-settings-form": "刷魔设置已保存",
    }[form.id] || "设置已保存";
    showToast(toastMessage);
    await loadCategories();
    await loadBrushStatus();
    await loadMagicStatus();
  } catch (error) {
    status.textContent = errorText(error);
    status.className = "settings-status test-result error";
  }
}

export async function testService(service) {
  const resultId = service === "rss" ? "test-rss" : `test-${service}`;
  setTestResult(resultId, "测试中…");
  try {
    const formId = service === "bark" ? "common-settings-form" : "connection-settings-form";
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
