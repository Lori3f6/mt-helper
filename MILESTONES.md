# Milestone TODO

本文件记录功能边界和验收条件，不表示已创建 GitHub Milestone，也不承诺后续发布日期。

## M0 · 0.4.0 收尾

- [x] 拆分刷流、刷魔、账号、通知、持久化和浏览器模块。
- [x] 统一入口、进程锁、数据库迁移与备份。
- [x] 删除已被新版替代的旧刷流入口、任务清理和 reannounce 脚本。
- [x] 将未迁移能力归档到 `archive/legacy/`，隔离其依赖。
- [x] 补充源码、tar、Docker、systemd 部署步骤。
- [x] 一键启动自动准备 Python 虚拟环境、校验并安装依赖，兼容缺少 venv/ensurepip 的系统。
- [x] 设置表单自动保存，显示保存状态并保留失败后的输入。
- [ ] 完整运行时回归及真实 M-Team / qBittorrent / Bark 联调。

## M1 · 统一通知与 RSS 订阅

参考：`archive/legacy/mteam/rss_monitor.py`、`archive/legacy/telegram/mt_helper.py`。

- [ ] 建立通知渠道接口，将 Bark 和后续 Telegram 推送共用的开关、错误处理与事件内容分开维护。
- [ ] 增加 Telegram Bot Token、目标 Chat ID、启用与测试推送设置。
- [ ] RSS 新种子通知复用现有解析结果，持久化订阅与已发送 ID，重启后继续去重。
- [ ] 增加 RSS、Seedbox、账号读取失败等事件的渠道开关。
- [ ] 实现目前禁用的刷流失败、下载完成推送能力。
- [ ] 验收：同一事件不重复发送；推送失败不阻断任务；取消与重试可追踪。

## M2 · Telegram 管理入口

参考：`archive/legacy/telegram/mt_helper.py`。

- [ ] Bot 使用新版应用 API 进行搜索、添加、列表、分类与删除。
- [ ] 配置允许访问的聊天 ID，并使用服务 API key 认证。
- [ ] 保留分页交互，敏感删除区分保留文件和删除文件。
- [ ] 将 Bot 依赖作为可选安装项。
- [ ] 验收：Bot 与网页操作同一组服务和任务记录，不再维护重复的 M-Team/qBittorrent 业务代码。

## M3 · 限速与任务恢复

参考：`archive/legacy/qbittorrent/speeds_set_*.py`、`qbit_error_autostart.py`。

- [ ] 提供固定、分时和可选随机限速，参数、时区及开关可配置。
- [ ] 将上传/下载全局限速读写加入现有驱动接口。
- [ ] error 任务恢复默认关闭，可限制到项目管理的任务，并设置重试间隔、上限和冷却。
- [ ] 区分错误、手动暂停、磁盘空间不足，记录恢复动作与结果。
- [ ] 验收：关闭功能后停止执行；恢复过程不改变用户有意暂停的任务。

## M4 · 主机磁盘高级回收

参考：`archive/legacy/qbittorrent/qbittorrent_space_reclaimer.py` 及配套归档用例。

新版已具备 qBittorrent free-space 获取和管理任务的保种/空间规则；本里程碑只讨论额外的主机空间比例、LRU 和残留文件能力。

- [ ] 明确本机和远程 qBittorrent 的部署差异，配置受管目录与容器路径映射。
- [ ] 设计空闲比例阈值、LRU 选择和空间恢复后的停止条件。
- [ ] 将删除后的残留文件检查拆为独立能力，提供预览与操作记录。
- [ ] 验收：目录边界、任务归属和符号链接处理明确，避免与现有清理服务重复执行。

## M5 · 可选通知扩展

参考：`archive/legacy/telegram/daily_news_dayu.py`。

- [ ] 如需恢复新闻推送，以独立扩展提供数据源、时间表与渠道设置。
- [ ] 图片处理等依赖保持可选，网页核心无需安装。

## M6 · 1.0.0 多站点

详细边界与当前进度见 [docs/MULTI_SITE.md](docs/MULTI_SITE.md)。

- [x] 建立站点策略接口、M-Team 站点身份及历史数据归属；加入总刷流和 M-Team 独立空间上限。
- [x] 配置多个 M-Team 或通用 RSS 站点实例；M-Team 账号资料和考核单独刷新。
- [ ] 将任务和缓存键改为站点 ID 与种子 ID 的组合，并实现 qBittorrent 任务关联。
- [x] 全局与各站空间分别汇总，刷流周期串行添加，并在设置页比较总上限与各站上限之和。
- [ ] 独立调度、站点错误隔离及可选站点能力的页面展示。
- [x] 接入无账号 API 的通用 RSS 站点类型。
- [ ] 完成各站首页视图、复合键归档、兼容性验收和针对具体 PT 站的适配器。
