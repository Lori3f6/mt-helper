import { requestJson } from "./api.js";
import { $, showToast } from "./dom.js";
import { magicNumber } from "./format.js";
import { loadMagicStatus } from "./magic.js";
import { notifyErrorToast } from "./messages.js";
import { state } from "./state.js";
import { loadTasks } from "./tasks.js";

export function manualPreviewText(preview) {
  const current = preview.current || {};
  const after = preview.after || {};
  const lines = [
    "任务：" + (preview.name || preview.id || "—"),
    "大小：" + (preview.size_display || "—"),
    "预计 A：" + magicNumber(preview.candidate_a_estimate),
    "当前刷魔占用：" + (current.magic_used_display || "—"),
    "添加后刷魔占用：" + (after.magic_used_display || "—"),
    "当前刷魔空间上限：" + (current.magic_max_space_display || "—"),
    "当前 qBittorrent 剩余空间：" + (current.qbit_free_space_display || "—"),
    "添加后 qBittorrent 剩余空间：" + (after.qbit_free_space_display || "—"),
  ];
  if (preview.conflicts?.length) {
    lines.push("", "需要处理的限制：");
    for (const conflict of preview.conflicts) lines.push("· " + conflict.message);
  }
  const cleanup = preview.cleanup || {};
  if (cleanup.items?.length) {
    lines.push("", "删除预计任务并添加将删除：");
    for (const item of cleanup.items) {
      lines.push("· " + (item.name || item.mteam_id || item.hash) + "，" + (item.size_display || "—"));
    }
  }
  if (preview.new_max_space_gb !== null && preview.new_max_space_gb !== undefined) {
    lines.push("", "提高上限并添加后，刷魔空间上限为 " + preview.new_max_space_gb + " GiB。");
  }
  if (preview.status === "blocked") lines.push("", "当前设置下没有可执行的添加方案。");
  return lines.join("\n");
}

export function openManualPreview(preview) {
  state.magicManualPreview = preview;
  const dialog = $("#magic-manual-dialog");
  $("#magic-manual-preview").textContent = manualPreviewText(preview);
  const options = preview.options || [];
  $("#magic-manual-confirm").hidden = preview.status !== "ready";
  $("#magic-manual-cleanup").hidden = !options.includes("cleanup");
  $("#magic-manual-expand").hidden = !options.includes("expand");
  if (preview.status === "ready") $("#magic-manual-cleanup").hidden = true;
  if (typeof dialog.showModal === "function") dialog.showModal();
  else dialog.hidden = false;
}

export function closeManualPreview() {
  const dialog = $("#magic-manual-dialog");
  state.magicManualPreview = null;
  if (dialog.open && typeof dialog.close === "function") dialog.close();
  else dialog.hidden = true;
}

export async function submitManualMagic(preview, mode) {
  const button = $("#add-manual-magic");
  const dialogButtons = [$("#magic-manual-cancel"), $("#magic-manual-confirm"), $("#magic-manual-cleanup"), $("#magic-manual-expand")];
  button.disabled = true;
  dialogButtons.forEach((item) => { if (item) item.disabled = true; });
  try {
    const data = await requestJson("/api/magic/add", {
      method: "POST",
      body: JSON.stringify({
        id: preview.id,
        confirmation_token: preview.preview_token || "",
        mode,
      }),
    });
    $("#magic-manual-id").value = "";
    closeManualPreview();
    showToast(data.message || "刷魔任务已添加");
    await loadTasks();
    await loadMagicStatus();
  } catch (error) {
    notifyErrorToast(error);
  } finally {
    button.disabled = false;
    dialogButtons.forEach((item) => { if (item) item.disabled = false; });
  }
}

export async function addManualMagic() {
  const input = $("#magic-manual-id");
  const button = $("#add-manual-magic");
  const torrentId = input.value.trim();
  if (!/^\d+$/.test(torrentId)) {
    showToast("M-Team 种子 ID 必须是数字");
    input.focus();
    return;
  }
  button.disabled = true;
  try {
    const preview = await requestJson("/api/magic/add/preview", {
      method: "POST",
      body: JSON.stringify({ id: torrentId }),
    });
    openManualPreview(preview);
  } catch (error) {
    notifyErrorToast(error);
  } finally {
    button.disabled = false;
  }
}
