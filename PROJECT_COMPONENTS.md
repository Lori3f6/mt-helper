# 项目结构与依赖规则

当前版本：0.5.0。网页、后台调度和 CLI 共用一个 Python 包；源码运行入口为 `start_web.sh`。

## 请求与执行流程

```mermaid
flowchart TD
    Browser[浏览器 ES modules] --> HTTP[HTTP 路由 / 认证 / SSE]
    CLI[mt-helper CLI] --> HTTP
    HTTP --> App[WebBackend 组合与接口]
    App --> Account[账号缓存 / Seedbox / 推送]
    App --> Tasks[任务查询与操作]
    App --> Brush[刷流调度]
    App --> Magic[刷魔调度]
    App --> Reannounce[自动 reannounce]
    App --> Retention[历史记录定期清理]
    Brush --> BrushWorkers[RSS 周期 / 保种清理 / 优惠复查]
    Magic --> MagicWorkers[网站快照 / 候选 / 预算 / 替换 / 手动添加]
    Account --> Drivers[外部服务驱动]
    Tasks --> Drivers
    BrushWorkers --> Drivers
    MagicWorkers --> Drivers
    Reannounce --> Drivers
    App --> Storage[SQLite repositories]
    BrushWorkers --> Storage
    MagicWorkers --> Storage
    Reannounce --> Storage
```

## Python 模块

| 模块 | 职责 |
| --- | --- |
| `cli.py`、`__main__.py` | 服务启动、HTTP 控制命令、备份、显式旧状态导入。 |
| `bootstrap.py` | 源码/tar 入口的环境检查、虚拟环境创建与修复、依赖安装和启动交接；仅依赖标准库。 |
| `server.py` | HTTP 路由、静态资源和服务启动/关闭。 |
| `http_auth.py`、`auth.py` | HTTP 认证边界，以及会话、密码和通行密钥管理。 |
| `http_events.py` | SSE 状态与通知增量推送、断线续传。 |
| `backend.py` | 组装依赖，提供现有 HTTP 接口所需的方法。 |
| `settings_schema.py`、`settings.py` | 默认值、字段约束、设置兼容与原子存储。 |
| `tasks.py`、`task_snapshot.py` | 任务命令、展示数据、短期 qBittorrent 查询缓存。 |
| `account.py` | 账号缓存、后台刷新、失败重试及通知去重。 |
| `seedbox.py`、`notifications.py` | Seedbox 检测策略、暂停策略和 Bark 通知策略。 |
| `brush.py`、`brushing/` | 刷流调度与控制；RSS、策略、周期、候选报告、保种、优惠复查分别实现。 |
| `magic.py`、`magic_farming/` | 刷魔调度与控制；数据转换、规则、预算、网站、候选、替换、清理、手动操作分别实现。 |
| `reannounce.py` | 独立的自动 reannounce 生命周期、次数与增长判定。 |
| `history_retention.py` | 按通用设置定期清理过期任务记录与通知；保留天数为 0 时不清理。 |
| `brush_score.py`、`magic_score.py` | 纯计算规则，不执行网络或文件操作。 |
| `drivers/` | M-Team、qBittorrent、Bark 适配；HTTP 传输、取消和审计分别实现。 |
| `storage/` | 数据库连接、迁移、任务/历史/消息/候选/替换等持久化操作。 |
| `process_lock.py`、`cancellation.py`、`workers.py` | 单服务进程约束、取消信号及工作循环的异常恢复。 |
| `maintenance.py`、`files.py` | 备份与原子文件写入。 |

服务通过构造参数接收存储、驱动工厂或回调；业务模块不导入 `backend.py` 或 HTTP 路由。调度器组合工作对象，不使用继承或动态属性转发拼接功能。`BrushRuntime`、`MagicRuntime` 只共享所属功能的状态、取消、进度和驱动依赖，不反向引用调度器。

`backend.py`、`brush.py` 和 `magic.py` 保留部分旧名称与显式转发方法，减少现有调用方的迁移成本。新增代码应直接导入实际负责该功能的模块。

## 状态与并发

- SQLite 连接统一启用 busy timeout，以 WAL 工作。迁移由 `user_version` 与 `schema_migrations` 记录，升级前备份、升级失败回滚。
- 通知中心使用独立 `MessageStore`；刷魔不再依赖刷流状态对象。
- 网页读取任务不会对账、认领或删除任务。所属调度器负责改变其管理的任务状态。
- 同一数据库使用文件锁限制一个服务进程。CLI 通过 HTTP 操作现有服务，不再启动另一套循环。
- 设置按文件状态缓存，同路径的更新共享锁，并采用临时文件、fsync 和原子替换；仅值实际变化时写盘，后台仅应用相关变更，避免自动保存反复触发启停。
- qBittorrent 任务查询有 2 秒缓存，并发读取复用同一轮请求；用户操作后失效，返回副本避免调用方修改缓存。
- 关闭服务会发送取消信号、唤醒等待并等待工作线程退出；取消可中断已连接的 urllib 读操作。系统 DNS 解析等底层阻塞仍受操作系统行为限制。

## 前端

`templates/index.html` 加载 `static/app.js`，其职责是初始化、依赖接线和刷新周期。`static/modules/` 按账号、任务、刷流、刷魔、通知、设置、认证和主题拆分，使用原生 ES modules，无打包运行时依赖。

`state.js` 保存共享页面状态；`api.js` 只处理请求，通过回调通知认证过期及错误，不反向导入 UI 功能。事件绑定集中在 `events.js`，纯格式化在 `format.js`，排序函数继续由 `task-sort.js` 提供。模块依赖应保持无环。样式位于 `static/app.css`。

`dialogs.js` 统一弹窗打开、动画关闭、遮罩点击、Esc 和焦点恢复，业务模块只填充内容并调用公共入口；删除确认与详情弹窗共用该入口。`pagination.js` 统一刷流、刷魔候选、搜索和通知的页码输入、范围修正、加载状态与翻页按钮，不执行业务请求；各功能通过回调提供换页行为，定时刷新不会覆盖正在编辑的页码。

`autosave.js` 统一管理设置草稿、输入防抖、串行保存和失败重试；`settings.js` 提交变更字段，`auth.js` 负责登录设置的整组校验及会话衔接。仅清除服务器已确认的输入版本，防止较早响应覆盖连续编辑；凭据、监听地址及网段离开输入框后提交，草稿仅保存在当前页面内存中。

`dashboard.js` 管理任务标签页和键盘导航；`cycle-report.js` 为 RSS 实时弹窗和通知详情提供已添加、未添加、已存在三组列表，并与首页进度共用判定标签。后台 `brushing/cycle.py` 按 RSS 顺序逐项筛选，合格即添加并更新空间与任务数量；`brushing/report.py` 记录完整候选状态、是否合格及是否命中缓存，通过状态流提供运行中快照，并在周期结束时写入通知 payload；通知列表和通知增量流省略完整报告，详情按需读取。

`brushing/task_details.py` 为 RSS 已存在任务和删除通知提供共用的数据快照；`rss-task-details.js` 展示已有任务进度、添加时间与流量，实时弹窗叠加首页已读取的任务数据，历史通知保持当轮快照。`storage/brush.py` 将 RSS 判定缓存的规则版本与 GMT+8 清理日期写入 `brush_meta`，按设置在当天首次请求前原子清空缓存；跨午夜时重新检查日期。网页服务启动时可按独立开关强制清空判定缓存，在后台任务启动前仅执行一次；关闭启动清理后仍保留日期和规则版本检查。

`brushing/deletion_report.py` 从保种检查已读取的 qBittorrent 任务中提取删除前快照，不额外请求客户端；删除成功后，`storage/brush_history.py` 将快照随通知原子写入。`deletion-report.js` 展示基本信息、流量和 Peer/Seeder 明细，区分连接数与 Tracker 总数。完整快照仅随通知详情返回；缺失字段保留为空，旧记录不回填推测数据。

## 分发与可选工具

`pyproject.toml` 只发布 `webapp` 包及网页资源，Python 要求 3.11+；`requirements-web.txt` 与包元数据固定同一 WebAuthn 版本。`build_web_release.sh` 提供无需安装包的 tar 分发。两种方式都使用 `VERSION` / 安装包元数据读取版本。

源码/tar 的 `start_web.sh` 选择 Python 后直接执行 `bootstrap.py`，在项目初始化锁内准备 `.venv`，随后用 `exec` 交接给服务。运行依赖使用 `package==version` 固定版本；环境和依赖健康时不联网安装。`.bootstrap-cache/`、环境备份和锁文件排除在版本控制与 Docker 构建上下文之外。

未迁移功能的参考实现统一放在 `archive/legacy/`，包括 Telegram Bot、RSS/新闻通知、限速、错误任务恢复和主机磁盘高级回收。归档保留原依赖清单和空间回收用例，不被网页包、发布包或当前测试目录引用。

旧的任务清理循环和根目录 reannounce 脚本已删除，对应能力由刷流/刷魔保种模块与自动 reannounce 服务负责。旧规则并不与新版逐项相同，后续以新版任务归属和设置为准。归档索引见 [archive/README.md](archive/README.md)，迁移计划见 [MILESTONES.md](MILESTONES.md)。


## 开发约定

安装 `python -m pip install '.[dev]'` 后，使用 `ruff check webapp` 和 `ruff format --check webapp` 检查静态问题与格式。可用 `python -m compileall -q webapp` 编译检查，再通过 `python -m pip wheel --no-deps .` 和 `./build_web_release.sh` 构建包。这些命令不访问配置中的外部服务或运行真实刷流。

已有 Python 用例位于 `tests/`，前端用例位于 `tests/frontend/`；需要回归验证时可分别使用 `python -m unittest discover -s tests` 和 `npm test`。前端用例通过 Node 的 VM 模块加载器执行真实 ES modules，npm 脚本已包含所需标志。

新增功能按“服务策略 → 驱动 / 存储”依赖，不让驱动或存储回调 HTTP 层；新增数据库变更追加迁移，不修改已发布迁移；新增浏览器功能使用命名导入导出，避免引入循环依赖。外部网络操作应支持取消，只有可安全重复的请求才能开启传输层重试。
