import { requestJson } from "./api.js";
import { loadBrushStatus } from "./brush.js";
import { brushSites } from "./brush-sites.js";
import { openDialog } from "./dialogs.js";
import { $, showToast } from "./dom.js";
import { notifyErrorToast } from "./messages.js";
import { state } from "./state.js";
import { loadTasks } from "./tasks.js";

let busy = false;
function choice(dialog) {
  const result = new Promise(resolve => dialog.addEventListener("close", () => resolve(dialog.returnValue), { once: true }));
  openDialog(dialog);
  return result;
}
export async function deleteAllBrushTasks(siteId = state.brushTaskSiteId, button = null) {
  const dialog = $("#bulk-delete-brush-dialog");
  if (busy || dialog.open || dialog.hasAttribute("open")) return;
  const site = brushSites().find(item => item.site_id === siteId);
  if (!site) return;
  busy = true;
  if (button) button.disabled = true;
  const submit = $("#bulk-delete-brush-submit");
  const input = $("#bulk-delete-brush-confirmation");
  try {
    $("#bulk-delete-brush-title").textContent = `删除 ${site.site_name} 的全部刷流任务`;
    $("#bulk-delete-brush-options").hidden = false;
    $("#bulk-delete-brush-final").hidden = true;
    $("#bulk-delete-brush-keep").checked = true;
    $("#bulk-delete-brush-files").checked = true;
    submit.textContent = "下一步";
    submit.dataset.dialogClose = "next";
    submit.disabled = false;
    if (await choice(dialog) !== "next") return;
    const preview = await requestJson("/api/tasks/brush/delete/preview", {
      method: "POST", body: JSON.stringify({ site_id: siteId,
        keep_protected: $("#bulk-delete-brush-keep").checked,
        delete_files: $("#bulk-delete-brush-files").checked }),
    });
    if (!preview.count) {
      showToast(`本站没有符合删除选项的任务（跳过 ${preview.skipped_count} 个已保留任务）`);
      return;
    }
    $("#bulk-delete-brush-options").hidden = true;
    $("#bulk-delete-brush-final").hidden = false;
    $("#bulk-delete-brush-summary").textContent = `${preview.site_name}：将删除 ${preview.count} 个任务${preview.delete_files ? "及其下载文件，文件无法恢复" : "，保留下载文件"}。${preview.keep_protected ? `跳过 ${preview.skipped_count} 个已保留任务。` : `包含 ${preview.protected_count} 个已保留任务。`}执行前将停用本站刷流。`;
    input.value = "";
    submit.textContent = "确认删除全部";
    submit.dataset.dialogClose = "confirm";
    submit.disabled = true;
    input.oninput = () => { submit.disabled = input.value.trim() !== "删除"; };
    if (await choice(dialog) !== "confirm" || input.value.trim() !== "删除") return;
    const result = await requestJson("/api/tasks/brush/delete", {
      method: "POST", body: JSON.stringify({ confirmation_token: preview.confirmation_token, confirmation: input.value.trim() }),
    });
    state.selectedBrushHashes.clear();
    showToast(result.message);
    await Promise.all([loadTasks(), loadBrushStatus({ force: true })]);
  } catch (error) {
    notifyErrorToast(error);
  } finally {
    input.oninput = null;
    busy = false;
    if (button) button.disabled = false;
  }
}
