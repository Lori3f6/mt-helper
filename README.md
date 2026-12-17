# mt-helper

mt-helper 是面向自托管环境的 PT 站点与 qBittorrent 管理工具。当前主要使用方式是本地网页服务：在浏览器里查看和管理任务、搜索 M-Team 种子，并按站点设置运行刷流或刷魔任务。尚未迁入新版的 Telegram、RSS 通知和运维工具保存在 `archive/legacy/`。

## 功能

- **网页任务管理**：通过刷流、刷魔和其他标签页管理任务；刷流进度与状态合并显示，分页支持直接输入页码。查看 qBittorrent 连接状态、实时速度、上传下载总量、Seeds/Peers 和磁盘剩余空间，折叠时显示单行摘要；任务状态显示做种/下载人数，速度标明方向。搜索 M-Team 种子并添加到客户端，管理分类和 reannounce；手动 reannounce 显示倒计时并限制连续点击。
- **刷流**：M-Team 保留优惠、大小、发布时间、剩余免费时间和下载/做种人数等规则，符合条件即加入下载，并缓存拒绝原因；空间充足时长期保种，在现有预算或合格新种加入后的预算达到剩余空间下限时，仅在本站逐个清理最早添加的已完成任务，空间够后继续下载。任务支持网页手动保留，或改分类后自动保留，退出自动清理和刷流空间统计。刷流设置可新增独立的 M-Team 或通用 RSS 站点；通用站点通过 RSS 的 HTTP(S) 种子文件地址添加任务，读取种子文件大小，不需要站点 API。各站使用独立标签和任务记录，总刷流空间上限与本站上限同时生效。周期结果与错误进入通知中心。
- **刷魔**：根据 M-Team 魔力数据筛选并维护任务，显示网站数据和本地估算结果；可配置目标、任务上限和空间规则。
- **账号与 Seedbox 提醒**：按站点读取账号资料和活动客户端；客户端 IP 默认模糊中间地址、保留 `.` / `:` 分隔符，鼠标悬浮或键盘聚焦时显示完整地址，移开后恢复模糊。KamePT 首页展示新手考核的起止时间、指标和进度。M-Team 支持 Seedbox 与账号读取失败通知；NexusPHP、KamePT 支持 Cookie 过期通知，KamePT 另支持考核通过通知。Bark 总开关与 API Key 在通用设置统一配置，各站保留通知规则子开关、优先级和测试。
- **自动 reannounce**：可选检测刚加入且停滞的任务，按可调间隔重试；任务开始下载、peer 增长未达门槛或达到尝试上限时停止。此功能默认关闭。
- **网页体验与访问控制**：支持日夜主题、透明磨砂吸顶顶栏、带动画与背景模糊的详情/确认弹窗和通知中心；整个刷流进度区域可打开 RSS 详情。账号流量及当前活动使用红色上传、绿色下载箭头。支持可选网页登录验证、通行密钥、服务 API key 和按子网限制访问。
- **命令行管理**：CLI 控制正在运行的服务，提供数据备份与旧状态导入。运行记录和通知默认保留 30 天，可在通用设置调整或关闭定期清理。

Bark 的 Seedbox 通知已实现；刷流失败和下载完成两类 Bark 开关目前显示为未完成并保持禁用。网页服务不需要 Telegram Bot 才能运行；Telegram 等旧功能目前仅归档，后续计划见 [MILESTONES.md](MILESTONES.md)。

## 启动网页服务

1.1.0 发布准备位于 `dev`，合并后通过 `main` 安装；完整安装、旧版升级、Docker 与 systemd 步骤见 [DEPLOYMENT.md](DEPLOYMENT.md)。

需要标准 Python 3.11+（包含 SSL、SQLite）和首次安装时的网络连接。Linux/macOS 在项目目录运行启动脚本即可；它会自动创建或修复 `.venv`、安装依赖，并复用已就绪的环境：

~~~sh
git clone --branch main --single-branch https://github.com/Lori3f6/mt-helper.git
cd mt-helper
./start_web.sh
~~~

浏览器打开 <http://127.0.0.1:8765>。服务默认监听 <code>0.0.0.0:8765</code>。启动脚本自动安装 <code>requirements-web.txt</code> 中的 WebAuthn 依赖；系统缺少 venv/ensurepip 时，自动使用 PyPA virtualenv 引导包初始化。

只准备环境可运行 `./start_web.sh --prepare-only`；指定初始化解释器可使用 `MT_HELPER_PYTHON=/路径/python3.11 ./start_web.sh`，已有健康虚拟环境会继续复用。`--host`、`--port` 等服务参数照常传入。项目目录需要可写，完整说明见 [DEPLOYMENT.md](DEPLOYMENT.md)。

Windows 或没有 Bash 的环境可从仓库根目录启动：

~~~powershell
python -m pip install -r requirements-web.txt
python -m webapp serve
~~~

可选地用 Docker 在 Linux 上运行：

~~~sh
docker build -t mt-helper-web .
mkdir -p data
docker run -d --name mt-helper-web --restart unless-stopped \
  --network host -v "$PWD/data:/app/data" mt-helper-web
~~~

Docker 容器使用主机网络，服务默认端口为 8765。容器连接 qBittorrent 时，请在网页的连接设置中填写容器能访问到的地址；在这里的 Linux host 网络模式下，<code>127.0.0.1</code> 可以访问宿主机服务。

## 首次配置

1. 在**连接设置**中填写 qBittorrent WebUI 地址和认证方式；在**刷流设置 → M-Team** 中填写 M-Team API 地址、API Key 和 RSS。
2. 填写完成并离开输入框后，分别运行连接测试，再点击“确认保存”。含连接、目录、凭据或标识的表单使用手动确认保存；只有纯参数表单在失焦后自动保存。
3. 在**通用设置**中配置保存目录、任务数和总刷流空间上限；在各站点的刷流标签中配置独立空间上限及筛选规则。新增通用站点时填写站点名称、qBittorrent 标签和 RSS 地址。

剩余空间数值来自 qBittorrent。刷流使用调整后的空间预算，刷魔使用 qBittorrent 实际剩余空间；两者的计算差异见 [空间核算说明](docs/SPACE_ACCOUNTING.md)。
4. 若要启用访问验证、通行密钥、API key 或子网限制，在连接设置的**网页服务**区域配置。

首次运行且没有已有设置、也未通过环境变量覆盖时，刷流和刷魔开关默认开启，自动 reannounce 默认关闭；若暂不准备运行刷流或刷魔，请先关闭对应开关。上述后台任务会影响 qBittorrent 中的任务，使用前请检查连接、条件、路径、空间和清理规则。

## 数据与配置

网页服务默认将运行数据保存在仓库目录下的 <code>data/</code>：

- <code>web_settings.json</code>：网页选项和连接凭据。
- <code>web_auth.json</code>：启用网页登录验证时的密码校验信息、API key 摘要和通行密钥公钥资料。
- <code>brush_state.sqlite3</code>：刷流、刷魔、通知和任务历史等状态。
- <code>brush_site-*.sqlite3</code>：新增站点各自的刷流任务与候选缓存；备份命令会一并包含这些文件。

使用 `python -m webapp backup --destination /path/to/new-backup` 备份设置、认证与数据库；此命令支持正在运行的 SQLite/WAL 数据库。可通过环境变量 <code>WEB_SETTINGS_PATH</code> 和 <code>WEB_BRUSH_DATABASE_PATH</code> 指定位置；仅指定设置路径时，数据库默认与设置文件放在同一目录。

端口可通过 <code>WEB_PORT</code> 或启动参数 <code>--port</code> 指定；监听地址可通过 <code>--host</code> 指定。页面保存的监听地址在重启服务后生效。启用访问限制时，可在网页服务设置中填写 IPv4/IPv6 子网范围。

### 通过 Tailscale 访问

网页服务默认使用 8765 端口，所以可从 tailnet 访问 `http://<本机 Tailscale IP>:8765/`。若希望直接打开 `http://<本机 Tailscale IP>/`，在运行网页服务的设备上配置 Tailscale Serve，将 tailnet 内的 80 端口转发到本机服务：

```sh
sudo tailscale serve --bg --http=80 http://127.0.0.1:8765
tailscale serve status
```

这不会占用已有的 HTTPS 443 转发。连接设置中的“仅允许指定 IP 网段访问”可逐条添加 CIDR；“添加 Tailscale 网段”会加入 `100.64.0.0/10`、`fd7a:115c:a1e0::/48` 和本机回环地址。使用 Serve 时，网页服务看到的转发来源是本机回环地址，因此必须同时保留回环网段。未启用网段限制时，网页服务不会按来源 IP 拦截请求。Tailnet 的访问权限仍由 Tailscale 策略控制。

### 代理配置

- **全局 HTTP 代理**：
  - **非 Docker 环境**：服务启动时默认读取环境变量 `HTTPS_PROXY` / `HTTP_PROXY` / `ALL_PROXY`；也可在网页端 **通用设置 → HTTP 请求 → 全局代理地址** 中填写或修改（如 `http://127.0.0.1:7890`），保存后会写入 `data/web_settings.json` 并立即生效（未设置 `NO_PROXY` 时会自动跳过 `localhost,127.0.0.1,::1`）。
  - **Docker 环境**：请在启动容器时通过环境变量 `HTTP_PROXY`、`HTTPS_PROXY`、`NO_PROXY` 配置代理，设置页会显示当前容器环境变量并提示在启动时修改 Docker 环境变量。
- **无头浏览器代理（NexusPHP / KamePT）**：可在对应站点的刷流设置卡片中单独填写 **无头浏览器代理**（`nexusphp_proxy_url`，支持 HTTP 或 SOCKS5 地址及端口），留空则直连；仅作用于该站点的 Playwright Chromium 请求。

## 安全

服务默认监听所有网络接口，且网页登录验证默认关闭。只应在可信的本机或受控网络中直接访问；需要从其他设备访问时，请启用网页登录验证并限制子网。通过公网访问时，应使用 HTTPS 反向代理并限制网络入口。通行密钥要求 HTTPS 或 localhost 安全上下文。

不要提交或分享 <code>data/</code> 目录，其中可能包含 qBittorrent 密码、M-Team API Key、身份验证材料和运行记录。网页端会遮蔽已保存的连接凭据，不会在普通设置响应中回显完整秘密。

## 命令行控制与旧入口迁移

网页服务运行后，可使用以下命令；安装 `python -m pip install .` 后也可使用 `mt-helper` 命令。源码和发布包继续使用自身的 `data/`；wheel 安装默认使用 `~/.local/share/mt-helper`（或 `$XDG_DATA_HOME/mt-helper`），可通过 `--data-dir` 指向已有数据。

```sh
python -m webapp brush status
python -m webapp brush start
python -m webapp brush stop
python -m webapp brush run
python -m webapp magic status
python -m webapp tasks reannounce TORRENT_HASH
```

CLI 通过网页 API 控制现有调度器。服务地址可用 `--url` 或 `MT_HELPER_URL` 设置，等待时间可用 `--timeout` 指定；启用认证后，使用 `MT_HELPER_API_KEY` 或 `--api-key-file` 提供服务 API key。

`loop_brush.sh`、`start_brush.sh` 已移除；原 `mteam/brush.py` 实现已移除。请移除旧 cron/systemd 调度项，在网页配置刷流、保种、空间规则和自动 reannounce。同一数据目录只允许一个服务进程。

升级保留现有设置、SQLite 表和消息编号。旧 CLI 的 JSON 状态不会自动导入；需要迁移时，停服后显式执行 `python -m webapp import-legacy --source /path/to/brush_data.json`，再启动服务。

## 仓库组件

| 路径 | 内容 |
| --- | --- |
| <code>webapp/</code> | 网页服务、前端、qBittorrent 与 M-Team 驱动，以及刷流/刷魔后台任务。 |
| <code>archive/legacy/</code> | 尚未迁入新版的旧功能参考代码，不参与安装、启动或发布。 |
| <code>start_web.sh</code> | 自动准备虚拟环境与依赖，并启动网页服务。 |
| <code>build_web_release.sh</code> | 打包独立网页发布版。 |
| <code>requirements-web.txt</code> | 网页发布版依赖，包含通行密钥所需的 WebAuthn 库。 |
| <code>MILESTONES.md</code> | 新版功能迁移与后续里程碑待办。 |

更多网页发布和数据目录说明见 [README_WEB.md](README_WEB.md)，版本变更见 [CHANGELOG.md](CHANGELOG.md)，详细模块说明见 [PROJECT_COMPONENTS.md](PROJECT_COMPONENTS.md)，旧入口与数据升级见 [MIGRATION.md](MIGRATION.md)。
