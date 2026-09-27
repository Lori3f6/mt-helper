# 升级到 0.4.0

可直接执行的安装与升级步骤见 [DEPLOYMENT.md](DEPLOYMENT.md)。

## 入口

网页继续使用 `./start_web.sh`，统一入口是 `python -m webapp serve`。安装源码或 wheel 后可用 `mt-helper serve`。Python 最低版本为 3.11。

源码/tar 启动脚本会自动创建或修复 `.venv` 并安装依赖；升级后直接运行即可。可先执行 `./start_web.sh --prepare-only` 只准备环境。

`start_brush.sh`、`loop_brush.sh` 已移除；重复的 `mteam/brush.py` 已移除。升级前请停止旧脚本，并删除相应 cron/systemd 定时项。0.4.0 的进程锁无法约束旧版本已经启动的进程。

服务启动后使用网页或 CLI 控制刷流：

```sh
python -m webapp brush status
python -m webapp brush start
python -m webapp brush stop
python -m webapp brush run
```

`run` 触发一次执行。CLI 不创建第二个后台调度器。远程连接使用 `--url`；认证使用 `MT_HELPER_API_KEY` 或 `--api-key-file`，不把 key 放进 URL。可通过 `--timeout` 调整等待时间，超时后先查看状态，避免重复提交。

## 数据

源码与 tar 发布版继续使用其 `data/`，文件名和设置键保持兼容。仅指定 `WEB_SETTINGS_PATH` 时，数据库随设置文件存放；指定 `WEB_BRUSH_DATABASE_PATH` 可单独覆盖。旧脚本的环境变量不会自动转换为网页设置。

wheel 安装后的默认数据目录为 `$XDG_DATA_HOME/mt-helper`，未设置时为 `~/.local/share/mt-helper`。迁移时请显式选择已有数据目录：

```sh
mt-helper --data-dir /path/to/existing/data serve
```

SQLite 首次升级前会生成 `.pre-v1-<时间>.bak` 备份；表结构升级在事务中完成，失败会回滚。任务、通知及历史编号保留。设置文件采用原子写入；损坏的 JSON 会报错并保留原文件。

仅需要旧 CLI 任务记录时，停服后显式导入：

```sh
python -m webapp --data-dir /path/to/data import-legacy --source /path/to/brush_data.json
```

导入会记录文件内容指纹，同一内容重复导入不增加记录，已有任务不会被覆盖。不导入旧脚本配置或自动启动任务。

## 备份与回退

```sh
python -m webapp --data-dir /path/to/data backup --destination /path/to/new-backup
```

目标必须是新目录。命令使用 SQLite backup API，可在服务运行时备份 WAL 数据库，并检查副本完整性；同时复制设置、认证和 HTTP 日志域名配置。数据库副本是一致的；若要求设置和数据库严格处于同一时刻，请停服后备份。备份不包含下载文件或缓存的 `.torrent`。

回退前停止服务，恢复配套的旧代码及升级前数据副本，不将新数据库直接交给不支持其版本的旧程序。保留原备份以便重新升级。

远程部署需要显式设置 `REMOTE_HOST`、`REMOTE_DIR`，并事先停止原服务。脚本通过新版本的备份代码生成数据库副本、保留数据目录，再安装文件；原 `webapp/` 保存在带时间戳的目录中。它不会重启服务。使用自定义数据路径的实例应自行备份、部署，脚本只管理目标目录的 `data/`。

升级时，目标目录残留的旧刷流入口、旧刷流/清理/reannounce 实现及已归档独立工具会移入 `retired_code_<时间>/`，不再保留在原入口位置。数据文件不受影响。

## 旧工具归档

新版已实现的旧任务清理和 reannounce 脚本已删除。Telegram Bot、RSS/新闻通知、限速、错误任务恢复和主机磁盘高级回收代码移入 `archive/legacy/`，不参与运行或发布。请移除指向旧路径的 cron/systemd 项。

归档仅供后续迁移参考，计划见 [MILESTONES.md](MILESTONES.md)。
