const test = require("node:test");
const assert = require("node:assert/strict");

const {
  TASK_STATE_LABELS,
  stateLabel,
  sortColumnValue,
  nextSortState,
  sortTasks,
  sortCandidates,
} = require("../../webapp/static/task-sort.js");

const SORTABLE_KEYS = [
  "name", "score", "state", "progress", "size",
  "upspeed", "dlspeed", "uploaded", "downloaded", "category",
];

function task(overrides) {
  return Object.assign({
    name: "",
    score: 0,
    state: "downloading",
    progress: 0,
    size: 0,
    upspeed: 0,
    dlspeed: 0,
    uploaded: 0,
    downloaded: 0,
    category: "",
  }, overrides);
}

const SAMPLE = [
  task({ name: "乙片", score: 300, state: "downloading", progress: 30, size: 300, upspeed: 3, dlspeed: 30, uploaded: 3000, downloaded: 30000, category: "电影" }),
  task({ name: "甲片", score: 100, state: "uploading", progress: 10, size: 100, upspeed: 1, dlspeed: 10, uploaded: 1000, downloaded: 10000, category: "剧集" }),
  task({ name: "丙片", score: 200, state: "error", progress: 20, size: 200, upspeed: 2, dlspeed: 20, uploaded: 2000, downloaded: 20000, category: "综艺" }),
];

test("nextSortState 依次经历降序、升序、取消", () => {
  const initial = { key: null, order: null };
  const descending = nextSortState(initial, "size");
  assert.deepEqual(descending, { key: "size", order: "desc" });

  const ascending = nextSortState(descending, "size");
  assert.deepEqual(ascending, { key: "size", order: "asc" });

  assert.deepEqual(nextSortState(ascending, "size"), { key: null, order: null });
});

test("nextSortState 切换到其他列时重新从降序开始", () => {
  assert.deepEqual(nextSortState({ key: "size", order: "asc" }, "name"), { key: "name", order: "desc" });
  assert.deepEqual(nextSortState({ key: "size", order: "desc" }, "name"), { key: "name", order: "desc" });
});

test("nextSortState 缺省状态下按降序开始", () => {
  assert.deepEqual(nextSortState(null, "progress"), { key: "progress", order: "desc" });
  assert.deepEqual(nextSortState(undefined, "progress"), { key: "progress", order: "desc" });
});

test("数值列按数值升序与降序排列", () => {
  assert.deepEqual(
    sortTasks(SAMPLE, { key: "size", order: "asc" }).map((item) => item.size),
    [100, 200, 300],
  );
  assert.deepEqual(
    sortTasks(SAMPLE, { key: "size", order: "desc" }).map((item) => item.size),
    [300, 200, 100],
  );
});

test("数值列不会被当作字符串比较", () => {
  const items = [task({ size: 10 }), task({ size: 9 }), task({ size: 100 })];
  assert.deepEqual(
    sortTasks(items, { key: "size", order: "asc" }).map((item) => item.size),
    [9, 10, 100],
  );
});

test("数值字段是字符串时仍按数值比较", () => {
  const items = [task({ downloaded: "10" }), task({ downloaded: "9" })];
  assert.deepEqual(
    sortTasks(items, { key: "downloaded", order: "asc" }).map((item) => item.downloaded),
    ["9", "10"],
  );
});

test("缺少字段或非法数值按 0 处理", () => {
  const items = [task({ upspeed: undefined }), task({ upspeed: 5 }), task({ upspeed: "abc" })];
  assert.deepEqual(
    sortTasks(items, { key: "upspeed", order: "asc" }).map((item) => item.upspeed),
    [undefined, "abc", 5],
  );
});

test("中文按拼音排序而不是按码点排序", () => {
  const items = [task({ name: "北片" }), task({ name: "安片" })];
  // 码点是 北(U+5317) < 安(U+5B89)，拼音是 an < bei，此处必须走拼音序。
  assert.deepEqual(
    sortTasks(items, { key: "name", order: "asc" }).map((item) => item.name),
    ["安片", "北片"],
  );
});

test("名称中的数字按数值大小排序", () => {
  const items = [task({ name: "任务10" }), task({ name: "任务2" })];
  assert.deepEqual(
    sortTasks(items, { key: "name", order: "asc" }).map((item) => item.name),
    ["任务2", "任务10"],
  );
});

test("状态列按中文名排序", () => {
  const items = [task({ state: "downloading" }), task({ state: "error" })];
  assert.deepEqual(
    sortTasks(items, { key: "state", order: "asc" }).map((item) => item.state),
    ["error", "downloading"],
  );
});

test("每一列在升序和降序下都保持单调", () => {
  for (const key of SORTABLE_KEYS) {
    for (const order of ["asc", "desc"]) {
      const values = sortTasks(SAMPLE, { key, order }).map((item) => sortColumnValue(item, key));
      for (let index = 1; index < values.length; index += 1) {
        const previous = values[index - 1];
        const current = values[index];
        if (typeof previous === "number") {
          const monotonic = order === "asc" ? previous <= current : previous >= current;
          assert.ok(monotonic, `${key} ${order} 的第 ${index} 项不单调：${previous} -> ${current}`);
        } else {
          const monotonic = order === "asc" ? previous.localeCompare(current, "zh") <= 0 : previous.localeCompare(current, "zh") >= 0;
          assert.ok(monotonic, `${key} ${order} 的第 ${index} 项不单调：${previous} -> ${current}`);
        }
      }
    }
  }
});

test("没有排序时保持传入顺序", () => {
  assert.deepEqual(
    sortTasks(SAMPLE, { key: null, order: null }).map((item) => item.name),
    ["乙片", "甲片", "丙片"],
  );
  assert.deepEqual(
    sortTasks(SAMPLE, null).map((item) => item.name),
    ["乙片", "甲片", "丙片"],
  );
});

test("排序不修改传入的数组", () => {
  const items = [task({ size: 3 }), task({ size: 1 }), task({ size: 2 })];
  const snapshot = items.slice();
  sortTasks(items, { key: "size", order: "asc" });
  assert.deepEqual(items, snapshot);
});

test("未知列名不排序且不报错", () => {
  assert.deepEqual(
    sortTasks(SAMPLE, { key: "nope", order: "asc" }).map((item) => item.name),
    ["乙片", "甲片", "丙片"],
  );
});

test("非数组输入返回空数组", () => {
  assert.deepEqual(sortTasks(null, { key: "size", order: "asc" }), []);
  assert.deepEqual(sortTasks(undefined, null), []);
});

test("候选按数值列排序且不修改传入数组", () => {
  const items = [
    { name: "甲", candidate_a_estimate: 10, size_bytes: 300 },
    { name: "乙", candidate_a_estimate: 30, size_bytes: 100 },
    { name: "丙", candidate_a_estimate: 20, size_bytes: 200 },
  ];
  assert.deepEqual(
    sortCandidates(items, { key: "candidate_a_estimate", order: "desc" }).map((item) => item.name),
    ["乙", "丙", "甲"],
  );
  assert.deepEqual(items.map((item) => item.name), ["甲", "乙", "丙"]);
});

test("状态码映射覆盖 qBittorrent 全部状态", () => {
  const codes = [
    "error", "missingFiles", "uploading", "pausedUP", "queuedUP", "stalledUP",
    "checkingUP", "forcedUP", "allocating", "downloading", "metaDL", "pausedDL",
    "queuedDL", "stalledDL", "checkingDL", "forcedDL", "checkingResumeData",
    "moving", "unknown",
  ];
  assert.equal(codes.length, Object.keys(TASK_STATE_LABELS).length);
  for (const code of codes) {
    assert.equal(typeof TASK_STATE_LABELS[code], "string");
    assert.notEqual(TASK_STATE_LABELS[code], "");
    assert.equal(stateLabel(code), TASK_STATE_LABELS[code]);
  }
});

test("未知状态码回退为原始字符串", () => {
  assert.equal(stateLabel("someNewState"), "someNewState");
  assert.equal(stateLabel(""), "");
  assert.equal(stateLabel(null), "");
  assert.equal(stateLabel(undefined), "");
});

test("状态映射不会命中原型上的属性", () => {
  assert.equal(stateLabel("constructor"), "constructor");
  assert.equal(stateLabel("toString"), "toString");
});
