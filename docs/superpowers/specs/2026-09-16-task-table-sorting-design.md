# 任务表格排序功能设计

日期：2026-09-16
范围：`webapp/` 的「任务管理」页两张任务表

## 1. 背景与目标

「任务管理」页的两张任务表（「刷流任务」和「其他 qBittorrent 任务」）目前只能按后端返回的固定顺序（`added_on` 倒序）浏览。本次为它们增加点击表头排序的能力：点击列标题按该列升序或降序排列。

排序行为定义为三态循环：**降序 → 升序 → 取消排序**，即第一次点击把最大值排在最上面，第二次把最小值排在最上面。取消后回到后端给出的默认顺序。

同时为排序做两项配套调整：

1. 把原来单列显示的「速度」拆成四列（上传速度 / 下载速度 / 累积上传 / 累积下载），后端改为返回原始字节数，前端负责格式化显示。
2. 「状态」列改为显示中文，排序按中文名进行。

## 2. 范围

**包含**

- 「刷流任务」表与「其他 qBittorrent 任务」表的列排序。
- `_task_view` 返回字段调整（补充 raw 数值、移除格式化字符串）。
- 状态码到中文的映射与显示。
- 前端排序逻辑抽成可测试的模块，并引入 node 内置测试运行器。

**不包含**

- 「刷流日志」表和「qBittorrent 分类」表。日志表是服务端分页（每页 20 条），前端排序只能排当前页，要正确实现必须改成服务端排序，属于独立的改动。
- 排序状态的持久化（不使用 `localStorage`）。刷新页面后排序重置为默认顺序。
- M-Team 搜索结果区（是卡片列表，不是表格）。
- 除单位格式化函数新增之外的任何既有重构。

## 3. 列结构

表格从 7 列变成 10 列，顺序如下：

| # | 列标题 | 可排序 | 排序键 | 取值 | 比较方式 |
| --- | --- | --- | --- | --- | --- |
| 1 | 任务 | 是 | `name` | `name` | 字符串，`localeCompare` 带 `zh` |
| 2 | 状态 | 是 | `state` | `state` 的中文名 | 字符串，`localeCompare` 带 `zh` |
| 3 | 进度 | 是 | `progress` | `progress` | 数值 |
| 4 | 大小 | 是 | `size` | `size` | 数值 |
| 5 | 上传速度 | 是 | `upspeed` | `upspeed` | 数值 |
| 6 | 下载速度 | 是 | `dlspeed` | `dlspeed` | 数值 |
| 7 | 累积上传 | 是 | `uploaded` | `uploaded` | 数值 |
| 8 | 累积下载 | 是 | `downloaded` | `downloaded` | 数值 |
| 9 | 分类 | 是 | `category` | `category` | 字符串，`localeCompare` 带 `zh` |
| 10 | 操作 | 否 | — | — | — |

列顺序按「上传在前、下载在后」排列，与用户描述四列时的顺序一致。注意这与改动前速度单元格里的 `↓`（下载）/ `↑`（上传）上下顺序相反，属于有意调整。

「操作」列不参与排序，表头不响应点击、不显示指示器。

## 4. 后端改动

只改 `webapp/backend.py` 的 `_task_view`（约 913 行）。

移除两个格式化字符串字段：

- `download_speed`
- `upload_speed`

新增四个原始数值字段：

```python
"dlspeed": int(task.get("dlspeed", 0) or 0),
"upspeed": int(task.get("upspeed", 0) or 0),
"uploaded": int(task.get("uploaded", 0) or 0),
"downloaded": int(task.get("downloaded", 0) or 0),
```

这四个字段的来源是 qBittorrent Web API `/api/v2/torrents/info` 的 `dlspeed`、`upspeed`、`uploaded`、`downloaded`。其中 `uploaded` / `downloaded` 是累积字节数，`webapp/brush.py:660` 已经在以同样方式读取这两个字段。

保持不变：

- `size`（本来就是原始字节数，可直接用于排序）
- `size_display`（`brush_logs` 和 `search` 两条代码路径复用同一字段名，不动以控制改动范围）

`download_speed` / `upload_speed` 的唯一消费者是 `app.js` 的任务行渲染，删除后需同步改造该处。

`list_tasks` 与 `_task_view` 当前没有被任何测试覆盖（`grep list_tasks tests/` 无结果），改动不会破坏既有测试。

## 5. 排序机制

### 5.1 关键约束

`renderTasks` 每 3 秒被定时器调用一次，每次都重写 `tbody.innerHTML`。这带来两个约束：

1. 排序状态**不能存在 DOM 里**，必须放模块级变量，并在每次渲染时重新应用，否则 3 秒后排序结果被冲掉。
2. `thead` 是静态的，`renderTasks` 只改 `tbody`。因此表头的箭头指示器不会被自动刷新清除，无需在每次渲染后重建表头，只在排序状态变化时更新即可。

### 5.2 状态存放

在 `state` 中新增：

```js
taskSort: {
  brush: { key: null, order: null },
  other: { key: null, order: null },
}
```

**两张表各自独立维护排序状态**。刷流表可以按大小排、其他表同时按名称排，互不影响。

### 5.3 状态机

点击某个表头时，针对该表调用 `nextSortState(current, key)`：

| 当前状态 | 点击的列 | 新状态 |
| --- | --- | --- |
| 无排序 | 列 A | 列 A 升序 |
| 列 A 升序 | 列 A | 列 A 降序 |
| 列 A 降序 | 列 A | 无排序（回到后端默认顺序） |
| 列 A 任意 | 列 B | 列 B 升序 |

即：点击同一列三态循环，点击不同列直接以升序开始。

### 5.4 应用排序

`renderTaskGroup(selector, items, sortState)` 在渲染前决定数据顺序：

- `sortState.key` 为 `null` 时，按 `items` 原序输出（后端已按 `added_on` 倒序）。
- 否则 `[...items].sort(...)`，先用副本排序，不修改原数组。

数值列直接相减比较；字符串列调用 `a.localeCompare(b, "zh", { numeric: true, sensitivity: "base" })`，以正确处理中文与名称中的数字。

### 5.5 表头交互与指示

表头在 `index.html` 中静态声明，每个可排序列的 `<th>` 带 `data-sort-key` 属性（值为上表的排序键）。

- 事件委托绑在两个 `thead` 上，通过 `event.target.closest("[data-sort-key]")` 找到被点的列。
- 排序状态变化后：更新该表所有 `<th>` 的指示器与 `aria-sort`，然后重新渲染该表的 `tbody`。
- 指示器：升序显示 `▲`，降序显示 `▼`，无排序不显示。
- `aria-sort` 取值 `ascending` / `descending`，无排序时移除该属性。

## 6. 状态中文映射

映射表放前端（`task-sort.js` 的 `TASK_STATE_LABELS`），后端继续返回 qBittorrent 原始状态码，保持接口语义干净。

覆盖 qBittorrent WebUI API 全部 19 个状态码：

| 状态码 | 中文 |
| --- | --- |
| `error` | 错误 |
| `missingFiles` | 文件丢失 |
| `uploading` | 上传中 |
| `pausedUP` | 已暂停（做种） |
| `queuedUP` | 排队做种 |
| `stalledUP` | 做种中（无连接） |
| `checkingUP` | 校验中（做种） |
| `forcedUP` | 强制做种 |
| `allocating` | 分配空间 |
| `downloading` | 下载中 |
| `metaDL` | 获取元数据 |
| `pausedDL` | 已暂停（下载） |
| `queuedDL` | 排队下载 |
| `stalledDL` | 下载中（无连接） |
| `checkingDL` | 校验中（下载） |
| `forcedDL` | 强制下载 |
| `checkingResumeData` | 校验恢复数据 |
| `moving` | 移动中 |
| `unknown` | 未知 |

`stateLabel(code)` 对未映射的码**回退返回原始字符串**，避免 qBittorrent 将来新增状态时页面上出现空白。

排序按映射后的中文名进行，因此状态列的排序结果对用户可读。

## 7. 单位格式化

在 `app.js` 新增 `formatBytes(bytes)`，使用 1024 进制与单位标签 `B / KB / MB / GB / TB / PB`，与后端 `format_bytes`（`backend.py:706`）的标签完全一致。

这里的标签必须与后端一致：同一行里「大小」列的值来自后端的 `size_display`，新列的值来自前端 `formatBytes`，若两边标签不同，同一行就会同时出现 `1.00 MB` 和 `1.00 MiB`。

四个新列使用它：

- 上传速度：`formatBytes(upspeed) + "/s"`
- 下载速度：`formatBytes(dlspeed) + "/s"`
- 累积上传：`formatBytes(uploaded)`
- 累积下载：`formatBytes(downloaded)`

`0` 显示为 `0 B`。非有限值显示 `—`。

`app.js` 中已有的 `formatAccountBytes`（账号信息）与 `formatExaminationBytes`（新手考核）保持不动，不收敛到新函数。

**已接受的副作用**：账号信息与新手考核面板显示 `GB / MB` 标签，任务表显示 `GiB / MiB`，页面中两种写法并存。这是为了把改动限制在本次功能范围内而有意接受的结果。

## 8. 前端模块拆分

新增 `webapp/static/task-sort.js`，承载全部纯逻辑，用 UMD-lite 包装以同时支持浏览器与 node：

```js
(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.TaskSort = api;
})(globalThis, function () {
  // ...
  return { TASK_STATE_LABELS, stateLabel, nextSortState, sortTasks, sortColumnValue };
});
```

导出：

| 名称 | 说明 |
| --- | --- |
| `TASK_STATE_LABELS` | 状态码到中文名的映射表 |
| `stateLabel(code)` | 取中文名，未映射时回退原始码 |
| `nextSortState(current, key)` | 三态循环，返回新的 `{ key, order }` |
| `sortTasks(items, sortState)` | 返回排好序的新数组；`sortState.key` 为 `null` 时返回原序副本 |

`index.html` 在 `app.js` 之前引入 `<script src="/static/task-sort.js"></script>`，`app.js` 通过全局 `TaskSort` 使用。不引入打包工具，不把 `app.js` 改成 ES module。

## 9. 测试

### 9.1 前端（新增）

`tests/frontend/task-sort.test.cjs`，使用 node 内置的 `node:test` 与 `node:assert/strict`，通过 `require` 加载 `task-sort.js`。选用 `.cjs` 后缀以锁定 CommonJS，不依赖 `package.json` 的 `type` 字段，避免模块解析歧义。

运行方式：

```bash
node --test tests/frontend/
```

覆盖点：

- 三态循环的每一步，以及切换到其他列时重置为升序。
- 每一列升序与降序的结果正确。
- 数值列按数值比较（覆盖 `"9"` 与 `"10"` 这类字符串比较会出错的输入）。
- 中文名称与分类按 `zh` 规则排序。
- `sortState.key` 为 `null` 时保持输入原序。
- 未知状态码回退为原始字符串。
- `sortTasks` 不修改传入的数组。

### 9.2 后端（新增）

在 `tests/test_web_backend.py` 增加用例，断言 `_task_view` 的返回：

- 包含 `dlspeed`、`upspeed`、`uploaded`、`downloaded` 四个字段，且为整数。
- 不再包含 `download_speed`、`upload_speed`。

### 9.3 环境与运行

`node --test` 在 node 26.8.1 上已验证可用，测试不需要任何第三方依赖，无需 `npm install`。

新增极简 `package.json`，仅提供测试入口：

```json
{
  "name": "mt-helper-webapp",
  "private": true,
  "scripts": {
    "test": "node --test tests/frontend/"
  }
}
```

不声明 `dependencies`。

Python 测试不受影响：`tests/` 目录没有 `__init__.py`，`unittest discover -s tests` 不会递归进入 `tests/frontend/`，也不会匹配 `.cjs` 文件。

### 9.4 未覆盖部分

表头点击交互、指示器渲染、以及排序在 3 秒自动刷新后是否保持，依赖 DOM 与浏览器行为，只能通过手动在浏览器中验证，不由自动化测试覆盖。

## 10. 其他改动

### 10.1 列数同步

`colspan` 从 7 改为 10，位置：

- `webapp/templates/index.html` 的两个空态行。
- `webapp/static/app.js` 中 `renderTaskGroup` 的空态行与 `loadTasks` 失败分支的两处空态行。

### 10.2 表格宽度

10 列会明显变宽。`.table-wrap` 已有 `overflow-x: auto`，不会撑破布局，但需要调整：

- `table` 的 `min-width` 从 `980px` 提高到约 `1180px`。
- `.task-name` 的 `max-width` 从 `340px` 收到约 `260px`。

### 10.3 忽略规则

`.gitignore` 现有的 `*.json` 规则会误伤新增的 `package.json`，需要增加例外：

```
!package.json
```

同时补充 `node_modules/`，避免将来意外提交。

### 10.4 文档同步

按项目约定，`README.md` 与 `PROJECT_COMPONENTS.md` 需要随 webapp 变更同步更新：

- `PROJECT_COMPONENTS.md` 的 `webapp/` 组件表增加 `static/task-sort.js`，`tests/` 章节增加前端测试说明。
- `README.md` 的网页服务章节补充任务表排序能力。

## 11. 验收条件

1. 开启网页服务后，任务管理页两张任务表的表头均可点击，点击三态循环为「降序 → 升序 → 取消」。
2. 排序结果在 3 秒自动刷新后保持不丢失。
3. 两张表的排序状态互不影响。
4. 数值列（进度、大小、四个速度/累积列）按数值大小排序，不受显示格式影响。
5. 状态列显示中文，按中文名排序。
6. 「操作」列表头不可点击、无指示器。
7. 状态码未在映射表中时显示原始字符串而非空白。
8. `node --test tests/frontend/` 与 `python -m unittest discover -s tests` 均通过。
