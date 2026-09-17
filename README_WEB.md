# M-Team 精灵网页发布版

这是一个独立的本地网页服务。它通过网页管理 qBittorrent、访问 M-Team，并在启用刷流后持续执行刷流任务。

## 启动

Linux 或 macOS 在发布版目录执行：

```bash
./start_web.sh
```

Windows 或没有 Bash 时执行：

```bash
python -m webapp.server
```

打开 `http://127.0.0.1:8765`。网页服务只使用 Python 标准库，不需要安装第三方 Python 依赖。建议使用 Python 3.10 或更高版本。

## 首次设置

打开右上角的“连接设置”，填写 qBittorrent 和 M-Team 的连接信息，保存后分别执行连接测试。然后在“刷流设置”中选择分类、保存目录、种子文件目录和刷流规则，最后在任务管理页点击“开始刷流”。

## 数据文件

程序会在发布版目录的 `data/` 中保存运行数据：

- `data/web_settings.json`：网页设置和已保存的连接凭据。
- `data/brush_state.sqlite3`：刷流任务、指标、冷却记录和运行日志。

目录和文件需要允许当前用户读写。服务默认只监听 `127.0.0.1`；需要改变监听地址或端口时，可在启动前设置 `WEB_HOST` 和 `WEB_PORT`，也可以直接传入 `--host` 和 `--port` 参数。

如果需要把数据放在别处，设置 `WEB_SETTINGS_PATH` 和 `WEB_BRUSH_DATABASE_PATH` 后再启动。启动脚本只在未设置这两个环境变量时使用发布版目录下的 `data/`。

## 安全

不要把 `data/` 目录发送给其他人，其中可能包含 qBittorrent 密码、M-Team API key 和运行记录。发布包不包含开发目录中的 `tmp/`、虚拟环境、测试文件和已有运行数据。
