# 部署 1.1.0

1.1.0 发布准备位于 `dev`；以下命令面向发布合并后的 `main`。验证 draft PR 时可将命令中的 `main` 替换为 `dev`。不假定已有 GitHub Release 附件。

新版仍使用 `start_web.sh`，一个进程同时提供网页与后台调度。刷流、刷魔和自动 reannounce 在网页中启停，无需旧的刷流 Shell 循环。

## 1. 新安装：一键启动

需要标准 Python 3.11+（含 SSL、SQLite）和可写项目目录。源码克隆需要 Git，使用 tar 包时无需 Git。首次初始化需要访问 Python 包索引；缺少系统 venv/ensurepip 时还需访问 `bootstrap.pypa.io`。服务运行时需要能访问 M-Team 和 qBittorrent Web UI。

```sh
git clone --branch main --single-branch https://github.com/Lori3f6/mt-helper.git
cd mt-helper
./start_web.sh --port 8765
```

访问 `http://服务器IP:8765`，本机访问为 `http://127.0.0.1:8765`。默认监听 `0.0.0.0`；仅本机访问可使用 `./start_web.sh --host 127.0.0.1 --port 8765`。

启动脚本会选择可用的 Python 3.11+，创建项目 `.venv` 并安装 `requirements-web.txt`；启动前校验环境、依赖版本、导入和依赖关系，环境完整时直接启动。缺失 pip 会自动补齐；损坏环境保留到 `.venv.backup-<时间>/` 后重建。标准 venv/ensurepip 不可用时，使用 [PyPA 官方 virtualenv 引导包](https://virtualenv.pypa.io/en/latest/how-to/install.html)。

仅初始化环境，适合提前安装或升级准备：

```sh
./start_web.sh --prepare-only
```

指定解释器或包索引：

```sh
MT_HELPER_PYTHON=/usr/local/bin/python3.11 ./start_web.sh
PIP_INDEX_URL=https://pypi.org/simple ./start_web.sh
```

引导程序保留 `PIP_INDEX_URL`、`PIP_EXTRA_INDEX_URL`、代理和离线 wheel 环境设置；为确保安装到项目虚拟环境，会忽略全局 pip 配置文件和安装目标覆盖。包索引设置不改变 PyPA 引导包下载地址，可通过标准 HTTPS 代理连接。安装中断或失败时，处理提示的问题后重新执行启动脚本即可。

在连接设置中填写 qBittorrent、M-Team API key 和 RSS；在网页服务区域配置登录验证与允许访问的网段，再配置需要启用的后台功能。首次全新配置默认启用刷流与刷魔；暂不使用时请关闭对应开关。

设置页顶部的灰色横幅提示设置会自动保存并应用，无需点击确认。普通输入停止约 0.7 秒后保存，开关立即保存，凭据、监听地址及网段离开输入框后保存。保存成功后不再显示提示；保存失败时会保留输入并显示重试入口。监听地址变更仍需重启服务。

NexusPHP/KamePT 的“浏览器代理”按站点独立设置，留空为直连。页面能打开并不保证种子文件下载请求也能直连：若下载报 `ECONNRESET`，检查本站代理是否遗漏或不可达。`browser_request` 日志记录启动/页面访问/种子下载阶段、请求路径、代理、状态、耗时；失败还包含超时设置、底层异常类型、错误码及脱敏的 Playwright 调用日志，后台通知的错误堆栈也保留这些诊断。Cookie、认证头及 URL 查询参数不会输出。若报缺少系统库或 Chromium，使用 `start_web.sh` 补齐依赖并启动，确保项目缓存中的浏览器库路径传入服务进程。

此安装方式的数据在项目 `data/` 中，保留整个目录即可保留配置、认证、任务状态和通知。依赖安装使用 `requirements-web.txt`；旧工具的依赖只保存在 `archive/legacy/requirements.txt`，部署网页无需安装。

上述启动在前台运行。需要关闭终端后继续运行、开机启动时，使用第 4 节的 systemd 配置。

## 2. 从旧版升级

先停止原服务及旧 cron/systemd 刷流循环。新版进程锁不能阻止已启动的旧版本进程继续工作。仅关闭网页中的刷流开关不会停止整个服务。

### 已有 Git 工作目录

在原项目根目录、确认旧进程已停止后执行：

```sh
cp -a data "data_backup_$(date +%Y%m%d_%H%M%S)"
git fetch origin main
git switch main
git pull --ff-only origin main
```

更新后直接启动，脚本会检查已有环境并补齐新版依赖：

```sh
./start_web.sh --port 8765
```

`cp -a` 的步骤要求停服，以便数据库及 WAL 文件保持一致。若使用自定义数据目录，请复制实际目录。保留本地修改，先处理 Git 报告的冲突，不使用强制覆盖更新。

### 旧版来自压缩包，或准备换目录

1. 停止旧服务，完整备份其 `data/`。
2. 按第 1 节把新版安装到新目录，先不启动。
3. 在新目录中指定旧数据的绝对路径，直接复用原设置和状态：

```sh
WEB_SETTINGS_PATH=/absolute/path/to/old/data/web_settings.json ./start_web.sh --port 8765
```

同一数据目录只启动一个新版服务。首次启动会自动执行 SQLite 迁移，迁移前生成备份。旧 CLI 的 `brush_data.json` 不是网页数据库；如需导入，按 [MIGRATION.md](MIGRATION.md) 显式执行。

`start_brush.sh`、`loop_brush.sh` 已删除；移除其旧定时项。部署后继续通过网页或新 CLI 管理任务。

## 3. 发布包与 Docker

### tar 包

在源码工作目录中构建：

```sh
./build_web_release.sh
```

产物为 `dist/mt-helper-web-1.1.0.tar.gz` 及同名 `.sha256`。把两个文件复制到服务器同一目录，在该目录执行：

```sh
sha256sum -c mt-helper-web-1.1.0.tar.gz.sha256
tar -xzf mt-helper-web-1.1.0.tar.gz
cd mt-helper-web-1.1.0
./start_web.sh --port 8765
```

升级时建议解压到新目录，再按第 2 节指向旧数据目录。不要将旧进程运行中的目录直接覆盖。

### Docker Compose（Linux）

在源码目录或解压后的发布目录执行：

```sh
docker compose up -d --build
docker compose logs -f mt-helper
```

镜像构建时通过 `start_web.sh --prepare-only` 安装 Python、Chromium 及所需系统依赖，正常容器启动复用已就绪的环境。项目 `data/` 会挂载到容器 `/app/data`。Compose 使用 host 网络，服务端口默认为 `8765`，容器可以通过 `127.0.0.1` 访问宿主机上的 qBittorrent；其他容器或远程机器请使用实际可达的 Web UI 地址。此 Compose 配置不额外映射端口。

升级前执行 `docker compose stop`、备份 `data/`，更新代码后再次执行 `docker compose up -d --build`。不要同时运行本机 Python 服务和使用相同数据目录的容器。

## 4. systemd 常驻运行（Linux）

以下示例假定项目位于 `/opt/mt-helper`。将 `YOUR_USER` 替换为运行项目的实际 Linux 用户，修改所有路径以匹配安装位置；该用户应能执行 Python，并写入项目和数据目录。可先以该用户运行 `./start_web.sh --prepare-only` 完成下载与安装。

创建 `/etc/systemd/system/mt-helper.service`：

```ini
[Unit]
Description=mt-helper web and automation service
Wants=network-online.target
After=network-online.target

[Service]
Type=simple
User=YOUR_USER
WorkingDirectory=/opt/mt-helper
Environment=PYTHONUNBUFFERED=1
ExecStart=/opt/mt-helper/start_web.sh --port 8765
Restart=on-failure
RestartSec=5
TimeoutStopSec=45

[Install]
WantedBy=multi-user.target
```

```sh
sudo systemctl daemon-reload
sudo systemctl enable --now mt-helper
sudo systemctl status mt-helper
journalctl -u mt-helper -f
```

更新前 `sudo systemctl stop mt-helper`，更新后 `sudo systemctl start mt-helper`。使用 systemd 后由它管理进程，无需再手动执行 `start_web.sh`。

## 5. 控制、备份与远程安装

服务运行后，在源码/发布目录使用同一虚拟环境执行 CLI：

```sh
.venv/bin/python -m webapp brush status
.venv/bin/python -m webapp brush start
.venv/bin/python -m webapp brush stop
.venv/bin/python -m webapp magic status
```

这些命令控制现有服务，不启动第二个后台循环。服务地址可用 `--url http://服务器IP:8765` 覆盖。启用登录验证后，通过 `MT_HELPER_API_KEY` 或 `--api-key-file /path/to/key` 提供服务 API key。

在线备份可使用：

```sh
.venv/bin/python -m webapp --data-dir /absolute/path/to/data \
  backup --destination "/absolute/path/to/backups/$(date +%Y%m%d_%H%M%S)"
```

目标必须是新目录。此命令使用 SQLite backup API，备份配置、认证、主数据库和新增站点的 `brush_site-*.sqlite3`，不包含已下载文件及 `.torrent` 缓存。回退方式见 [MIGRATION.md](MIGRATION.md)。

如使用仓库的 SSH 部署脚本，先在目标服务器停止原服务，再在本地源码目录运行：

```sh
REMOTE_HOST=user@server REMOTE_DIR=/opt/mt-helper ./deploy_remote.sh
```

SSH 部署脚本安装代码并备份目标目录的 `data/`，保留旧 `webapp/`，将废弃入口移到 `retired_code_<时间>/`。随后在服务器运行 `start_web.sh` 或重启上面的 systemd 服务，即会自动准备依赖并启动。自定义数据路径请使用手动升级流程。

## M-Team 请求额度

推荐运行间隔 900 秒、通用请求间隔 90–120 秒、RSS 判定缓存 480 分钟；关闭每日重置，保持启动时清空开启。通用请求间隔也影响其他刷流站点。已有安装保留旧配置，需在设置中主动调整。

程序另设独立额度保护：详情接口 80 次/滚动小时，搜索 800 次/滚动 24 小时，下载 60 次/滚动小时且 800 次/滚动 24 小时。按 API Key 摘要合并刷流、优惠复查、手动操作和刷魔请求，API 地址别名共享额度。每次网络尝试前原子预留，失败也不返还；下载在生成短期令牌前预留，首次文件请求沿用额度，重试额外计数。达到额度后等待，不继续向站点发送请求；停用刷流可中断后台等待。

计数保存在刷流数据库同目录的 `mteam_request_quota.sqlite3`，随数据目录备份。重启及清空 RSS 缓存不清空额度。仅保存 API Key 摘要、请求类型和时间，不保存凭据或下载地址。额度等待日志记录类型及等待秒数。状态文件异常时暂停受限请求。计数从首次启用本功能开始，无法合并其他软件或不同 API Key 的请求。

上游返回限流时优先读取 `Retry-After`（秒数或 HTTP 日期）、限流重置响应头和明确的响应体冷却字段。多个有效提示取最长等待，依据响应 Date 处理服务端时钟偏差；没有有效时间才使用 15 分钟兜底。冷却截止时间与 API Key 摘要保存在额度数据库中，重启不重置。原请求最多自动重试两次，每次重试均先等待当前冷却结束；再次限流会更新截止时间，其他线程也不会提前请求。文件下载重试会在等待结束后重新生成短期令牌。刷流页顶部的黄色提示和站点标题每秒显示剩余时间，停用本站后仍显示冷却，但不会继续自动刷流。

M-Team 免费判定会结合种子自身优惠、置顶免费和当前有效的 `status.promotionRule` 活动；活动时间按 GMT+8 解析，尚未开始、已结束、禁用或范围不匹配的活动不授予免费。活动免费使用实际截止时间，不视为永久免费；已有更长或明确永久的独立免费优惠会保留。升级会使旧的“非免费”判定缓存失效。“最低剩余免费时间”仍然生效，例如活动当晚 23:59:59 结束且门槛为 8 小时，当天下午约 16 点之后会因剩余时长不足而跳过。
