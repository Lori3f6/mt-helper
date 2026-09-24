# 代码审计延期项

本文记录本轮审计中确认但未修改的问题。它们不属于本轮修复范围。

## 本轮已处理

1. qBittorrent 驱动初始化 `api_key`，避免构造驱动后访问请求头时报 `AttributeError`。
2. 增加网页监听地址设置，默认值为 `0.0.0.0`。页面保存后需要重启服务；命令行 `--host` 优先于页面设置。
3. HTTP 层只对 GET、HEAD、OPTIONS 重试，qBittorrent 的 POST 添加请求不会因连接错误自动重复提交。
4. M-Team 驱动负责处理 M-Team 的 403、429、503 冷却，qBittorrent 错误不会修改 M-Team 冷却状态。
5. qBittorrent 新增任务通过延迟轮询和种子 ID 前缀匹配，避免一次任务列表读取过早导致记录缺少 hash。

## 后续处理

### M-Team 用户种子接口参数

`MTeamsDriver.get_user_torrents` 当前向 `api/member/getUserTorrentList` 发送 `pageNumber`、`pageSize`、`userid` 和 `type=SEEDING`。运行中曾收到“參數錯誤”。需要根据接口实际请求示例和响应确认参数名称、类型以及是否需要其他字段，再修改调用和测试。

### 刷魔替换达到任务数上限

替换逻辑在新增任务前检查通用任务数上限。达到上限时会直接跳过替换，没有实现“新增替换任务、验证新任务、删除旧任务”的临时任务额度。

### 刷流与刷魔的资源竞争

刷流和刷魔分别持有自己的运行锁。两者可能同时依据同一份 qBittorrent 任务列表和剩余空间做出决策，通用任务数上限和物理剩余空间需要增加跨功能协调。

### 首次启动的功能默认值

当前 `brush_enabled` 和 `magic_enabled` 的默认值受环境变量控制，未设置时为开启。设计文档中仍有默认关闭的描述，需要确定发布策略后统一代码、迁移和文档。

### BT 驱动接口完整度

业务代码仍直接调用 `tasks()`、`free_space()` 等 qBittorrent 兼容方法。虽然驱动工厂已存在，Transmission 驱动还不能只实现基础接口后直接替换，需要先统一任务查询、空间查询、暂停恢复和删除的能力边界。

### 远程部署脚本

`deploy_remote.sh` 将远程路径插入远程 shell 命令，路径包含特殊字符时存在解析风险。脚本上传并解包后也没有重启远程服务。后续需要改用参数化命令，并补充服务状态检查和回滚步骤。

### 研究报告的证据范围

`docs/BRUSH_METRICS_RESEARCH_AUDIT_REPORT.md` 中的官方频控限制、相关性结论和“没有封号风险”等判断没有在文档中附对应接口或站点来源。它只能作为待核验的观察记录，不能直接作为默认策略依据。

### qBittorrent 仅 API key 配置

qBittorrent 驱动已能发送 API key，但后端的配置完成判断仍要求 URL、用户名和密码。需要确认目标 qBittorrent 版本是否支持项目所需的 API key 登录流程，再决定是否开放仅 API key 配置。
