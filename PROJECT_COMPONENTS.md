# M-Team 精灵组件说明

本文档基于当前工作区整理，说明项目的整体功能、目录结构、各文件职责、运行入口、配置项和注意事项。

## 1. 项目定位

这是一个围绕 M-Team、qBittorrent 和 Telegram 的 Python 自动化工具集，主要解决四类问题：

1. 从 M-Team RSS/API 发现免费或促销种子，并自动添加到 qBittorrent 刷流。
2. 通过 Telegram 机器人搜索、添加、查看、改分类和删除 qBittorrent 任务。
3. 自动清理长期停滞、低收益或错误的 qBittorrent 任务，回收磁盘空间。
4. 通过 Telegram 推送 M-Team 新种、清理结果和外部新闻图片。

主要数据流如下：

```text
M-Team RSS/API ──┬──> mteam/brush.py ───────────────> qBittorrent
                 └──> mteam/rss_monitor.py ─────────> Telegram

Telegram 用户 ───────> telegram/mt_helper.py ──┬──> M-Team API
                                               └──> qBittorrent

qBittorrent 运维脚本 ─────────────────────────────> 任务清理/调速/错误恢复/空间回收
```

所有登录密码、API key 和 Bot token 均不应写入代码或脚本，当前实现统一通过环境变量或命令行参数读取。

## 2. 目录结构

```text
.
├── README.md
├── PROJECT_COMPONENTS.md              # 本文档
├── requirements.txt                   # Python 第三方依赖
├── .gitignore                         # 日志、JSON 等运行时文件忽略规则
├── MTeam-Genie-main-local-vs-main.patch # 功能差异补丁归档，不是运行入口
├── loop_brush.sh                      # 综合调度：空间回收→错误恢复→刷流
├── start_brush.sh                     # 刷流启动包装脚本
├── reannounce.py                      # 对符合条件的任务执行 reannounce
├── start_web.sh                       # 本地网页服务启动脚本
├── mteam/                             # M-Team RSS/API 相关脚本
├── qbittorrent/                       # qBittorrent 管理、清理和调速脚本
├── telegram/                          # Telegram 机器人和新闻推送脚本
├── webapp/                             # 独立本地网页服务
├── tests/                             # 自动化测试
├── tmp/                               # 临时目录，目前仅保留 .gitkeep
└── .venv/                             # 本地 Python 虚拟环境，不属于业务源码
```

## 3. 根目录文件

| 文件 | 作用 |
| --- | --- |
| `README.md` | 项目介绍、安装方式、环境变量说明和基础使用指南。 |
| `PROJECT_COMPONENTS.md` | 当前项目的组件职责和运行说明。 |
| `requirements.txt` | Python 依赖清单，包含 `requests`、`pytz`、`qbittorrent-api`、`python-telegram-bot`、`Pillow` 等。 |
| `.gitignore` | 忽略日志、JSON 配置/状态文件及通知脚本样例等非源码文件；`package.json` 以 `!` 规则例外保留，并忽略 `node_modules/`。 |
| `MTeam-Genie-main-local-vs-main.patch` | 一份功能变更补丁归档，记录空间回收、错误恢复、调度和刷流增强等改动；不需要直接运行。 |
| `loop_brush.sh` | 将多个自动化步骤组合成一个可循环执行的任务。 |
| `start_brush.sh` | 初始化刷流运行环境、导出非敏感默认配置并启动 `mteam/brush.py`。 |
| `start_web.sh` | 使用项目虚拟环境启动独立本地网页服务。 |
| `reannounce.py` | 使用 qBittorrent API 对“下载者多于做种者且活跃时间不超过 6 小时”的任务调用 `reannounce()`。 |
| `package.json` | 只提供网页前端测试的 `npm test` 入口，不含任何依赖；前端测试使用 Node 内置的 `node:test`。 |

### 3.1 `loop_brush.sh`

综合调度脚本默认按以下顺序执行一轮：

1. `qbittorrent/qbittorrent_space_reclaimer.py --once`：空间不足时清理旧刷流任务。
2. `qbittorrent/qbit_error_autostart.py --once`：查找错误任务并强制启动。
3. `start_brush.sh`：执行 M-Team RSS 刷流。

支持的主要参数：

- `--interval SECONDS`：循环间隔，默认 120 秒。
- `--once`：只执行一轮。
- `--path`、`--min-free-percent`、`--inactive-hours`：空间回收参数。
- `--dry-run`：空间回收只显示候选任务，不真正删除。
- `--url`、`--username`、`--password`、`--api-key`：传递给两个 qBittorrent 辅助脚本的连接参数。

某个步骤失败时，脚本记录错误并继续执行本轮后续步骤。Python 解释器优先使用项目 `.venv/bin/python`，也可通过 `PYTHON_BIN` 指定。

### 3.2 `start_brush.sh`

这是刷流脚本的启动包装器，职责包括：

- 检查并激活项目 `.venv`；虚拟环境不存在时尝试使用系统 Python 创建。
- 设置 qBittorrent 保存路径、种子大小范围、最大未完成任务数、请求间隔等运行参数。
- 检查 `MT_APIKEY`、`MT_RSS_URL_BRUSH`、`QBIT_HOST`、`QBIT_USERNAME` 和 `QBIT_PASSWORD` 是否已由外部提供。
- 以 `--save_torrent_at` 模式启动 `mteam/brush.py`，将下载到的 `.torrent` 文件保存到 `$HOME/downloads/mteam-torrents` 后再导入 qBittorrent。

该脚本没有保存凭据；运行前必须在当前 shell、服务管理器或定时任务中设置环境变量。

### 3.4 `webapp/`：独立网页管理入口

网页服务不导入 Telegram Bot 模块，使用标准库 HTTP 服务和原生 HTML/CSS/JavaScript 实现，默认监听 `127.0.0.1:8765`。

| 文件 | 作用 |
| --- | --- |
| `webapp/backend.py` | 本地设置存储、qBittorrent Web API 适配、M-Team API/RSS/考核接口适配，以及搜索、添加、分类和删除等业务操作。 |
| `webapp/brush.py` | SQLite 刷流状态、每分钟任务指标和刷流日志、RSS 筛选、收益分排序、种子下载、qBittorrent 导入、任务同步、保种清理和后台周期调度。 |
| `webapp/brush_score.py` | 种子收益分公式（做种人数分档、下载人数、优惠倍率、体积系数），候选与存量共用；以及从 qBittorrent 任务取 swarm 总数。 |
| `webapp/server.py` | 路由和 HTTP JSON 接口，提供页面、静态文件及 `/api/*` 服务。 |
| `webapp/templates/index.html` | 任务管理、M-Team 搜索、刷流设置和连接设置四个页面区域。已隐藏“订阅剧集”。 |
| `webapp/static/app.js` | 前端请求、分页、表格/搜索结果渲染、表头排序交互与状态、字节格式化、设置保存和连通性测试交互。 |
| `webapp/static/task-sort.js` | 排序纯逻辑与 qBittorrent 状态中文映射，用 UMD 包装以同时供浏览器和 node 测试使用。 |
| `webapp/static/app.css` | 简洁的响应式布局和表单、表格、可排序表头指示、提示样式。 |
| `webapp/__init__.py` | 标记 `webapp` 为 Python 包。 |

网页功能对应关系：

- 任务管理：对应 Telegram 的 `/qbtasks`、`/listcats`、修改分类和删除任务。
- 刷流：后台按设置周期读取刷流 RSS，筛选免费种子并导入 qBittorrent；SQLite 默认保存于 `tmp/brush_state.sqlite3`。
- 刷流日志：每次刷流周期都保存一条周期记录，新增和删除任务另保存任务级记录；首页默认显示最近 24 小时并支持分页，日志默认保留 30 天，可在刷流设置中调整。
- 优惠展示：`_task_view` 会带上刷流任务加种时记录的优惠码、显示名和是否已到期，前端在任务名旁渲染徽章。非刷流任务没有记录，不显示徽章。已经下载完的任务即使优惠到期也只显示徽章，不会被这条规则删除。
- 未完成且失去免费优惠：加种时把 `discountEndTime` 存进 `brush_torrents.discount_end_unix`（0 表示免费且不会到期，NULL 表示还没回填）。未完成任务在该时间点之后仍然没下载完，就停止并删除——继续下载只会消耗下载量。整个规则受 `brush_delete_unfinished_not_free` 开关控制，默认开启。
- 优惠刷新：`_run_discount_refresh` 由 `_run_loop` 每 `DISCOUNT_REFRESH_INTERVAL_SECONDS`（30 分钟）触发一次，取 `discount_refresh_batch` 里的任务调 M-Team 详情接口，写回优惠、到期时间和 `discount_checked_at`。批次上限 `DISCOUNT_REFRESH_BATCH_SIZE`（15）是因为查询和刷流、保种检查共用同一个线程；排序把未完成的放前面（只有它们会被删除），同组内优先最久没查过的，`discount_checked_at` 为 NULL 的历史任务排最前。单个任务查询失败会用 `mark_discount_checked` 标记成已查询，否则它会一直占着队首让后面的任务永远轮不到。
- 保种清理：每分钟读取 qBittorrent 任务状态，只处理 `brush_torrents` 中登记的刷流任务。任务完成且达到最小保种时间后，下载人数/做种人数比例低于阈值、最近一小时上传增量（`brush_retention_upload_mb_per_hour`，单位 MB）低于阈值或收益分持续低于阈值时删除；未完成任务还会按未完成下载超时和 stallDL 连续时间判断。这里的人比判断取 tracker 报的 swarm 总数（`num_complete`/`num_incomplete`），**不取** `num_seeds`/`num_leechs` —— 后两者是本地客户端当前连上的对端数，做种时经常是 0，用它算比例会把「暂时掉线」误判成「没有市场」而立即删除。每次检查记录进度、下载量、上传量、速度、swarm 人数和当时的收益分，手动删除任务后同步清除历史。因 stallDL 或收益分过低自动删除的任务会按 M-Team 种子 ID 写入冷却表，冷却期内 RSS 再次出现时跳过；冷却时长可在网页设置中调整。
- 收益分展示：`_task_view` 优先返回保种周期写下到 `brush_torrents.score` 的动态分（含交付因子），那正是判定用的值；还没跑过保种周期时退回 `brush_score.score_for_task` 的纯 swarm 分。两种情况都是同一套算法，页面上看到的分数不会和判定用的分数脱节。`score` 为 `None` 时前端显示「—」，用来区分「0 分」和「swarm 数据还没回来」。非刷流任务没有 `brush_torrents` 记录，走纯 swarm 分。
- 磁盘超限淘汰：刷流周期里算出 `available`（剩余空间减去未完成刷流任务的在途占用）后，若仍低于保留线，`_evict_for_space` 会按分数升序挑已完成、且 `seeding_time` 已过 `brush_retention_min_seeding_hours` 的任务删除，直到 `available` 回到线上。未完成任务不参与（删掉等于白费已下载的部分），每轮上限沿用 `brush_max_score_deletes_per_cycle`，删除会写 `evict` 冷却防止下一轮被 RSS 重新收录。
- 收益分：`brush_score.py` 的 `rate()` 由候选种子和存量种子共用，输入是做种人数、下载人数、优惠和体积，输出可比较的分数。候选按 `(优惠档位, -收益分, RSS 序)` 排序后择优添加；存量的分数每分钟由 `_task_score` 算出后随指标一起写入 `brush_torrent_metrics`，并同步写到 `brush_torrents.score` 供任务列表直接读取。`_task_score` 在 `rate()` 之上再乘一个 `delivery_factor`：拿该任务最近一小时（`UPLOAD_RATE_WINDOW_SECONDS`）的实测上传量，去除以「所有任务里的最大上传量 × 100 / `brush_delivery_baseline_percent`」，夹在 [0,1]。基准越大越宽松：200%（默认）时达到冠军产出的一半即免罚，100% 时必须追平冠军。参照值来自 `_check_retention` 里先收集齐的所有任务上传速率，样本少于 `DELIVERY_MIN_SAMPLE_TASKS`（3）时参照值为 None、因子恒为 1；基准填 0 或历史不足一小时同样按 1 算。结果按 [0,1] 线性映射到 [DELIVERY_FLOOR, 1]，也就是最低打到 0.1 而不是 0——归零会让任何正数的 `brush_score_min` 立刻判它出局，留下一折的下限后基础分高的种子还能扛过去。因为上限是 1，存量分不会超过同等条件的候选分，两侧仍在同一个刻度上。低分淘汰由 `_low_score_seconds` 按 180 秒采样间隔寻找一段没有缺口的连续低分记录，达到 `brush_score_min_minutes` 才判定删除，且每个保种周期最多删除 `brush_max_score_deletes_per_cycle` 个。swarm 人数取 `num_complete`/`num_incomplete`（swarm 总数）而非 `num_seeds`/`num_leechs`（已连接数），两者同时为 0 时视为数据缺失而不是没有下载者。
- 任务分组：数据库中仍存在且 qBittorrent 可找到的刷流任务显示在上方，其他任务收起显示；qBittorrent 中手动删除任务后，下一次同步会删除对应追踪记录。
- 任务表排序：两张任务表可点击表头排序，同一列连续点击为降序（最大值在上）、升序、取消排序，两张表的状态各自独立保存在 `state.taskSort` 中。可排序的列是任务、收益分、状态、进度、大小、上传速度、下载速度、累积上传、累积下载和分类。排序在 `renderTasks` 每次重渲染时由 `TaskSort.sortTasks` 重新应用，因此 3 秒自动刷新不会丢失排序；表头 `aria-sort` 只在排序状态变化时更新。数值列按原始字节比较，字符串列用 `localeCompare` 的 `zh` 规则排序，状态列按映射后的中文名排序。
- M-Team 搜索：对应 Telegram 的关键词搜索、选择分类和添加任务流程。
- 新手考核：任务管理页读取 M-Team 当前有效考核，显示状态、时间、目标和当前进度；接口数据异常时显示错误追踪信息。
- 账号信息：任务管理页读取 M-Team 的用户名、魔力值、分享率、上传量、下载量和当前上传/下载活动数，并在一行显示。
- 自动刷新：任务管理页每 3 秒刷新 qBittorrent 任务、进度、速度、刷流状态和刷流日志，每 3 分钟刷新 M-Team 考核信息；同类请求不会重叠执行。
- 设置：连接设置保存 qBittorrent/M-Team 参数；刷流设置分为基本设置、下载条件和保种条件，并提供未完成下载超时与免费剩余时间联动、分类迁移按钮。
- 删除：提供“删除任务和文件”与“仅删除任务”两种操作；实际删除前浏览器会二次确认。

设置文件默认是 `tmp/web_settings.json`，敏感字段只返回“已设置/未设置”状态，页面不会回显已保存值。刷流数据库默认是 `tmp/brush_state.sqlite3`，可使用 `WEB_SETTINGS_PATH` 和 `WEB_BRUSH_DATABASE_PATH` 改变保存位置。

### 3.3 `reannounce.py`

独立的 qBittorrent 维护脚本：

- 读取 `QBIT_URL` 或 `QBIT_HOST`、`QBIT_USERNAME`、`QBIT_PASSWORD`。
- 登录 qBittorrent 并遍历任务。
- 只处理 `num_seeds < num_leechs` 的任务。
- 如果任务 `time_active` 已超过 6 小时则跳过，否则调用任务的 `reannounce()`。

该脚本没有命令行参数，适合手动执行或由外部定时器调用。

## 4. `mteam/`：M-Team 数据获取和刷流

### 4.1 `mteam/brush.py`

这是自动刷流的核心脚本，主要由以下组件组成：

| 组件 | 职责 |
| --- | --- |
| `Config` | 读取 M-Team、qBittorrent、Telegram 和刷流策略配置，并检查关键环境变量。 |
| `Utils` | 文件大小格式化、GB 转字节、时区处理和随机异步延迟。 |
| `QBittorrentManager` | 登录 qBittorrent、统计未完成任务、读取剩余空间、添加 URL 种子或本地 `.torrent` 文件。 |
| `TelegramNotifier` | 发送刷流成功摘要、磁盘空间警告和运行状态通知。 |
| `MTeamManager` | 调用 M-Team API 获取种子详情、生成下载链接和读取 RSS。 |
| `DataManager` | 读写已处理种子记录，并在 JSON 损坏时创建备份。 |
| `TorrentProcessor` | 执行 RSS 筛选、API 复核、优惠判断、命名和添加任务的完整流程。 |

一轮刷流大致按以下步骤运行：

1. 登录 qBittorrent。
2. 检查未完成任务数量；超过 `MAX_UNFINISHED_DOWNLOADS` 时暂停本轮。
3. 获取 M-Team RSS，过滤已经处理过的 ID。
4. 过滤发布时间、大小和优惠状态。默认只接受 `FREE` 或 `_2X_FREE`。
5. 检查免费剩余时间、下载者/做种者比例和 API 返回的精确大小。
6. 调用 M-Team API 生成下载 token URL。
7. 根据 M-Team ID、分类和标题生成 qBittorrent 任务名。
8. 通过 URL 添加任务，或在 `--save_torrent_at` 模式下先用 `curl` 下载 `.torrent` 再导入。
9. 保存处理状态，向 Telegram 发送本轮摘要。

重要的默认策略：

- `MIN_TORRENT_SIZE_GB=0.1`，`MAX_TORRENT_SIZE_GB=30`；启动脚本会将最大值调整为 150 GB。
- `SEED_PUBLISH_BEFORE_HOURS=24`：只处理最近发布的 RSS 项目。
- `SEED_FREE_TIME_HOURS=8`：免费剩余时间不足时跳过。
- `DOWNLOADERS_TO_SEEDERS_RATIO=1.0`：有下载者时检查 L/S 比例；没有下载者时当前实现允许继续处理。
- `API_REQUEST_DELAY_MIN/MAX`：在 API 请求前加入随机延迟，降低请求过于集中的概率。

运行状态通常写入 `mteam/brush_data.json`。该 JSON 文件属于运行时数据，不应提交到代码仓库。

### 4.2 `mteam/rss_monitor.py`

这是 M-Team RSS 新种通知器，与自动刷流相互独立，不会把任务添加到 qBittorrent。

主要功能：

- 从 `MT_RSS_URL_MOVIE` 获取 RSS XML。
- 从链接或 GUID 提取种子 ID。
- 解析标题中的分类、字幕/副标题和大小。
- 将分类 ID、英文名、简体名映射为繁体中文分类名。
- 规范化发布时间和副标题，并按发布时间倒序排列。
- 读取历史推送 ID，只推送真正的新种。
- 每轮最多推送 10 条，只有 Telegram 发送成功后才写入已推送记录。
- 历史记录默认最多保留 500 条，超出后保留最近 200 条。
- RSS 内容或状态文件异常时记录日志；状态 JSON 损坏时会备份后重新初始化。

主要类：

- `CategoryManager`：分类 ID、英文名、简繁中文名互查。
- `Config`：读取 RSS 地址、Telegram 配置、记录文件和日志级别。
- `TelegramNotifier`：格式化并发送 HTML 消息。
- `DataManager`：维护 `all_pushed_ids` 和 `last_pushed_batch_ids`。
- `RSSParser`：请求、清洗和解析 RSS。
- `FeedMonitor`：去重、批量发送和成功后持久化。

运行状态默认写入 `mteam/rss_monitor_data.json`。

## 5. `qbittorrent/`：qBittorrent 管理和运维

### 5.1 `qbittorrent/tasks_cleanup.py`

这是规则驱动的 qBittorrent 智能清理器。它会先按分类和标签将任务分为：

- `non_brushing`：非刷流任务，优先保护文件。
- `brushing`：刷流任务，允许按活跃度、收益和做种时间清理。
- `unclassified`：无法识别的任务，默认跳过。

Freeleech 标签会被识别为特殊属性；如果任务没有其他分类，带 Freeleech 标签的任务会按刷流任务处理。

清理逻辑包括：

1. 新添加少于 24 小时的任务跳过。
2. 正在上传、强制上传或已完成做种状态的任务在优先阶段跳过，避免短暂状态变化导致误删。
3. 非刷流任务只有在错误、文件缺失或未知状态时删除任务记录，保留本地文件。
4. 刷流任务的严重错误状态删除任务和文件。
5. 对停滞上传、暂停上传、零速上传/下载等状态进行持续时间监控。
6. Freeleech 且无下载者时使用更长的停滞保留时间；非 Freeleech 且有下载者时使用独立阈值。
7. 补丁增加了“添加超过 24 小时且仍处于停滞下载/零速下载”的删除候选逻辑。
8. 非 Freeleech 活跃做种任务满足高分享率、低需求或长期无活动条件时执行“荣退”。
9. 所有操作记录日志，可通过 `DRY_RUN=true` 进行演习；可选发送 Telegram 清理报告。

监控状态默认保存到 `mteam/delete_record_data.json`。该脚本会真实删除任务或文件，首次使用应先启用 `DRY_RUN` 并观察日志。

### 5.2 `qbittorrent/qbittorrent_space_reclaimer.py`

这是按磁盘可用空间自动回收数据的独立脚本，侧重安全删除：

- 可通过 `--path` 指定监控卷，默认 `/media/ST2000/`。
- 可用空间低于或等于 `--min-free-percent` 时开始回收，默认 15%。
- 只选择已完成、处于做种状态、属于刷流分类/标签且超过 `--inactive-hours` 未活动的任务，默认 4 小时。
- 按最久未活动的 LRU 顺序逐个处理。
- 支持将 qBittorrent 容器路径 `/downloads` 映射到宿主机 `/media/ST2000/PT`。
- 删除前记录任务文件，调用 qBittorrent `torrents/delete` API，并确认任务已经消失。
- 如果 API 删除任务后仍遗留已确认且位于监控根目录内的文件，只删除这些文件，不递归删除宽泛目录。
- 删除后等待磁盘空间刷新；空间恢复到阈值以上立即停止。
- 支持 `--once`、`--dry-run` 和 SIGINT/SIGTERM 中断。

可用参数包括 `--path`、`--min-free-percent`、`--inactive-hours`、`--interval-hours`、`--url`、`--username`、`--password`、`--category`、`--tags`、`--dry-run` 和 `--once`。

### 5.3 `qbittorrent/qbit_error_autostart.py`

错误任务自动恢复器：

- 通过 qBittorrent Web API 登录并获取错误状态任务。
- 将错误任务的 `setForceStart` 设置为 true，再调用 `start`。
- `--once` 执行一次；不带该参数时按 `--interval` 周期检查。
- 支持 `QBIT_URL`、`QBIT_USERNAME`、`QBIT_PASSWORD`、`QBIT_API_KEY` 环境变量，也支持命令行覆盖。
- 默认不携带任何凭据，未配置时不会使用代码内的账号或 key。

### 5.4 速度控制脚本

| 文件 | 功能 |
| --- | --- |
| `speeds_set_download.py` | 根据上海时间设置全局下载限速：00:00–09:00 为 40 MB/s，其他时间为 18 MB/s。 |
| `speeds_set_upload.py` | 在 768–2048 KB/s 范围内随机设置全局上传限速。 |
| `speeds_set_manual.py` | 手动设置全局上传限速 512 KB/s、下载限速 5 MB/s。 |

三个脚本都从环境变量读取 qBittorrent 连接信息；缺少用户名或密码时只记录错误并退出，不会尝试使用硬编码凭据。

### 5.5 `qbittorrent/run_tasks_cleanup.sh`

`tasks_cleanup.py` 的循环启动器：

- 优先使用项目上级目录的 `venv/bin/python` 或 `.venv/bin/python`。
- 设置 qBittorrent 地址、端口、证书校验、刷流分类/标签、监控文件路径和日志级别。
- 用户名和密码只从外部环境变量继承。
- 默认将 `DRY_RUN` 设为 `True`。
- 每 60 秒执行一次 `tasks_cleanup.py`。

## 6. `telegram/`：Telegram 交互入口

### 6.1 `telegram/mt_helper.py`

这是项目的主 Telegram 机器人，使用 `python-telegram-bot` 的轮询模式。

#### 后端功能

- `MTeamManager`：调用 M-Team API 获取种子详情、搜索结果和下载 token URL。
- `QBittorrentManager`：连接 qBittorrent，读取任务和分类、添加任务、查找任务、修改分类、删除任务。
- 根据 `[M-Team ID]` 前缀从任务名识别 M-Team 资源 ID。
- 将任务按添加时间倒序分页展示，显示进度、大小、速度、状态、分类和 M-Team ID。
- 对 qBittorrent 的添加结果、重复任务和 API 错误进行处理。

#### 用户功能

- `/start`：显示主菜单。
- `/help`：显示帮助。
- `/add <M-Team ID>`：按 ID 直接添加种子。
- `📥 添加任务`：输入 M-Team ID 后选择 qBittorrent 分类、默认分类或无分类。
- `🔍 搜索种子`：输入关键词，查看分页结果并选择下载。
- `🔄 修改分类`：按 M-Team ID 查找任务并修改或移除分类。
- `🗑️ 删除任务`：按 M-Team ID 查找任务，选择“删除任务和文件”或“仅删除任务”。
- `/listcats`：列出 qBittorrent 分类及保存路径。
- `/qbtasks [页码]`：分页查看 qBittorrent 任务。
- `/cancel` 或菜单取消按钮：清理当前会话状态并返回主菜单。

如果配置了 `TG_ALLOWED_CHAT_IDS`，机器人只允许列表中的聊天 ID 操作；未配置时当前实现会放宽访问限制，因此生产环境建议设置该变量。

主要必需环境变量：`MT_APIKEY`、`TG_BOT_TOKEN_MT`、`TG_ALLOWED_CHAT_IDS`、`QBIT_HOST`、`QBIT_USERNAME`、`QBIT_PASSWORD`。M-Team 地址和 qBittorrent 端口等非敏感配置也可通过环境变量调整。

### 6.2 `telegram/mt_helper_bak.py`

旧版 Telegram 机器人备份，保留了与 `mt_helper.py` 类似的 M-Team 搜索、添加、任务管理和分类操作流程。它不是当前主入口，适合在修改主脚本前参考或回退，不建议与新版同时运行。

### 6.3 `telegram/daily_news_dayu.py`

每日新闻图片推送脚本，与 M-Team/qBittorrent 业务独立：

- 从固定的四个外部图片接口获取“摸鱼日历、摸鱼日报、新闻简报、情感花园”。
- 使用 Pillow 验证返回内容是否为有效图片。
- 将每张图片以独立消息发送到 Telegram。
- 图片之间默认间隔 5 秒，避免连续发送过快。
- 从 `TELEGRAM_BOT_TOKEN` 和 `TELEGRAM_CHAT_ID_1` 读取 Telegram 配置。

## 7. `tests/`：测试

### `tests/test_qbittorrent_space_reclaimer.py`

空间回收器的单元测试，共 8 项，使用 mock、临时目录和伪造响应，不连接真实 qBittorrent，也不删除真实文件。覆盖：

- 删除 API 的 POST 表单字段。
- HTTP 错误中包含 qBittorrent 返回详情。
- Docker/宿主机路径映射。
- 路径安全限制，拒绝绝对路径和 `..` 穿越。
- 刷流分类/标签匹配。
- LRU 时间回退逻辑。
- 中断信号处理。
- 删除一个候选任务后空间恢复到阈值以上即停止。

### `tests/test_web_backend.py`

网页后端的本地测试，覆盖设置文件的敏感字段隐藏、空白凭据保留、主动清除凭据、文件权限、显示格式化函数、`_task_view` 的原始流量字段和 M-Team 考核响应解析，不连接真实 qBittorrent 或 M-Team。

### `tests/frontend/`

网页前端的 node 测试，使用 Node 内置的 `node:test`，不需要 `npm install`，也不需要浏览器。

- `task-sort.test.cjs`：`task-sort.js` 的纯逻辑，覆盖三态排序循环、各列升降序、数值列不被当作字符串比较、中文按拼音排序、`null` 状态保持原序、排序不修改入参、状态码映射与未知状态回退。
- `task-table.test.cjs`：在最小 DOM 桩上执行真实的 `webapp/static/app.js`，覆盖表头点击接线、排序在重新渲染后保持、两张表排序互不影响、`aria-sort` 指示器状态、状态列中文渲染，以及字节格式化与后端 `format_bytes` 输出一致。

`.cjs` 后缀用于锁定 CommonJS，不依赖 `package.json` 的 `type` 字段，因此 `unittest discover -s tests` 不会递归进入该目录，也不会匹配这些文件。

执行测试：

```bash
PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m unittest discover -s tests -v
node --test tests/frontend/
```

表头点击的视觉表现（悬停样式、指示器箭头）由 CSS 渲染，不在自动化测试范围内，需在浏览器中人工确认。

## 8. 配置和运行

### 8.1 虚拟环境

```bash
source .venv/bin/activate
python -m pip install -r requirements.txt
```

### 8.2 通用 qBittorrent 配置

以下变量由多个脚本共用：

| 变量 | 用途 |
| --- | --- |
| `QBIT_HOST` / `QBIT_URL` | qBittorrent WebUI 地址；不同脚本使用的变量名略有区别。 |
| `QBIT_PORT` | WebUI 端口。 |
| `QBIT_USERNAME` | WebUI 用户名，必须由外部提供。 |
| `QBIT_PASSWORD` | WebUI 密码，必须由外部提供。 |
| `QBIT_API_KEY` | 错误任务恢复器的可选 API key，必须由外部提供。 |
| `QBIT_VERIFY_CERT` | 是否校验证书。 |

### 8.3 M-Team 和 Telegram 配置

| 变量 | 使用组件 |
| --- | --- |
| `MT_APIKEY` | 刷流脚本和 Telegram 机器人访问 M-Team API。 |
| `MT_RSS_URL_BRUSH` | `mteam/brush.py` 的刷流 RSS。 |
| `MT_RSS_URL_MOVIE` | `mteam/rss_monitor.py` 的新种 RSS。 |
| `MT_HOST` | M-Team API 主机。 |
| `MT_WEB_ORIGIN` | M-Team 网页来源地址，默认 `https://kp.m-team.cc`，用于 API 来源校验。 |
| `TG_BOT_TOKEN_MT` | 主 Telegram 管理机器人。 |
| `TG_BOT_TOKEN_MONITOR` | RSS 监控、刷流摘要和清理报告机器人。 |
| `TG_ALLOWED_CHAT_IDS` | 主机器人允许操作的聊天 ID 列表。 |
| `TG_CHAT_ID` | 监控/清理报告接收目标。 |
| `TELEGRAM_BOT_TOKEN` | 每日新闻图片推送机器人。 |
| `TELEGRAM_CHAT_ID_1` | 每日新闻图片推送目标。 |

### 8.4 常用启动命令

```bash
# 自动刷流
./start_brush.sh

# 综合循环，先演习一轮空间回收
./loop_brush.sh --once --dry-run

# RSS 新种监控
.venv/bin/python mteam/rss_monitor.py

# Telegram 管理机器人
.venv/bin/python telegram/mt_helper.py

# 独立网页管理服务
./start_web.sh

# 每日新闻图片推送
.venv/bin/python telegram/daily_news_dayu.py

# qBittorrent 调速
.venv/bin/python qbittorrent/speeds_set_download.py
.venv/bin/python qbittorrent/speeds_set_upload.py
.venv/bin/python qbittorrent/speeds_set_manual.py
```

## 9. 安全和运维注意事项

1. 所有凭据必须放在环境变量、受保护的服务配置或秘密管理系统中，不要写入 `.py`、`.sh`、README 或 patch。
2. 如果历史版本中的密码、API key 或 Bot token 曾经真实有效，即使现在已经从工作区删除，也应立即在对应服务中轮换。
3. `tasks_cleanup.py`、`qbittorrent_space_reclaimer.py` 和 Telegram 删除功能可能删除任务或文件。首次运行应使用 `DRY_RUN`/`--dry-run`，确认日志后再启用实际删除。
4. `mteam/brush.py` 的磁盘空间保护逻辑当前部分条件带有 `and False`，因此开始前及单个候选筛选阶段不会按 `DISK_SPACE_LIMIT_GB` 拦截；添加任务后仍会根据累计空间停止继续添加。需要严格磁盘保护时应先审查该逻辑。
5. `loop_brush.sh` 的实际 `QBIT_URL` 默认值与帮助文本中的示例端口存在差异，部署时应显式设置 `QBIT_URL` 或使用 `--url`。
6. `start_brush.sh` 在重新创建虚拟环境时偏向 `/usr/bin/python3.13`；当前项目 `.venv` 已存在时不会触发该分支。如果删除虚拟环境后重新部署，应确认系统 Python 版本和脚本路径。
7. `.gitignore` 会忽略 JSON 文件，因此刷流、RSS 监控和清理器的运行状态不会自动进入版本控制；需要备份时应单独处理这些状态文件。
