(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.TaskSort = api;
})(globalThis, function () {
  "use strict";

  const TASK_STATE_LABELS = {
    error: "错误",
    missingFiles: "文件丢失",
    uploading: "上传中",
    pausedUP: "已暂停（做种）",
    queuedUP: "排队做种",
    stalledUP: "做种中（无连接）",
    checkingUP: "校验中（做种）",
    forcedUP: "强制做种",
    allocating: "分配空间",
    downloading: "下载中",
    metaDL: "获取元数据",
    pausedDL: "已暂停（下载）",
    queuedDL: "排队下载",
    stalledDL: "下载中（无连接）",
    checkingDL: "校验中（下载）",
    forcedDL: "强制下载",
    checkingResumeData: "校验恢复数据",
    moving: "移动中",
    unknown: "未知",
  };

  const EMPTY_SORT = { key: null, order: null };

  const SORT_COLUMNS = {
    name: { numeric: false, value: (item) => text(item.name) },
    // 没有分数的任务（swarm 数据缺失）按 0 参与排序
    score: { numeric: true, value: (item) => amount(item.score) },
    state: { numeric: false, value: (item) => stateLabel(item.state) },
    progress: { numeric: true, value: (item) => amount(item.progress) },
    size: { numeric: true, value: (item) => amount(item.size) },
    upspeed: { numeric: true, value: (item) => amount(item.upspeed) },
    dlspeed: { numeric: true, value: (item) => amount(item.dlspeed) },
    uploaded: { numeric: true, value: (item) => amount(item.uploaded) },
    downloaded: { numeric: true, value: (item) => amount(item.downloaded) },
    category: { numeric: false, value: (item) => text(item.category) },
  };

  const CANDIDATE_SORT_COLUMNS = {
    name: { numeric: false, value: (item) => text(item.name) },
    age_weeks: { numeric: true, value: (item) => amount(item.age_weeks) },
    seeders: { numeric: true, value: (item) => amount(item.seeders) },
    leechers: { numeric: true, value: (item) => amount(item.leechers) },
    candidate_a_estimate: { numeric: true, value: (item) => amount(item.candidate_a_estimate) },
    density: { numeric: true, value: (item) => amount(item.density) },
    size_bytes: { numeric: true, value: (item) => amount(item.size_bytes) },
    discount_end_at: { numeric: false, value: (item) => text(item.discount_end_at) },
    status: { numeric: false, value: (item) => candidateStatus(item) },
  };

  function text(value) {
    return value === null || value === undefined ? "" : String(value);
  }

  function amount(value) {
    const parsed = Number(value);
    return Number.isFinite(parsed) ? parsed : 0;
  }

  function stateLabel(code) {
    const key = text(code);
    return Object.prototype.hasOwnProperty.call(TASK_STATE_LABELS, key) ? TASK_STATE_LABELS[key] : key;
  }

  function sortColumnValue(item, key) {
    return SORT_COLUMNS[key].value(item);
  }

  // 第一次点击先给降序（最大值排在最上面），第二次升序，第三次取消回到默认顺序。
  function nextSortState(current, key) {
    const state = current || EMPTY_SORT;
    if (state.key !== key) return { key, order: "desc" };
    if (state.order === "desc") return { key, order: "asc" };
    return { key: null, order: null };
  }

  function compare(left, right, numeric) {
    if (numeric) {
      if (left === right) return 0;
      return left < right ? -1 : 1;
    }
    return left.localeCompare(right, "zh", { numeric: true, sensitivity: "base" });
  }

  function sortTasks(items, sortState) {
    const list = Array.isArray(items) ? items.slice() : [];
    const state = sortState || EMPTY_SORT;
    const column = Object.prototype.hasOwnProperty.call(SORT_COLUMNS, state.key) ? SORT_COLUMNS[state.key] : null;
    if (!column || !state.order) return list;
    const direction = state.order === "desc" ? -1 : 1;
    return list.sort((left, right) => direction * compare(column.value(left), column.value(right), column.numeric));
  }

  function candidateStatus(item) {
    if (item.failure_reason) return `失败：${text(item.failure_reason)}`;
    if (item.cooldown_active) return `冷却至 ${text(item.cooldown_until)}`;
    return "已计算";
  }

  function sortCandidates(items, sortState) {
    const list = Array.isArray(items) ? items.slice() : [];
    const state = sortState || EMPTY_SORT;
    const column = Object.prototype.hasOwnProperty.call(CANDIDATE_SORT_COLUMNS, state.key)
      ? CANDIDATE_SORT_COLUMNS[state.key]
      : null;
    if (!column || !state.order) return list;
    const direction = state.order === "desc" ? -1 : 1;
    return list.sort((left, right) => direction * compare(
      column.value(left), column.value(right), column.numeric,
    ));
  }

  return {
    TASK_STATE_LABELS,
    stateLabel,
    sortColumnValue,
    nextSortState,
    sortTasks,
    sortCandidates,
  };
});
