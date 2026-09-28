# 旧功能归档

这些代码保存尚未迁入新版的功能，供后续实现参考；它们不被 `webapp` 导入、不随网页包发布，也不由 `start_web.sh` 启动。迁移计划见 [MILESTONES.md](../MILESTONES.md)。

| 归档路径 | 尚未迁移的能力 | 迁移原则 |
| --- | --- | --- |
| `legacy/telegram/mt_helper.py` | Telegram 交互式任务管理 | 复用新版 HTTP API、认证和任务服务，移除旧 Bot 中重复的业务实现。 |
| `legacy/mteam/rss_monitor.py` | RSS 新种子推送、已推送记录去重 | 复用 RSS 解析和统一通知接口，独立控制通知订阅。 |
| `legacy/qbittorrent/speeds_set_*.py` | 按时段、随机或固定规则调整全局限速 | 引入明确开关、时区与参数，统一通过 qBittorrent 驱动执行。 |
| `legacy/qbittorrent/qbit_error_autostart.py` | error 状态任务的自动恢复 | 限制任务范围与尝试次数，记录恢复结果。 |
| `legacy/qbittorrent/qbittorrent_space_reclaimer.py` | 按主机空闲比例/LRU 回收及残留文件处理 | 与已实现的 qBittorrent free-space 保留规则区分；主机文件访问按需设计。 |
| `legacy/telegram/daily_news_dayu.py` | 新闻图片推送 | 作为独立通知扩展参考。 |
| `legacy/requirements.txt` | 旧工具的依赖版本 | 不加入网页运行依赖。 |
| `legacy/tests/test_qbittorrent_space_reclaimer.py` | 旧主机空间回收用例 | 随参考实现保留，不参与当前应用用例发现。 |

新版已有的清理、保种和 reannounce 能力由 `webapp/brushing/`、`webapp/magic_farming/` 与 `webapp/reannounce.py` 提供。旧 `tasks_cleanup.py`、`run_tasks_cleanup.sh` 和根目录 `reannounce.py` 已删除；完整历史可在 Git 中查阅。

归档保留了旧规则、独立配置和路径假设，迁移时需要重新审查；目录移动不代表这些脚本已适配新版。
