# M-Team 精灵网页发布版

这是一个独立的本地网页服务。它通过网页管理 qBittorrent、访问 M-Team，并在启用刷流或刷魔后持续执行对应任务。

## 启动

首次部署准备标准 Python 3.11+（含 SSL、SQLite）、可写项目目录和网络连接即可。启动脚本自动创建/修复 `.venv`、安装依赖，后续启动会复用已就绪的环境。新安装、旧版升级、Docker 和 systemd 的完整步骤见 [DEPLOYMENT.md](DEPLOYMENT.md)。

Linux 或 macOS 在发布版目录执行：

```bash
./start_web.sh
```

只准备环境使用 `./start_web.sh --prepare-only`。可用 `MT_HELPER_PYTHON` 指定 Python；缺少 venv/ensurepip 时会自动下载 PyPA virtualenv 引导包。

Windows 或没有 Bash 时手动安装依赖并启动：

```bash
python -m pip install -r requirements-web.txt
python -m webapp serve
```

服务默认监听 `0.0.0.0:8765`，浏览器打开 `http://127.0.0.1:8765`。启动脚本会安装通行密钥所需的固定版本 WebAuthn 依赖。Docker 镜像在构建时完成环境初始化。

## 首次设置

打开右上角的“连接设置”，填写 qBittorrent 和 M-Team 的连接信息，可以先执行连接测试，再点击“确认保存”应用修改。包含连接地址、端口、域名、目录、账号或标签的表单整张采用手动确认保存，当前所有设置表单均属于此类。输入期间不会保存；纯参数表单才允许在设置项失焦后自动保存。保存失败会保留输入，手动表单需要点击“重试保存”再次确认；纯参数表单遇到网络或服务器故障最多自动重试 3 次。通用设置包含 qBittorrent 任务总数、物理剩余空间下限、保存目录、种子文件目录和 M-Team 请求间隔，也可配置 Seedbox 自动暂停和 Bark 通知。Bark 支持 Seedbox 检测与账号信息读取失败推送，可在设置中测试推送；账号信息请求最多静默重试 3 次后才记录失败通知。刷流设置和刷魔设置分别配置各自的任务规则。

种子文件目录不可写时，下载的 `.torrent` 文件自动保存到系统选择的临时目录，支持 Windows、macOS 和 Linux；通用设置会显著显示警告及当前实际目录。原目录配置保持不变，恢复可写后会重新使用原目录。临时缓存可能被操作系统清理，建议配置长期可写的目录。

首页“刷流服务”中每个站点独占一行，收起时保留运行状态、等待秒数、上次刷流时间和磁盘数据，点击站点行可展开进度、任务数量、带宽及本站控制按钮。点击“刷流服务”标题可统一展开或收起，展开状态会保留。磁盘数字为“按进度估算的已下载大小 / 任务完整大小”，总量统计所有站点的刷流任务，不代表真实物理占用或磁盘容量。点击站点进度可查看本站本轮 RSS 候选；顶部开始/停止按钮作用于全部站点，开始后立即请求新一轮刷流，停止时取消全部站点当前请求。下方任务列表按“刷流 → 站点 → 刷流任务”切换，分页、排序、全选和批量重新汇报均作用于当前站点。添加站点后，首页进度列表与站点标签会自动更新。

刷魔当前只支持 M-Team。刷魔默认目标为网站返回的每小时最终魔力值 42，网站魔力快照和候选默认每 300 秒读取一次，刷魔任务逻辑空间默认上限为 150 GB。首页单独显示刷魔任务、网站值、本地公式估算值和两者差异。刷魔任务由 SQLite 记录后才会进入自动暂停、恢复、删除和对账范围，用户手动添加的任务只计入 qBittorrent 总任务数以及 M-Team 返回的实际账号数据。

## NexusPHP 与多站点刷流

在“站点刷流设置 → 添加站点”中，默认选择 NexusPHP，填写站点名称、站点地址和浏览器登录后的 Cookie。连接类表单修改后离开输入框，再点击“确认保存”；测试连接不会保存草稿。M-Team 继续使用 API，通用 RSS 为兼容入口。

NexusPHP 通过 Playwright 无头 Chromium 读取种子列表、详情和自己的账号资料，下载种子时复用同一浏览器会话。每个站点使用独立 Cookie、时区和请求间隔；不支持的账号字段显示 `—`。Cookie 失效、验证码、限流或页面结构变化会报告错误，更新 Cookie 或站点适配后再运行。目前适配标准 NexusPHP 页面；深度定制的主题需要补充对应解析器与页面样本。

首次使用浏览器适配器前安装 Chromium（[官方安装说明](https://playwright.dev/python/docs/browsers)）：

```bash
# macOS / Linux：先通过 ./start_web.sh --prepare-only 安装项目依赖
.venv/bin/python -m playwright install chromium
# Linux 缺少浏览器系统依赖时
.venv/bin/python -m playwright install --with-deps chromium
```

Windows 在已安装项目依赖的 Python 环境中执行 `python -m playwright install chromium`。项目包含 `tzdata`，无需依赖操作系统自带时区库。Docker 镜像构建时已安装 Chromium 和所需系统库。

新增站点默认开启“只刷明确免费的种子”：无优惠标记、无法解析或互相冲突的标记均视为未知并跳过，不能因为 RSS 或种子文件可下载就认定免费。明确免费但没有截止时间时，期限仍为未知；只有最低剩余免费时间为 0 时才可通过期限筛选。永久免费必须有明确依据。通用 RSS 没有优惠信息，默认同样跳过；关闭“只刷免费”表示允许普通计费种子，不会把它们标成免费。

所有站点刷流、刷魔和手动添加共用下载准入检查：按实际 infohash 防重，并对总任务数、真实磁盘剩余空间、全部任务的待下载部分以及全局/本站额度预留。添加超时且结果不明时保留预留，避免并发重复添加。在“通用设置 → 待确认的添加任务”中先核对 qBittorrent，再确认请求已结束且任务不存在，才能解除预留后重试。站点名称仅用于显示，固定站点 ID 和 infohash 用于归属；修改名称不迁移历史任务。

当前保留每站独立 SQLite 文件，避免旧版以种子 ID 为主键的数据在合并时冲突。适配器只负责读取并标准化数据，共同筛选、下载预算及调度留在服务层。参考源码和样本来源见 [NexusPHP 适配说明](tests/fixtures/nexusphp/README.md)。

## 数据文件

程序会在发布版目录的 `data/` 中保存运行数据：

- `data/web_settings.json`：网页设置和已保存的连接凭据。
- `data/web_auth.json`：网页登录凭据校验信息、API key 摘要和通行密钥公钥。
- `data/brush_state.sqlite3`：刷流和刷魔任务记录、下载指标、魔力快照、候选缓存、动作、冷却记录和运行日志。

目录和文件需要允许当前用户读写。网页监听地址默认为 `0.0.0.0`，可以在“连接设置”中修改，保存后重启服务才会生效。端口仍可在启动前设置 `WEB_PORT`，也可以直接传入 `--port` 参数。命令行的 `--host` 参数优先于页面设置，环境变量 `WEB_HOST` 只用于生成首次默认值。

如果需要把数据放在别处，设置 `WEB_SETTINGS_PATH` 和 `WEB_BRUSH_DATABASE_PATH` 后再启动。启动脚本只在未设置这两个环境变量时使用发布版目录下的 `data/`。

## 安全

在“连接设置”的“网页服务”区域可启用网页登录验证、设置最大失败次数和会话超时，并管理通行密钥。会话超时为 `0` 时，登录在服务进程运行期间不自动过期；重启服务会清除现有会话。密码以 PBKDF2-HMAC-SHA256 verifier 保存。通行密钥私钥留在浏览器或认证器中，服务端只保存公钥、凭据 ID 和签名计数。

启用登录验证时会生成服务 API key；明文只在启用和显式轮换时返回一次，`data/web_auth.json` 仅保存其 SHA-256 摘要。外部 API 客户端将 key 放在 `X-API-Key` 请求头。网页登录使用单独的临时会话 key。不要将服务 API key 放进 URL、浏览器存储或日志。

通行密钥仅能在 HTTPS 或 `localhost` 安全上下文中注册和使用。网页登录密码和 API key 也需要传输保护；从其他设备访问时请使用 HTTPS 反向代理并限制网络入口。HTTP 下建议只从本机 `localhost` 访问。登录失败次数达到上限后，该用户名会冷却 30 秒；服务会返回 `429` 和 `Retry-After`，其他请求仍可继续处理。

不要把 `data/` 目录发送给其他人，其中可能包含 qBittorrent 密码、M-Team API key、网页登录密码 verifier、服务 API key 摘要、公钥凭据和运行记录。发布包不包含开发目录中的 `tmp/`、虚拟环境、测试文件和已有运行数据。


## 升级与维护

0.4.0 将刷流、刷魔、账号、通知、存储和浏览器功能拆分为独立模块。原 `loop_brush.sh`、`start_brush.sh` 已移除；使用网页或 `python -m webapp brush start/stop/status/run` 控制现有服务。一个数据库只允许一个服务进程。

使用 `python -m webapp backup --destination /path/to/new-backup` 生成包含 WAL 数据的 SQLite 副本及设置备份。旧 JSON 状态不会自动导入，需要时在停服后运行 `import-legacy`。完整步骤和回退说明见 [MIGRATION.md](MIGRATION.md)，模块职责见 [PROJECT_COMPONENTS.md](PROJECT_COMPONENTS.md)。
