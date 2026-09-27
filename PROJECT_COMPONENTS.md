# 项目结构与依赖规则

当前版本：0.4.0。网页、后台调度和 CLI 共用一个 Python 包；源码运行入口为 `start_web.sh`。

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
| `server.py` | HTTP 路由、静态资源和服务启动/关闭。 |
| `http_auth.py`、`auth.py` | HTTP 认证边界，以及会话、密码和通行密钥管理。 |
| `http_events.py` | SSE 状态与通知增量推送、断线续传。 |
| `backend.py` | 组装依赖，提供现有 HTTP 接口所需的方法。 |
| `settings_schema.py`、`settings.py` | 默认值、字段约束、设置兼容与原子存储。 |
| `tasks.py`、`task_snapshot.py` | 任务命令、展示数据、短期 qBittorrent 查询缓存。 |
| `account.py` | 账号缓存、后台刷新、失败重试及通知去重。 |
| `seedbox.py`、`notifications.py` | Seedbox 检测策略、暂停策略和 Bark 通知策略。 |
| `brush.py`、`brushing/` | 刷流调度与控制；RSS、策略、周期、保种、优惠复查分别实现。 |
| `magic.py`、`magic_farming/` | 刷魔调度与控制；数据转换、规则、预算、网站、候选、替换、清理、手动操作分别实现。 |
| `reannounce.py` | 独立的自动 reannounce 生命周期、次数与增长判定。 |
| `brush_score.py`、`magic_score.py` | 纯计算规则，不执行网络或文件操作。 |
| `drivers/` | M-Team、qBittorrent、Bark 适配；HTTP 传输、取消和审计分别实现。 |
| `storage/` | 数据库连接、迁移、任务/历史/消息/候选/替换等持久化操作。 |
| `process_lock.py`、`cancellation.py`、`workers.py` | 单服务进程约束、取消信号及工作循环的异常恢复。 |
| `maintenance.py`、`files.py` | 备份与原子文件写入。 |

服务通过构造参数接收存储、驱动工厂或回调；业务模块不导入 `backend.py` 或 HTTP 路由。调度器组合工作对象，不使用继承或动态属性转发拼接功能。`BrushRuntime`、`MagicRuntime` 只共享所属功能的状态、取消、进度和驱动依赖，不反向引用调度器。

`backend.py`、`brush.py`、`magic.py` 和 `magic_state.py` 保留部分旧名称与显式转发方法，减少现有调用方的迁移成本。新增代码应直接导入实际负责该功能的模块。

## 状态与并发

- SQLite 连接统一启用 busy timeout，以 WAL 工作。迁移由 `user_version` 与 `schema_migrations` 记录，升级前备份、升级失败回滚。
- 通知中心使用独立 `MessageStore`；刷魔不再依赖刷流状态对象。
- 网页读取任务不会对账、认领或删除任务。所属调度器负责改变其管理的任务状态。
- 同一数据库使用文件锁限制一个服务进程。CLI 通过 HTTP 操作现有服务，不再启动另一套循环。
- 设置按文件状态缓存，同路径的更新共享锁，并采用临时文件、fsync 和原子替换，减少重复读取和部分写入。
- qBittorrent 任务查询有 2 秒缓存，并发读取复用同一轮请求；用户操作后失效，返回副本避免调用方修改缓存。
- 关闭服务会发送取消信号、唤醒等待并等待工作线程退出；取消可中断已连接的 urllib 读操作。系统 DNS 解析等底层阻塞仍受操作系统行为限制。

## 前端

`templates/index.html` 加载 `static/app.js`，其职责是初始化、依赖接线和刷新周期。`static/modules/` 按账号、任务、刷流、刷魔、通知、设置、认证和主题拆分，使用原生 ES modules，无打包运行时依赖。

`state.js` 保存共享页面状态；`api.js` 只处理请求，通过回调通知认证过期及错误，不反向导入 UI 功能。事件绑定集中在 `events.js`，纯格式化在 `format.js`，排序函数继续由 `task-sort.js` 提供。模块依赖应保持无环。样式位于 `static/app.css`。

## 分发与可选工具

`pyproject.toml` 只发布 `webapp` 包及网页资源，Python 要求 3.11+；`requirements-web.txt` 与包元数据固定同一 WebAuthn 版本。`build_web_release.sh` 提供无需安装包的 tar 分发。两种方式都使用 `VERSION` / 安装包元数据读取版本。

以下工具保留原路径，避免破坏现有 cron，但不进入网页包、发布包或网页运行依赖：

| 路径 | 独立用途 |
| --- | --- |
| `telegram/mt_helper.py` | Telegram Bot。 |
| `telegram/daily_news_dayu.py` | 新闻推送。 |
| `mteam/rss_monitor.py` | RSS 通知。 |
| `qbittorrent/` | 清理、空间回收、限速及错误任务恢复。 |
| 根目录 `reannounce.py` | 独立 reannounce 脚本。 |

这些工具使用根目录 `requirements.txt`。网页服务不依赖或导入它们；新功能应在网页应用的服务与驱动中实现，避免继续复制一套刷流引擎。旧入口及数据迁移见 [MIGRATION.md](MIGRATION.md)。


## 开发约定

安装 `python -m pip install '.[dev]'` 后，使用 `ruff check webapp` 和 `ruff format --check webapp` 检查静态问题与格式。可用 `python -m compileall -q webapp` 编译检查，再通过 `python -m pip wheel --no-deps .` 和 `./build_web_release.sh` 构建包。这些命令不访问配置中的外部服务或运行真实刷流。

已有 Python 用例位于 `tests/`，前端用例位于 `tests/frontend/`；需要回归验证时可分别使用 `python -m unittest discover -s tests` 和 `npm test`。前端用例通过 Node 的 VM 模块加载器执行真实 ES modules，npm 脚本已包含所需标志。

新增功能按“服务策略 → 驱动 / 存储”依赖，不让驱动或存储回调 HTTP 层；新增数据库变更追加迁移，不修改已发布迁移；新增浏览器功能使用命名导入导出，避免引入循环依赖。外部网络操作应支持取消，只有可安全重复的请求才能开启传输层重试。
